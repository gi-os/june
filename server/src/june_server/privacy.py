"""Privacy settings, and the choice between the local model and a cloud one.

The rule the rest follows: nothing leaves home unless you allowed it. With
``agent: "auto"`` the server answers locally unless a message needs something
only a cloud agent can do, and even then only if your settings allow it, or
you say yes when asked. What you marked never-send always stays home.

The "does this need the cloud" test here is a stand-in (a few words in the
message). The real one comes with the real models.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path

from . import clock
from .errors import ApiError, not_found
from .models import Privacy, PrivacyPatch, Remembered

# What you can forbid from ever leaving home: the source ids, and money.
CATEGORIES = ("mail", "calendar", "contacts", "photos", "health", "location", "reminders", "messages", "notes", "money")
DEFAULT_NEVER_SEND = ["messages", "health", "money", "location"]
CLOUD_AGENT = "claude"

log = logging.getLogger("june.privacy")

# What a message must mention for it to be about a space (its content stays home when the space does).
_SPACE_WORDS = {"work": re.compile(r"\b(work|meeting|meetings|colleague|colleagues|office)\b", re.IGNORECASE)}

# Stand-in tests. A message "needs the cloud" when it asks for the web.
_NEEDS_WEB = re.compile(r"\b(search|look up|latest|news|online|the web)\b|https?://", re.IGNORECASE)
_TOUCHES = {
    "money": re.compile(r"\b(money|bank|balance|account|spend|spent|pay|paid)\b", re.IGNORECASE),
    "health": re.compile(r"\b(health|sleep|heart|workout|weight)\b", re.IGNORECASE),
    "messages": re.compile(r"\b(message|messages|texted)\b", re.IGNORECASE),
    "location": re.compile(r"\b(where am i|location|where i was)\b", re.IGNORECASE),
    "mail": re.compile(r"\b(mail|email|inbox)\b", re.IGNORECASE),
    "photos": re.compile(r"\b(photo|photos|picture)\b", re.IGNORECASE),
    "calendar": re.compile(r"\b(calendar|meeting|appointment)\b", re.IGNORECASE),
    "contacts": re.compile(r"\b(contact|contacts|phone number)\b", re.IGNORECASE),
    "reminders": re.compile(r"\b(reminder|reminders)\b", re.IGNORECASE),
    "notes": re.compile(r"\b(my notes)\b", re.IGNORECASE),
}


@dataclass
class Route:
    where: str  # "local", "cloud", or "ask" (cloud, if you say yes)
    reason: str = ""
    shares: list[str] = field(default_factory=list)


class PrivacyStore:
    def __init__(self, consent_seconds: float, on_claude: bool = False, path: Path | None = None) -> None:
        # A server that runs on Claude has no model at home: the cloud is always allowed, and
        # never_send is what keeps things home. There is nothing to ask and nowhere else to go.
        self.on_claude = on_claude
        self.settings = Privacy(cloud="allowed" if on_claude else "ask", never_send=list(DEFAULT_NEVER_SEND), remembered=[])
        self.consent_seconds = consent_seconds
        self._asked: dict[str, tuple[asyncio.Future, list[str]]] = {}
        self._path = path  # where the settings are kept, so a restart doesn't reset them
        # What was saved for a model at home. A Claude server doesn't use these (the cloud is always allowed
        # there) but must not overwrite them: on the day the server goes back to a model at home, "never" is still "never".
        self._home_cloud = "ask"
        self._home_remembered: list[dict] = []
        self._lock = threading.RLock()  # requests overlap in threads: a change and its save go in one piece
        if path is not None:
            self._load()

    # --- keeping them ---

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            never = saved["never_send"]
            if isinstance(never, list) and all(category in CATEGORIES for category in never):
                self.settings.never_send = [category for category in CATEGORIES if category in never]
            if saved.get("cloud") in ("never", "ask", "allowed"):
                self._home_cloud = saved["cloud"]
            remembered = [Remembered.model_validate(entry) for entry in saved.get("remembered", [])]
            self._home_remembered = [entry.model_dump(mode="json") for entry in remembered]
            if not self.on_claude:
                self.settings.cloud = self._home_cloud
                self.settings.remembered = remembered
        except (OSError, ValueError, KeyError, TypeError):
            return  # nothing kept yet, or unreadable: the careful defaults stay

    def _keep(self) -> None:
        if self._path is None:
            return
        with self._lock:  # the settings as they are right now, written before another change can be
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                scratch = self._path.with_suffix(".tmp")
                kept = self.settings.model_dump(mode="json")
                if self.on_claude:
                    kept["cloud"], kept["remembered"] = self._home_cloud, self._home_remembered
                scratch.write_text(json.dumps(kept), encoding="utf-8")
                scratch.replace(self._path)
            except OSError as problem:
                log.warning("Couldn't keep the privacy settings: %s", problem.strerror)

    # --- settings ---

    def patch(self, patch: PrivacyPatch) -> Privacy:
        if self.on_claude and patch.cloud == "never":
            raise ApiError(409, "conflict", "June runs on Claude on this server")  # nothing else in the patch applies
        with self._lock:
            if patch.never_send is not None:
                unknown = [category for category in patch.never_send if category not in CATEGORIES]
                if unknown:
                    raise ApiError(422, "invalid_request", f"never_send: unknown category {unknown[0]}")
                self.settings.never_send = [category for category in CATEGORIES if category in patch.never_send]
            if patch.cloud is not None and not self.on_claude and patch.cloud != self.settings.cloud:
                self.settings.cloud = patch.cloud
                self.settings.remembered = []  # a new rule replaces every "don't ask again"
            self._keep()
            return self.settings

    def forget_remembered(self, consent_id: str) -> None:
        """Take back a "don't ask again"."""
        with self._lock:
            kept = [entry for entry in self.settings.remembered if entry.id != consent_id]
            if len(kept) == len(self.settings.remembered):
                raise not_found("Consent")
            self.settings.remembered = kept
            self._keep()

    # --- choosing where a message goes ---

    def touches(self, text: str) -> list[str]:
        """The never-send categories a message is about."""
        return [category for category in self.settings.never_send if _TOUCHES[category].search(text)]

    def kept_spaces(self) -> list[str]:
        """The spaces whose content stays home from a cloud model. A space has a ``cloud`` rule of its own for
        what comes from it (the work space, when meetings come from a notes service), and anything but
        ``allowed`` keeps it home: on a Claude server there is nobody to ask, so ``ask`` keeps it home too."""
        return [space.id for space in getattr(self.settings, "spaces", None) or [] if space.cloud != "allowed"]

    def touches_spaces(self, text: str) -> list[str]:
        """The kept spaces a message is about."""
        return [space for space in self.kept_spaces() if space in _SPACE_WORDS and _SPACE_WORDS[space].search(text)]

    def route(self, agent: str, text: str, images: int) -> Route:
        if self.on_claude:
            # Everything runs on Claude here. `local` stays "local" so chat can say there is no model at home.
            return Route("local" if agent == "local" else "cloud")
        if agent == "local":
            return Route("local")
        if agent == CLOUD_AGENT:
            # You picked the cloud agent yourself, so there is nothing to ask.
            if self.settings.cloud == "never":
                raise ApiError(409, "conflict", "Cloud agents are turned off in your privacy settings")
            return Route("cloud")
        # auto: never-send wins over everything, including a remembered yes.
        if (
            self.settings.cloud == "never"
            or not _NEEDS_WEB.search(text)
            or self.touches(text)
            or (images and "photos" in self.settings.never_send)  # a picture is a photo
        ):
            return Route("local")
        remembered = any(entry.agent == CLOUD_AGENT for entry in self.settings.remembered)
        if self.settings.cloud == "allowed" or remembered:
            return Route("cloud")
        shares = ["Your message"]
        if images:
            shares.append("1 photo" if images == 1 else f"{images} photos")
        return Route("ask", "This needs a web search, which the local model can't do.", shares)

    # --- asking ---

    def ask(self, shares: list[str]) -> tuple[str, asyncio.Future]:
        """A new question for you. The future resolves to your answer."""
        consent_id = f"cns_{secrets.token_hex(6)}"
        self._asked[consent_id] = (asyncio.get_running_loop().create_future(), shares)
        return consent_id, self._asked[consent_id][0]

    def forget(self, consent_id: str) -> None:
        self._asked.pop(consent_id, None)

    def answer(self, consent_id: str, allow: bool, remember: bool) -> None:
        asked = self._asked.pop(consent_id, None)
        if asked is None:
            raise not_found("Consent")  # never asked, already answered, or timed out
        answer, shares = asked
        if allow and remember:
            with self._lock:
                self.settings.remembered.append(Remembered(id=consent_id, agent=CLOUD_AGENT, shares=shares, at=clock.now()))
                self._keep()
        if not answer.done():
            answer.set_result(allow)

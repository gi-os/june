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
import os
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import clock
from .connector_catalog import CONNECTOR_ID
from .errors import ApiError, not_found
from .models import Privacy, PrivacyPatch, Remembered, Space

# What you can forbid from ever leaving home: the source ids, and money. A connector's id (con_notion) can go
# in there too: ``PrivacyStore.categories`` adds the ones this server knows.
CATEGORIES = ("mail", "calendar", "contacts", "photos", "health", "location", "reminders", "messages", "notes", "money")
# What a new setup keeps home. Mail joined the list in 0.11: a server that had saved privacy settings, or was set up
# before it (it already has paired devices), keeps what it had (``LEGACY_NEVER_SEND``), and only a new setup gets this.
DEFAULT_NEVER_SEND = ["mail", "messages", "health", "money", "location"]
LEGACY_NEVER_SEND = ["messages", "health", "money", "location"]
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


def _is_connector(category) -> bool:
    return isinstance(category, str) and bool(CONNECTOR_ID.fullmatch(category))


@dataclass
class Route:
    where: str  # "local", "cloud", or "ask" (cloud, if you say yes)
    reason: str = ""
    shares: list[str] = field(default_factory=list)


class PrivacyStore:
    def __init__(
        self,
        consent_seconds: float,
        on_claude: bool = False,
        path: Path | None = None,
        spaces_file: Path | None = None,
        connector_ids: tuple[str, ...] = (),
        set_up_before: bool = False,
    ) -> None:
        """``set_up_before``: the server was already in use before mail joined the default never-send list, so with no
        saved settings it starts from the older default. The choice is saved at once, so it stays what it was."""
        # A server that runs on Claude has no model at home: the cloud is always allowed, and
        # never_send is what keeps things home. There is nothing to ask and nowhere else to go.
        self.on_claude = on_claude
        self.connector_ids = tuple(connector_ids)  # the connectors this server knows: more than the fixed list can go in never_send
        self.connector_named: Callable[[str], list[str]] = lambda text: []  # the connector ids a message names
        self.settings = Privacy(cloud="allowed" if on_claude else "ask", never_send=list(DEFAULT_NEVER_SEND), remembered=[])
        self.consent_seconds = consent_seconds
        self._spaces_file = spaces_file  # the spaces' rules, kept across restarts
        self.on_change: Callable[[], None] = lambda: None
        self._asked: dict[str, tuple[asyncio.Future, list[str]]] = {}
        self._path = path  # where the settings are kept, so a restart doesn't reset them
        # What was saved for a model at home. A Claude server doesn't use these (the cloud is always allowed
        # there) but must not overwrite them: on the day the server goes back to a model at home, "never" is still "never".
        self._home_cloud = "ask"
        self._home_remembered: list[dict] = []
        self._lock = threading.RLock()  # requests overlap in threads: a change and its save go in one piece
        if path is not None:
            fresh = not path.exists()
            if fresh and set_up_before:
                self.settings.never_send = list(LEGACY_NEVER_SEND)
            self._load()
            if fresh:
                self._keep()  # a new setup's defaults are saved from the first run: a later change to them never moves it

    # --- keeping them ---

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            never = saved["never_send"]
            if isinstance(never, list) and all(category in CATEGORIES or _is_connector(category) for category in never):
                # A connector that isn't in the config any more stays in the list: if it comes back, it is still kept home.
                self.settings.never_send = self._ordered(never)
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

    def categories(self) -> tuple[str, ...]:
        """What can go in never_send: the fixed list, and the connectors this server knows."""
        return (*CATEGORIES, *self.connector_ids)

    def _ordered(self, never: list[str]) -> list[str]:
        """The fixed list's order, then the connectors', then any that the config no longer has."""
        known = self.categories()
        return [*(category for category in known if category in never), *(category for category in never if category not in known)]

    def add_work_space(self, sources: list[str]) -> None:
        """A work meeting service keeps its own rules: no cloud and nothing kept, unless you change them."""
        if not sources:
            return
        rules = {"cloud": "never", "keep_action_items": False}
        try:
            saved = json.loads(self._spaces_file.read_text()).get("work", {}) if self._spaces_file else {}
            Space(id="work", label="Work", sources=sources, **{**rules, **{k: saved[k] for k in rules if k in saved}})
            rules.update({k: saved[k] for k in rules if k in saved})
        except (OSError, ValueError, AttributeError, TypeError):
            pass  # no file yet, or one June can't read: the defaults
        self.settings.spaces = [Space(id="work", label="Work", sources=sources, **rules)]

    def _save_spaces(self) -> None:
        if self._spaces_file is None:
            return
        rules = {space.id: {"cloud": space.cloud, "keep_action_items": space.keep_action_items} for space in self.settings.spaces or []}
        self._spaces_file.parent.mkdir(parents=True, exist_ok=True)
        partial = self._spaces_file.with_suffix(".partial")
        partial.write_text(json.dumps(rules))
        os.replace(partial, self._spaces_file)

    def work(self) -> Space | None:
        return next((space for space in self.settings.spaces or [] if space.id == "work"), None)

    def keeps_work_items(self) -> bool:
        work = self.work()
        return bool(work and work.keep_action_items)

    def patch(self, patch: PrivacyPatch) -> Privacy:
        if self.on_claude and patch.cloud == "never":
            raise ApiError(409, "conflict", "June runs on Claude on this server")  # nothing else in the patch applies
        with self._lock:
            for change in patch.spaces or []:
                if not any(space.id == change.id for space in self.settings.spaces or []):
                    raise ApiError(422, "invalid_request", f"spaces: unknown space {change.id}")
            if patch.never_send is not None:
                # Only what is already in the list may stay without being known (a connector the config dropped).
                unknown = [c for c in patch.never_send if c not in self.categories() and c not in self.settings.never_send]
                if unknown:
                    raise ApiError(422, "invalid_request", f"never_send: unknown category {unknown[0]}")
            for change in patch.spaces or []:
                space = next(space for space in self.settings.spaces or [] if space.id == change.id)
                if change.cloud is not None:
                    space.cloud = change.cloud
                if change.keep_action_items is not None:
                    space.keep_action_items = change.keep_action_items
            if patch.never_send is not None:
                self.settings.never_send = self._ordered(patch.never_send)
            if patch.cloud is not None and not self.on_claude and patch.cloud != self.settings.cloud:
                self.settings.cloud = patch.cloud
                self.settings.remembered = []  # a new rule replaces every "don't ask again"
            self._keep()
            if patch.spaces:
                self._save_spaces()
                self.on_change()
            return self.settings

    def keep_home(self, category: str) -> None:
        """Put a category in never_send now. It only keeps more at home, so it needs nobody's OK (taking it out does)."""
        if category not in self.categories():
            raise ValueError(f"never_send: unknown category {category}")
        with self._lock:
            if category not in self.settings.never_send:
                self.settings.never_send = self._ordered([*self.settings.never_send, category])
                self._keep()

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
        named = set(self.connector_named(text))
        return [
            category for category in self.settings.never_send
            if (category in _TOUCHES and _TOUCHES[category].search(text)) or category in named
        ]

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
        work = self.work()
        if work and _TOUCHES["calendar"].search(text):
            # Meetings may be work meetings, which follow the work space's own rule.
            if work.cloud == "never":
                return Route("local")
            if work.cloud == "ask":
                return Route("ask", "This needs a web search and may share Work meetings.", ["Your message", "Work meetings"])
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

    # --- handing a stuck turn to Claude ---

    def hand_off_blocked(self, text: str, images: int = 0) -> str | None:
        """Why June may not hand this message to Claude by herself when the model at home gets stuck, as a few
        words naming the setting, or None when she may. Nobody picked Claude here, so it is stricter than ``route``:
        only a standing yes counts (the cloud allowed, or a remembered yes), and never-send wins over both."""
        if self.settings.cloud == "never":
            return "the cloud is off in your privacy settings"
        kept = [*self.touches(text), *self.touches_spaces(text)]
        if images and "photos" in self.settings.never_send and "photos" not in kept:
            kept.append("photos")
        if kept:
            return f"it's about {', '.join(kept)}, which your privacy settings keep home"
        if self.settings.cloud != "allowed" and not any(entry.agent == CLOUD_AGENT for entry in self.settings.remembered):
            return "your privacy settings ask before each use of the cloud, so pick Claude for this one or allow the cloud"
        return None

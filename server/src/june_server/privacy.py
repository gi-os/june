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
import os
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import clock
from .errors import ApiError, not_found
from .models import Privacy, PrivacyPatch, Remembered, Space

# What you can forbid from ever leaving home: the source ids, and money.
CATEGORIES = ("mail", "calendar", "contacts", "photos", "health", "location", "reminders", "messages", "notes", "money")
DEFAULT_NEVER_SEND = ["messages", "health", "money", "location"]
CLOUD_AGENT = "claude"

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
    def __init__(self, consent_seconds: float, spaces_file: Path | None = None) -> None:
        self.settings = Privacy(cloud="ask", never_send=list(DEFAULT_NEVER_SEND), remembered=[])
        self.consent_seconds = consent_seconds
        self._spaces_file = spaces_file  # the spaces' rules, kept across restarts
        self.on_change: Callable[[], None] = lambda: None
        self._asked: dict[str, tuple[asyncio.Future, list[str]]] = {}

    # --- settings ---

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
        for change in patch.spaces or []:
            space = next((space for space in self.settings.spaces or [] if space.id == change.id), None)
            if space is None:
                raise ApiError(422, "invalid_request", f"spaces: unknown space {change.id}")
        for change in patch.spaces or []:
            space = next(space for space in self.settings.spaces or [] if space.id == change.id)
            if change.cloud is not None:
                space.cloud = change.cloud
            if change.keep_action_items is not None:
                space.keep_action_items = change.keep_action_items
        if patch.spaces:
            self._save_spaces()
            self.on_change()
        if patch.never_send is not None:
            unknown = [category for category in patch.never_send if category not in CATEGORIES]
            if unknown:
                raise ApiError(422, "invalid_request", f"never_send: unknown category {unknown[0]}")
            self.settings.never_send = [category for category in CATEGORIES if category in patch.never_send]
        if patch.cloud is not None and patch.cloud != self.settings.cloud:
            self.settings.cloud = patch.cloud
            self.settings.remembered = []  # a new rule replaces every "don't ask again"
        return self.settings

    def forget_remembered(self, consent_id: str) -> None:
        """Take back a "don't ask again"."""
        kept = [entry for entry in self.settings.remembered if entry.id != consent_id]
        if len(kept) == len(self.settings.remembered):
            raise not_found("Consent")
        self.settings.remembered = kept

    # --- choosing where a message goes ---

    def touches(self, text: str) -> list[str]:
        """The never-send categories a message is about."""
        return [category for category in self.settings.never_send if _TOUCHES[category].search(text)]

    def route(self, agent: str, text: str, images: int) -> Route:
        if agent == "local":
            return Route("local")
        if agent == CLOUD_AGENT:
            # You picked the cloud agent yourself, so there is nothing to ask.
            if self.settings.cloud == "never":
                raise ApiError(409, "conflict", "Cloud agents are turned off in your privacy settings")
            return Route("cloud")
        # auto: never-send wins over everything, including a remembered yes.
        if self.settings.cloud == "never" or not _NEEDS_WEB.search(text) or self.touches(text):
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
            self.settings.remembered.append(Remembered(id=consent_id, agent=CLOUD_AGENT, shares=shares, at=clock.now()))
        if not answer.done():
            answer.set_result(allow)

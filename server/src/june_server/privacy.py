"""Privacy settings, and the choice between the local model and a cloud one.

The rule the rest follows: nothing leaves home unless you allowed it. With
``agent: "auto"`` the server answers locally unless a message needs something
only a cloud agent can do, and even then only if your settings allow it, or
you say yes when asked.

The "does this need the cloud" test here is a stand-in (a few words in the
message). The real one comes with the real models.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from dataclasses import dataclass, field

from .errors import ApiError, not_found
from .models import Privacy, PrivacyPatch

# What you can forbid from ever leaving home.
CATEGORIES = ("mail", "calendar", "contacts", "photos", "health", "location", "reminders", "messages", "notes", "money")
DEFAULT_NEVER_SEND = ["messages", "health", "money", "location"]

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
    def __init__(self, consent_seconds: float) -> None:
        self.settings = Privacy(cloud="ask", never_send=list(DEFAULT_NEVER_SEND))
        self.consent_seconds = consent_seconds
        self.remembered = False  # you said "don't ask again" for the cloud agent
        self._asked: dict[str, asyncio.Future] = {}

    # --- settings ---

    def patch(self, patch: PrivacyPatch) -> Privacy:
        if patch.never_send is not None:
            unknown = [category for category in patch.never_send if category not in CATEGORIES]
            if unknown:
                raise ApiError(422, "invalid_request", f"never_send: unknown category {unknown[0]}")
            self.settings.never_send = [category for category in CATEGORIES if category in patch.never_send]
        if patch.cloud is not None:
            self.settings.cloud = patch.cloud
            if patch.cloud != "ask":
                self.remembered = False  # a new rule replaces an old "don't ask again"
        return self.settings

    # --- choosing where a message goes ---

    def touches(self, text: str) -> list[str]:
        """The never-send categories a message is about."""
        return [category for category in self.settings.never_send if _TOUCHES[category].search(text)]

    def route(self, agent: str, text: str, images: int) -> Route:
        if agent == "local":
            return Route("local")
        if agent == "claude":
            # You picked the cloud agent yourself, so there is nothing to ask.
            if self.settings.cloud == "never":
                raise ApiError(409, "conflict", "Cloud agents are turned off in your privacy settings")
            return Route("cloud")
        if self.settings.cloud == "never" or not _NEEDS_WEB.search(text) or self.touches(text):
            return Route("local")
        if self.settings.cloud == "allowed" or self.remembered:
            return Route("cloud")
        shares = ["Your message"]
        if images:
            shares.append("1 photo" if images == 1 else f"{images} photos")
        return Route("ask", "This needs a web search, which the local model can't do.", shares)

    # --- asking ---

    def ask(self) -> tuple[str, asyncio.Future]:
        """A new question for you. The future resolves to your answer."""
        consent_id = f"cns_{secrets.token_hex(6)}"
        self._asked[consent_id] = asyncio.get_running_loop().create_future()
        return consent_id, self._asked[consent_id]

    def forget(self, consent_id: str) -> None:
        self._asked.pop(consent_id, None)

    def answer(self, consent_id: str, allow: bool, remember: bool) -> None:
        asked = self._asked.pop(consent_id, None)
        if asked is None:
            raise not_found("Consent")  # never asked, already answered, or timed out
        if allow and remember:
            self.remembered = True
        if not asked.done():
            asked.set_result(allow)

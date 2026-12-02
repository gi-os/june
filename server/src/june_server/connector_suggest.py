"""June notices she could use a service, and suggests connecting it.

Plain rules on what is already at home, never a call to any service:

- mail from a service's domains (the inbox store),
- you name the service in chat,
- you ask for something it would do ("add this to my Notion", "put it on my todo list").

A suggestion has a one-line ``why``. At most three are open at once, and "Not now" drops one for 90 days.
Nothing here reaches a service: that only starts when you sign in to it.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
from pathlib import Path

from .connector_catalog import Entry
from .mcp_signin import write_private

MOST_OPEN = 3
SNOOZE = dt.timedelta(days=90)
MAIL_SINCE = dt.timedelta(days=90)  # how far back mail counts
MAIL_AT_LEAST = 2  # messages from a service's domains before it is worth a suggestion
MOST_WORDS = 4000  # characters of a message looked at

# Words that make a message a request, so a service named next to one is something you want done with it.
_ASKS_FOR = re.compile(
    r"\b(add|save|put|write|create|make|post|send|share|schedule|book|log|file|update|move|find|search|"
    r"look up|check|show|list|pull up|read|get|open|sync)\b",
    re.IGNORECASE,
)


def why_mail(entry: Entry) -> str:
    return f"You get mail from {entry.name}"


def why_named(entry: Entry, text: str) -> str:
    return f"You asked June to use {entry.name}" if _ASKS_FOR.search(text) else f"You mentioned {entry.name}"


def why_asked(entry: Entry) -> str:
    return f"You asked for something {entry.name} can do"


def from_chat(entries: list[Entry], text: str) -> list[tuple[Entry, str]]:
    """The services a message calls for, each with its reason: named in it, or asked for without naming."""
    text = text[:MOST_WORDS]
    found = []
    for entry in entries:
        if entry.named_in(text):
            found.append((entry, why_named(entry, text)))
        elif any(re.search(pattern, text, re.IGNORECASE) for pattern in entry.asks):
            found.append((entry, why_asked(entry)))
    return found


def from_mail(entries: list[Entry], senders: list[tuple[str, int]]) -> list[tuple[Entry, str]]:
    """The services whose domains wrote to you at least a couple of times, the most mail first.
    ``senders`` is (address, how many messages)."""
    counts = {entry.id: sum(count for address, count in senders if entry.mail_from(address)) for entry in entries}
    found = [(entry, why_mail(entry)) for entry in entries if counts[entry.id] >= MAIL_AT_LEAST]
    return sorted(found, key=lambda pair: -counts[pair[0].id])


class Suggestions:
    """What June has suggested and what you said not now to, kept in a private file (a stand-in in memory when ``path`` is None)."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._open: dict[str, dict] = {}  # id -> {"why", "at"}
        self._snoozed: dict[str, str] = {}  # id -> when it may be suggested again
        if path is not None:
            self._load()

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text())
            opened = {key: value for key, value in saved.get("open", {}).items() if isinstance(value, dict) and isinstance(value.get("why"), str)}
            snoozed = {key: value for key, value in saved.get("snoozed", {}).items() if isinstance(value, str)}
        except (OSError, ValueError, AttributeError):
            return  # nothing kept yet, or unreadable: start with none
        self._open, self._snoozed = opened, snoozed

    def _keep(self) -> None:
        if self._path is None:
            return
        try:
            write_private(self._path, json.dumps({"open": self._open, "snoozed": self._snoozed}))
        except OSError:  # a full disk: they still show, they just aren't saved this time
            pass

    @staticmethod
    def _when(text: str | None) -> dt.datetime | None:
        try:
            moment = dt.datetime.fromisoformat(text or "")
        except ValueError:
            return None
        return moment if moment.tzinfo else moment.astimezone()

    def snoozed(self, entry_id: str, now: dt.datetime) -> bool:
        until = self._when(self._snoozed.get(entry_id))
        return until is not None and until > now

    def open_ids(self, usable) -> list[str]:
        """The open suggestions that still make sense (``usable`` says whether a service can still be suggested),
        newest first. Any other is dropped."""
        with self._lock:
            gone = [key for key in self._open if not usable(key)]
            for key in gone:
                del self._open[key]
            if gone:
                self._keep()
            # Newest first; two in the same second, the one opened later first.
            ranked = sorted(((self._open[key].get("at", ""), n, key) for n, key in enumerate(self._open)), reverse=True)
            return [key for _, _, key in ranked]

    def why(self, entry_id: str) -> str | None:
        with self._lock:
            return (self._open.get(entry_id) or {}).get("why")

    def at(self, entry_id: str) -> dt.datetime | None:
        with self._lock:
            return self._when((self._open.get(entry_id) or {}).get("at"))

    def add(self, entry_id: str, why: str, now: dt.datetime, usable) -> bool:
        """Open a suggestion, unless it is open, snoozed, or three are open already."""
        with self._lock:
            if entry_id in self._open or self.snoozed(entry_id, now) or len(self.open_ids(usable)) >= MOST_OPEN:
                return False
            self._open[entry_id] = {"why": why, "at": now.isoformat(timespec="seconds")}
            self._snoozed.pop(entry_id, None)
            self._keep()
            return True

    def not_now(self, entry_id: str, now: dt.datetime) -> None:
        """Drop a suggestion for 90 days."""
        with self._lock:
            self._open.pop(entry_id, None)
            self._snoozed[entry_id] = (now + SNOOZE).isoformat(timespec="seconds")
            self._keep()

    def done(self, entry_id: str) -> None:
        """It is connected: nothing to suggest."""
        with self._lock:
            if self._open.pop(entry_id, None) is not None:
                self._keep()

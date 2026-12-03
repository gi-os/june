"""Notes from apps (contract 0.11, "Notes from apps"): what a background part hands June, checked and kept.

A background run has no hands. All it can do is print notes, the items each rests on, and its cache. June checks every
note, in this order (``docs/app-packages.md``, "What June checks on every note"):

1. **Shape and sizes.** A run whose output doesn't fit fails as a whole: the last notes stay.
2. **Clean text.** Control characters and text-direction marks go; ``redact.redact`` runs on texts, titles and fields.
3. **Links.** ``https``, a host the app lists and the owner approved, no user or password. Others are dropped.
4. **Grounding.** Every id in ``about`` is an item of this run. Every number and date in the text is in those items.
   ``act.tool`` is one of this app's tools, and every value in ``act.arguments`` is in those items or in the tool's
   own list of values. A note that fails is kept with ``checked: false`` and no act, and nothing acts on it.
5. **Repeats.** A note whose ``key`` was seen in the last 7 days replaces the old one: no new card, no new push.
6. **Expiry.** 7 days unless the app says less, at most 30.

A note is outside text. ``fenced`` is the only way one reaches a prompt.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ..redact import fence, redact

MOST_NOTES = 20
MOST_ITEMS = 200
MOST_FIELDS = 20
KEEP = dt.timedelta(days=30)
REPEAT = dt.timedelta(days=7)
EXPIRES = dt.timedelta(days=7)
LONGEST = dt.timedelta(days=30)
PRIORITIES = ("low", "normal", "high")
STATUSES = ("new", "shown", "kept", "not_now", "acted", "asked", "muted", "expired")
_KEY = re.compile(r"^[A-Za-z0-9:_-]{1,64}$")  # the design says a-z, and its own example is due-L124
_STRIP = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_NUMBER = re.compile(r"(?<![\w.])\$?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?")
MONTHS = {name: number for number, names in enumerate(
    (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
     ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december")), 1) for name in names}  # fmt: skip
_DATE_WORDS = re.compile(r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


class NotesError(ValueError):
    """A run's output that doesn't fit, as a whole. The last notes stay; the app says "Couldn't check"."""


def clean(text, most: int) -> str:
    return redact(_STRIP.sub("", str(text or "")).strip())[:most]


@dataclass
class Item:
    id: str
    title: str
    fields: dict = field(default_factory=dict)

    def words(self) -> list[str]:
        """Everything a note's numbers, dates and act may be grounded in: its id (and each part of it), title and fields."""
        return [self.id, *self.id.split(":"), self.title, *(str(value) for value in self.fields.values())]


@dataclass
class Note:
    id: str
    app_id: str
    key: str
    text: str
    priority: str
    account: str
    items: list[Item]
    at: str
    expires_at: str
    links: list[dict] = field(default_factory=list)
    act: dict | None = None
    checked: bool = True
    why: str = ""  # why it couldn't be checked (for the log, never shown to a model)
    status: str = "new"
    card_id: str = ""
    proposal_id: str = ""
    activity_id: str = ""
    run: str = ""  # the background run it came from

    def api(self) -> dict:
        """The contract's ``Note``."""
        out: dict = {
            "id": self.id, "app_id": self.app_id, "key": self.key, "text": self.text, "priority": self.priority,
            "items": [{"source": {"kind": "app", "id": item.id, "title": item.title, "at": self.at}, "fields": item.fields} for item in self.items],
            "checked": self.checked, "status": self.status, "at": self.at, "expires_at": self.expires_at,
        }  # fmt: skip
        if self.account:
            out["account"] = self.account
        if self.links:
            out["links"] = self.links
        if self.act and self.checked:
            out["act"] = self.act
        for key in ("card_id", "proposal_id", "activity_id"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        return out

    def fenced(self, app_name: str) -> str:
        """The note and its items as outside text from its app: the only way a note reaches a prompt."""
        lines = [f"Note {self.key} ({self.priority}): {self.text}"]
        lines += [f"Item {item.id}: {item.title} " + json.dumps(item.fields, ensure_ascii=False, sort_keys=True) for item in self.items]
        if self.act and self.checked:
            lines.append(f"It suggests: {self.act['tool']} " + json.dumps(self.act.get("arguments", {}), ensure_ascii=False, sort_keys=True))
        return fence("\n".join(lines), f"{app_name} app note")


def _numbers(text: str) -> list[str]:
    """The numbers a text states, normalized: ``$1,284.20`` is ``1284.20``, ``84`` is ``84``."""
    found = []
    for whole, fraction in _NUMBER.findall(_ISO.sub(" ", _DATE_WORDS.sub(" ", text))):
        found.append(whole.replace(",", "") + (f".{fraction}" if fraction else ""))
    return found


def _number_in(number: str, words: list[str]) -> bool:
    plain = [_numbers(word) for word in words]
    try:
        value = float(number)
    except ValueError:
        return False
    return any(abs(float(other) - value) < 1e-9 for many in plain for other in many) or any(number in word for word in words)


def _dates_in(text: str, words: list[str]) -> bool:
    """Each date the text states (``Dec 4``, ``2026-12-04``) is one of the items' dates."""
    joined = " ".join(words)
    for year, month, day in _ISO.findall(text):
        if f"{year}-{month}-{day}" not in joined:
            return False
    for month_name, day in _DATE_WORDS.findall(text):
        month = MONTHS[month_name.lower().rstrip(".")]
        if not re.search(rf"\d{{4}}-{month:02d}-{int(day):02d}\b", joined):
            return False
    return True


def _scalars(value) -> list[str]:
    if isinstance(value, dict):
        return [text for item in value.values() for text in _scalars(item)]
    if isinstance(value, list):
        return [text for item in value for text in _scalars(item)]
    if isinstance(value, bool) or value is None:
        return []
    return [str(value)]


def grounded_values(arguments: dict, items: list[Item], schema: dict | None, fixed: set[str] = frozenset()) -> bool:
    """Every value in ``arguments`` is in the items (an id or a part of one, a title, a field), in the schema's own
    list of values, or a fixed value (a money tool's fixed currency)."""
    words = {word.strip() for item in items for word in item.words()}
    properties = (schema or {}).get("properties") or {}
    for key, value in (arguments or {}).items():
        enum = (properties.get(key) or {}).get("enum") if isinstance(properties.get(key), dict) else None
        for text in _scalars(value):
            if text in words or text in fixed or (enum and value in enum):
                continue
            return False
    return True


def check(out: dict, *, app_id: str, account: str, tools: dict, hosts: set[str], now: dt.datetime, run: str = "") -> list[Note]:
    """The notes of one run, checked. ``tools`` maps each of the app's tools to its input schema and fixed values.
    Raises NotesError when the output as a whole doesn't fit."""
    notes_in, items_in = out.get("notes", []), out.get("items", [])
    if not isinstance(notes_in, list) or not isinstance(items_in, list):
        raise NotesError("notes and items are lists")
    if len(notes_in) > MOST_NOTES or len(items_in) > MOST_ITEMS:
        raise NotesError(f"At most {MOST_NOTES} notes and {MOST_ITEMS} items a run")
    items: dict[str, Item] = {}
    for raw in items_in:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not isinstance(raw.get("title"), str):
            raise NotesError("Each item has an id and a title")
        fields_in = raw.get("fields") or {}
        if not isinstance(fields_in, dict) or len(fields_in) > MOST_FIELDS:
            raise NotesError("An item has up to 20 fields")
        item_id = clean(raw["id"], 64)
        if not item_id or item_id in items or len(raw["id"]) > 64:
            raise NotesError("Item ids are unique in a run, up to 64 characters")
        fields = {clean(key, 40): clean(value, 200) for key, value in fields_in.items() if isinstance(key, str) and isinstance(value, (str, int, float))}
        items[item_id] = Item(item_id, clean(raw["title"], 120), fields)
    notes = []
    seen_keys = set()
    for raw in notes_in:
        if not isinstance(raw, dict):
            raise NotesError("Each note is an object")
        key = str(raw.get("key", ""))
        if not _KEY.match(key) or key in seen_keys:
            raise NotesError("Each note has its own key: letters, digits, :, _ and -, up to 64")
        seen_keys.add(key)
        text = clean(raw.get("text"), 280)
        if not text or len(str(raw.get("text", ""))) > 280:
            raise NotesError("A note's text is up to 280 characters")
        priority = raw.get("priority", "normal")
        if priority not in PRIORITIES:
            raise NotesError("priority is low, normal or high")
        about = raw.get("about")
        if not isinstance(about, list) or not 1 <= len(about) <= 10 or not all(isinstance(ref, str) for ref in about):
            raise NotesError("A note is about 1 to 10 items")
        expires = now + EXPIRES
        if raw.get("expires") is not None:
            try:
                wanted = dt.datetime.fromisoformat(str(raw["expires"]))
                wanted = wanted if wanted.tzinfo else wanted.replace(tzinfo=now.tzinfo)
            except ValueError:
                raise NotesError("expires is a time") from None
            expires = min(wanted, now + LONGEST)
        note = Note(
            id="nte_" + secrets.token_hex(6), app_id=app_id, key=key, text=text, priority=priority, account=account,
            items=[items[ref] for ref in about if ref in items], at=now.isoformat(), expires_at=expires.isoformat(), run=run,
        )  # fmt: skip
        for link in (raw.get("links") or [])[:3]:
            if not isinstance(link, dict):
                continue
            url = str(link.get("url", ""))
            try:
                parts = urlsplit(url)
            except ValueError:
                continue
            if parts.scheme == "https" and (parts.hostname or "") in hosts and not parts.username and not parts.password and not parts.port:
                note.links.append({"label": clean(link.get("label") or parts.hostname, 40), "url": url[:500]})
        act = raw.get("act")
        if act is not None:
            if not isinstance(act, dict) or not isinstance(act.get("tool"), str) or not isinstance(act.get("arguments", {}), dict):
                raise NotesError("act is a tool and its arguments")
            if len(json.dumps(act.get("arguments", {}))) > 2048:
                raise NotesError("act's arguments are up to 2 KB")
            note.act = {"tool": act["tool"], "arguments": act.get("arguments", {}), "label": clean(act.get("label") or "Do it", 24)}
        # Grounding.
        why = ""
        if len(note.items) != len(about):
            why = "it points at items this run didn't return"
        words = [word for item in note.items for word in item.words()]
        if not why and not all(_number_in(number, words) for number in _numbers(text)):
            why = "a number in it isn't in its items"
        if not why and not _dates_in(text, words):
            why = "a date in it isn't in its items"
        if not why and note.act is not None:
            spec = tools.get(note.act["tool"])
            if spec is None:
                why = "its act isn't one of the app's tools"
            elif not grounded_values(note.act["arguments"], note.items, spec.get("schema"), spec.get("fixed", set())):
                why = "its act's arguments aren't from its items"
        if why:
            note.checked, note.why, note.act = False, why, None
        notes.append(note)
    return notes


class NoteBook:
    """One app's notes, kept 30 days, in ``notes.json`` in the app's folder."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> list[Note]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        notes = []
        for item in raw if isinstance(raw, list) else []:
            try:
                item["items"] = [Item(**entry) for entry in item.get("items", [])]
                notes.append(Note(**{key: value for key, value in item.items() if key in Note.__dataclass_fields__}))
            except TypeError:
                continue
        return notes

    def _save(self, notes: list[Note]) -> None:
        from .store import _write

        _write(self.path, json.dumps([asdict(note) for note in notes], ensure_ascii=False))

    def all(self, now: dt.datetime) -> list[Note]:
        """Newest first, the last 30 days, with expired ones marked."""
        with self._lock:
            notes = [note for note in self._load() if dt.datetime.fromisoformat(note.at) > now - KEEP]
            for note in notes:
                if note.status not in ("acted", "expired") and dt.datetime.fromisoformat(note.expires_at) <= now:
                    note.status = "expired"
            return sorted(notes, key=lambda note: note.at, reverse=True)

    def get(self, note_id: str, now: dt.datetime) -> Note | None:
        return next((note for note in self.all(now) if note.id == note_id), None)

    def add(self, notes: list[Note], now: dt.datetime) -> list[tuple[Note, Note | None]]:
        """Keep a run's notes. Each comes back with the note it replaced (same key in the last 7 days), whose id,
        card and status it keeps, so a repeat makes no new card and no new push."""
        with self._lock:
            kept = self.all(now)
            out = []
            for note in notes:
                old = next((n for n in kept if n.key == note.key and n.account == note.account and dt.datetime.fromisoformat(n.at) > now - REPEAT), None)
                if old is not None:
                    note.id, note.card_id, note.status = old.id, old.card_id, old.status if old.status in ("kept", "not_now", "acted", "asked") else "shown"
                    note.proposal_id, note.activity_id = old.proposal_id, old.activity_id
                    kept.remove(old)
                kept.append(note)
                out.append((note, old))
            self._save(kept)
            return out

    def update(self, note: Note, now: dt.datetime) -> None:
        with self._lock:
            kept = [n for n in self.all(now) if n.id != note.id]
            kept.append(note)
            self._save(kept)

    def today(self, now: dt.datetime) -> list[Note]:
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return [note for note in self.all(now) if dt.datetime.fromisoformat(note.at) >= start]

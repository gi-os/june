"""What June did (contract 0.9): every change June makes, newest first, with Undo where it can be undone.

An append-only log, ``<data_dir>/activity.jsonl`` (mode 600), kept for 90 days. Each line is an item that was
made or a note that an item was undone; nothing is rewritten except when old items are dropped.

Anything that changes something calls ``record()``. What Undo needs is kept with the item, as a name and a
few arguments, so it still works after a restart: ``on_undo(name, handler)`` says what to do for that name.
Things that were sent or bought are recorded with no undo.

    state.activity.record("made", "Made the Budget app", why="You connected your cards", on_her_own=True,
                          link="june://apps/app_1", undo=Undo("app.remove", "Remove", {"id": "app_1"}))

The handler is called with the arguments. It may be async. It raises ``ApiError(409, ...)`` when the change
can't be taken back any more (what it changed was changed again since), and the item stays as it was.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import inspect
import json
import logging
import os
import secrets
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from . import clock
from .errors import ApiError, not_found
from .models import Body, IsoTime, Model

log = logging.getLogger("june.activity")

KEEP_DAYS = 90
MAIL_ORDERS = "mail_orders"  # the ``noun`` of an entry that says a mail tried to give June orders: the recap puts it first, in words of its own
RECAP_AT = "20:00"  # the evening recap card and push come after this time, if June did anything on her own

ActivityKind = Literal["made", "changed", "removed", "sent", "filed", "scheduled", "connected", "remembered", "ran", "bought", "other"]


class ActivityUndo(Model):
    label: str
    until: IsoTime | None = None


class Activity(Model):
    id: str
    at: IsoTime
    kind: ActivityKind
    title: str
    detail: str | None = None
    why: str | None = None
    on_her_own: bool
    link: str | None = None
    undo: ActivityUndo | None = None
    undone_at: IsoTime | None = None


class ActivityPage(Model):
    items: list[Activity]
    more: bool | None = None


class UndoBody(Body):
    pass


@dataclass
class Undo:
    """How an item can be taken back: the handler's name, the label on the button, what the handler needs."""

    how: str
    label: str = "Undo"
    args: dict = field(default_factory=dict)
    until: dt.datetime | None = None


# What the recap says for each kind, and the word for one thing when the item doesn't say which.
_PHRASE = {
    "made": ("made", "thing"),
    "changed": ("changed", "thing"),
    "removed": ("removed", "thing"),
    "sent": ("sent", "message"),
    "filed": ("filed", "item"),
    "scheduled": ("scheduled", "thing"),
    "connected": ("connected", "service"),
    "remembered": ("remembered", "thing"),
    "ran": ("ran", "thing"),
    "bought": ("bought", "thing"),
    "other": ("did", "other thing"),
}
MOST_PHRASES = 3


def _plural(noun: str, count: int) -> str:
    if count == 1:
        return noun
    return noun[:-1] + "ies" if noun.endswith("y") and not noun.endswith(("ay", "ey", "oy", "uy")) else noun + "s"


def counted(items: list[dict]) -> list[str]:
    """What the items come to, as the recap says it ("filed 12 emails"): counts and kinds only, never what an item was about."""
    counts: Counter[tuple[str, str]] = Counter()
    orders = 0
    for item in items:
        if item.get("noun") == MAIL_ORDERS:
            orders += int(item.get("count", 1))
            continue
        verb, noun = _PHRASE[item["kind"]]
        counts[(item["kind"], item.get("noun") or noun)] += int(item.get("count", 1))
    # A mail that tried to give June orders comes first, so it is never the thing "and more" leaves out.
    phrases = [f"ignored {orders} {'mail' if orders == 1 else 'mails'} that tried to give me orders"] if orders else []
    for (kind, noun), count in counts.most_common():
        phrases.append(f"{_PHRASE[kind][0]} {count} {_plural(noun, count)}")
    return phrases


class ActivityLog:
    def __init__(self, path: Path | None) -> None:
        self._path = path  # None: kept in memory only (the sample server)
        self._lock = threading.RLock()
        self._items: list[dict] = []  # oldest first
        self._handlers: dict[str, Callable] = {}
        self._available: dict[str, Callable[[dict], bool]] = {}  # how -> whether an item can still be taken back
        self._load()

    # --- keeping it ---

    def _load(self) -> None:
        if self._path is None:
            return
        try:
            # Split on "\n" only: splitlines() also cuts at U+2028, U+0085 and friends, which can sit in a record.
            lines = self._path.read_text(encoding="utf-8").split("\n")
        except FileNotFoundError:
            return
        except OSError:
            log.warning("activity.jsonl can't be read, so What June Did starts empty")
            return
        by_id: dict[str, dict] = {}
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("e") == "add" and entry.get("id"):
                by_id[entry["id"]] = entry
                self._items.append(entry)
            elif entry.get("e") == "undone" and entry.get("id") in by_id:
                by_id[entry["id"]]["undone_at"] = entry.get("at")
        self._forget_old(rewrite=True)

    def _append(self, entry: dict) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # Private from the first byte: created mode 600 (the umask can only take more away), not chmod afterwards.
            fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")  # ASCII only: a line separator in a title is escaped
        except OSError as problem:
            log.warning("Couldn't write to the activity log (%s)", problem.strerror)

    def _forget_old(self, *, rewrite: bool = False) -> None:
        """Drop what is older than 90 days. The file is written again only when something was dropped."""
        cutoff = (clock.now() - dt.timedelta(days=KEEP_DAYS)).isoformat()[:19]
        kept = [item for item in self._items if str(item.get("at", ""))[:19] >= cutoff]
        if len(kept) == len(self._items) and not rewrite:
            return
        dropped = len(kept) != len(self._items)
        self._items = kept
        if not dropped or self._path is None:
            return
        lines = []
        for item in kept:
            undone = item.get("undone_at")
            lines.append(json.dumps({k: v for k, v in item.items() if k != "undone_at"}))
            if undone:
                lines.append(json.dumps({"e": "undone", "id": item["id"], "at": undone}))
        try:
            fd, scratch = tempfile.mkstemp(dir=self._path.parent, prefix="activity.")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + ("\n" if lines else ""))
            os.replace(scratch, self._path)
        except OSError as problem:
            log.warning("Couldn't tidy the activity log (%s)", problem.strerror)

    # --- recording ---

    def on_undo(self, how: str, handler: Callable, *, available: Callable[[dict], bool] | None = None) -> None:
        """Say what to do to take back an item whose undo is named ``how``. ``available(args)`` says whether an item
        can still be taken back, for what may have changed since (a sign-in that was replaced): when it says no, the
        item shows no Undo."""
        self._handlers[how] = handler
        if available is None:
            self._available.pop(how, None)
        else:
            self._available[how] = available

    def record(
        self,
        kind: ActivityKind,
        title: str,
        *,
        detail: str | None = None,
        why: str | None = None,
        on_her_own: bool = False,
        link: str | None = None,
        undo: Undo | None = None,
        count: int = 1,
        noun: str | None = None,
        key: str | None = None,
        at: dt.datetime | None = None,
    ) -> str:
        """Write down something June changed. Returns the item's id (``atv_…``).

        ``on_her_own`` is False for what she did after you asked or approved. ``count`` and ``noun`` are for the
        evening recap ("filed 12 emails"). ``key`` makes the call safe to repeat: a second item with the same key
        isn't written, and the first one's id comes back."""
        with self._lock:
            if key is not None:
                found = next((item for item in self._items if item.get("key") == key), None)
                if found is not None:
                    return found["id"]
            moment = (at or clock.now()).replace(microsecond=0)
            entry: dict = {
                "e": "add",
                "id": "atv_" + secrets.token_hex(6),
                "at": moment.isoformat(),
                "kind": kind,
                "title": " ".join(title.split())[:200],
                "on_her_own": bool(on_her_own),
            }
            for name, value in (("detail", detail), ("why", why), ("link", link), ("key", key), ("noun", noun)):
                if value:
                    entry[name] = " ".join(str(value).split()) if name != "key" else value
            if count != 1:
                entry["count"] = max(1, int(count))
            if undo is not None:
                entry["undo"] = {
                    "how": undo.how,
                    "label": undo.label,
                    "args": undo.args,
                    **({"until": undo.until.replace(microsecond=0).isoformat()} if undo.until else {}),
                }
            self._items.append(entry)
            self._append(entry)
            self._forget_old()
            return entry["id"]

    # --- reading ---

    def id_for(self, key: str) -> str | None:
        """The id of the item written with this ``key`` (see ``record``), if there is one."""
        with self._lock:
            return next((item["id"] for item in self._items if item.get("key") == key), None)

    def _undoable(self, item: dict, now: dt.datetime) -> bool:
        undo = item.get("undo")
        if not undo or item.get("undone_at") or undo.get("how") not in self._handlers:
            return False
        until = undo.get("until")
        if until and dt.datetime.fromisoformat(until) <= now:
            return False
        check = self._available.get(undo["how"])
        if check is None:
            return True
        try:
            return bool(check(undo.get("args") or {}))
        except Exception:  # noqa: BLE001 - when it can't be told, offering no Undo is the safe answer
            return False

    def view(self, item: dict, now: dt.datetime | None = None) -> Activity:
        now = now or clock.now()
        undo = None
        if self._undoable(item, now):
            undo = ActivityUndo(label=item["undo"]["label"], until=item["undo"].get("until"))
        return Activity(
            id=item["id"],
            at=item["at"],
            kind=item["kind"],
            title=item["title"],
            detail=item.get("detail"),
            why=item.get("why"),
            on_her_own=item["on_her_own"],
            link=item.get("link"),
            undo=undo,
            undone_at=item.get("undone_at"),
        )

    def page(self, before: str | None = None, limit: int = 50) -> ActivityPage:
        """Newest first: the ``limit`` items older than ``before`` (an id), or the newest."""
        with self._lock:
            now = clock.now()
            items = list(reversed(self._items))
            if before is not None:
                index = next((n for n, item in enumerate(items) if item["id"] == before), None)
                items = [] if index is None else items[index + 1 :]
            shown = items[:limit]
            return ActivityPage(items=[self.view(item, now) for item in shown], more=True if len(items) > limit else None)

    def between(self, first: dt.date, last: dt.date) -> list[dict]:
        """The items from the first of these days to the last (days on the clock's own zone), by the time they were made, oldest
        first. Copies, to read."""
        with self._lock:
            zone = clock.now().tzinfo
            made = [(dt.datetime.fromisoformat(item["at"]), item) for item in self._items]
            return [dict(item) for at, item in sorted(made, key=lambda pair: pair[0]) if first <= at.astimezone(zone).date() <= last]

    def get(self, activity_id: str) -> Activity:
        with self._lock:
            item = next((item for item in self._items if item["id"] == activity_id), None)
            if item is None:
                raise not_found("Activity")
            return self.view(item)

    # --- undoing ---

    async def undo(self, activity_id: str) -> Activity:
        """Take an item back. 409 once it can't be (it was sent, it never had an undo, or ``until`` passed); the
        same item again changes nothing."""
        with self._lock:
            item = next((item for item in self._items if item["id"] == activity_id), None)
            if item is None:
                raise not_found("Activity")
            if item.get("undone_at"):
                return self.view(item)
            if not self._undoable(item, clock.now()):
                raise ApiError(409, "conflict", "This can't be undone any more")
            undo = item["undo"]
        handler = self._handlers[undo["how"]]
        try:
            done = handler(undo.get("args") or {})
            if inspect.isawaitable(done):
                await done
        except ApiError:
            raise
        except Exception as problem:  # the item stays as it was; the words never carry what the handler held
            log.warning("Undo %s failed (%s)", undo["how"], type(problem).__name__)
            raise ApiError(409, "conflict", "This can't be undone any more") from None
        with self._lock:
            if not item.get("undone_at"):
                item["undone_at"] = clock.now().replace(microsecond=0).isoformat()
                self._append({"e": "undone", "id": item["id"], "at": item["undone_at"]})
            return self.view(item)

    # --- the evening recap ---

    def on_her_own(self, day: dt.date) -> list[dict]:
        with self._lock:
            return [
                item
                for item in self._items
                if item["on_her_own"] and dt.datetime.fromisoformat(item["at"]).astimezone(clock.now().tzinfo).date() == day
            ]

    def recap(self, day: dt.date) -> str | None:
        """"Today I filed 12 emails and made 1 app", counts and kinds only (never what the items were about), or
        None when June did nothing on her own that day."""
        done = self.on_her_own(day)
        if not done:
            return None
        phrases = counted(done)
        more = len(phrases) > MOST_PHRASES
        phrases = phrases[:MOST_PHRASES]
        text = ", ".join(phrases[:-1]) + (" and " if len(phrases) > 1 else "") + phrases[-1]
        return f"Today I {text}" + (" and more" if more else "")

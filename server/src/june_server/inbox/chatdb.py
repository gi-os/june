"""Messages for the inbox: from the Messages reader when there is one, else from ``chat.db`` in this process.

The reading itself is in ``june_reader.chatdb``. With the zones on (``server/docs/zones.md``) a
separate program, the reader, runs it under its own account with Full Disk Access, and this server
has neither: ``[inbox] chat_db`` then names the reader's socket (a path ending in ``.sock``), and the
calls here ask the reader instead. The reader hands over texts with codes, sign-in links and card
numbers already taken out. Without a reader, the calls read the database here, as before.
"""

from __future__ import annotations

import datetime as dt
import sqlite3  # noqa: F401  (tests reach the module through here)
from pathlib import Path

from june_keys import wire
from june_reader import chatdb as _db
from june_reader.chatdb import (  # noqa: F401  (the inbox and its tests use these names from here)
    APPLE_EPOCH,
    OBJECT_REPLACEMENT,
    TAPBACKS,
    ChatDbError,
    Text,
    _process,
    apple_time,
    apple_value,
    decode_body,
    opened,
)

from ..zones import is_reader

MOST_ANSWER = 64_000_000
_reader_program = ""  # which program needs Full Disk Access, as the reader last said


def _ask(path: Path, method: str, route: str, body: dict | None = None):
    """One request to the reader. Raises ``ChatDbError`` as reading the database would."""
    global _reader_program
    try:
        status, value, _ = wire.call(path, method, route, body, timeout=120, most=MOST_ANSWER)
    except wire.Unreachable:
        raise ChatDbError("missing", "The Messages reader doesn't answer") from None
    if status == 503 and isinstance(value, dict):
        _reader_program = str(value.get("program") or "")
        raise ChatDbError(str(value.get("kind") or "broken"), str(value.get("error") or "The Messages database can't be read"))
    if status != 200 or not isinstance(value, dict):
        raise ChatDbError("broken", "The Messages reader didn't answer as it should")
    return value


def _stamp(moment: dt.datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def _text(item: dict) -> Text:
    return Text(
        guid=str(item["guid"]),
        chat=str(item["chat"]),
        chat_name=str(item.get("chat_name") or ""),
        group=bool(item.get("group")),
        handle=str(item.get("handle") or ""),
        me=bool(item.get("me")),
        at=dt.datetime.fromisoformat(item["at"]),
        text=str(item.get("text") or ""),
        others=[str(h) for h in item.get("others") or []],
    )


def probe(path: Path) -> str:
    """ok, no_access (Full Disk Access is missing) or missing (no Messages data here, or no reader)."""
    if not is_reader(path):
        return _db.probe(path)
    global _reader_program
    try:
        status, value, _ = wire.call(path, "GET", "/status", timeout=10)
    except wire.Unreachable:
        return "missing"
    if status != 200 or not isinstance(value, dict):
        return "missing"
    _reader_program = str(value.get("program") or "")
    state = str(value.get("messages") or "missing")
    return state if state in ("ok", "no_access", "missing") else "missing"


def read(path: Path, since: dt.datetime, before: dt.datetime | None = None, chat: str | None = None) -> list[Text]:
    """Texts with a time from ``since`` up to ``before``, oldest first, from one chat (by its guid) if ``chat`` is given."""
    if not is_reader(path):
        return _db.read(path, since, before, chat)
    found = _ask(path, "POST", "/read", {"since": _stamp(since), "before": _stamp(before), "chat": chat})
    try:
        return [_text(item) for item in found.get("texts") or []]
    except (KeyError, TypeError, ValueError):
        raise ChatDbError("broken", "The Messages reader didn't answer as it should") from None


def ids_between(path: Path, since: dt.datetime, before: dt.datetime | None) -> set[str]:
    """The guids of the messages in a time window, to tell which ones were deleted."""
    if not is_reader(path):
        return _db.ids_between(path, since, before)
    return {str(guid) for guid in _ask(path, "POST", "/ids", {"since": _stamp(since), "before": _stamp(before)}).get("ids") or []}


def oldest(path: Path) -> dt.datetime | None:
    if not is_reader(path):
        return _db.oldest(path)
    at = _ask(path, "GET", "/oldest").get("at")
    return dt.datetime.fromisoformat(at) if at else None


def responsible_program(pid: int | None = None, lookup=_process) -> str:
    """The program that needs Full Disk Access: the reader's, when a reader said so, else this server's
    (see ``june_reader.chatdb.responsible_program``)."""
    if _reader_program and pid is None:
        return _reader_program
    return _db.responsible_program(pid, lookup)

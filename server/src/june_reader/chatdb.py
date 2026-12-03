"""Reading Messages from ``chat.db``, read-only: the code the Messages reader runs, and Core when it has no reader.

Messages keeps its database at ``~/Library/Messages/chat.db``. It is open in another process
and in WAL mode, so it is opened read-only (``mode=ro``, ``query_only``); if that is refused
while Messages has it, the database is copied with its WAL files to a scratch folder and the
copy is read. Either way, nothing is written to the original. It does not need, and does not
depend on, a BlueBubbles server.

macOS keeps ``~/Library/Messages`` behind Full Disk Access. Without it, opening the file fails
with "Operation not permitted"; ``probe`` tells that apart from a Mac with no Messages data.

Message text is in ``text`` on older messages and only inside ``attributedBody`` (an archived
``NSAttributedString``) on newer ones; ``decode_body`` reads the string out of it.

Standard library only: with the zones on (``server/docs/zones.md``) this runs in the reader, the one
program with Full Disk Access, and ``june_server.inbox.chatdb`` asks it over a socket.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

APPLE_EPOCH = dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)
OBJECT_REPLACEMENT = "￼"  # where an attachment sits in the text
TAPBACKS = range(2000, 4000)  # "liked", "laughed at"... are messages too; they say nothing


class ChatDbError(Exception):
    """The database can't be read. ``kind`` is no_access, missing or broken."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def probe(path: Path) -> str:
    """ok, no_access (Full Disk Access is missing) or missing (no Messages data here)."""
    try:
        with open(path, "rb") as handle:
            handle.read(16)
        return "ok"
    except FileNotFoundError:
        return "missing"
    except PermissionError:
        return "no_access"
    except OSError:
        return "missing"


# --- which program needs Full Disk Access -----------------------------------------------------


def _process(pid: int) -> tuple[int, str] | None:
    """(parent pid, the program's path) for a process, or None."""
    try:
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    parts = out.strip().split(None, 1)
    if len(parts) != 2 or not parts[0].isdigit():
        return None
    return int(parts[0]), parts[1].strip()


def responsible_program(pid: int | None = None, lookup=_process) -> str:
    """The program macOS checks for Full Disk Access when June opens ``chat.db``.

    macOS gives a program's permissions to the first program above it that was started by the
    system (a Terminal, or a job launchd runs), not to what it spawns. So the answer is the top of
    the chain below launchd: ``uv`` when launchd runs ``uv run june-server``, or the Python
    interpreter itself when launchd runs ``june-server`` (a script, so the interpreter is what
    starts). From a Terminal, it is that Terminal app.
    """
    pid = os.getpid() if pid is None else pid
    chain: list[str] = []
    seen: set[int] = set()
    while pid > 1 and pid not in seen and len(chain) < 12:
        seen.add(pid)
        found = lookup(pid)
        if found is None:
            break
        parent, path = found
        chain.append(path)
        if ".app/Contents/MacOS/" in path:  # an app: it is the one that holds the permission
            return path.split(".app/Contents/MacOS/")[0] + ".app"
        pid = parent
    top = chain[-1] if chain else sys.executable
    return str(Path(top).resolve()) if os.path.isabs(top) else top


# --- text out of attributedBody ----------------------------------------------------------------


def decode_body(blob: bytes | None) -> str:
    """The message text inside an ``attributedBody`` blob, or an empty string."""
    if not blob:
        return ""
    start = blob.find(b"NSString")
    if start < 0:
        return ""
    start = blob.find(b"\x01\x2b", start)  # the string's type tag, "+"
    if start < 0:
        return ""
    at = start + 2
    if at >= len(blob):
        return ""
    size = blob[at]
    if size == 0x81:  # the length takes two more bytes
        size, at = int.from_bytes(blob[at + 1 : at + 3], "little"), at + 3
    elif size == 0x82:  # or four
        size, at = int.from_bytes(blob[at + 1 : at + 5], "little"), at + 5
    else:
        at += 1
    return blob[at : at + size].decode("utf-8", "replace")


# --- the messages ------------------------------------------------------------------------------


@dataclass
class Text:
    guid: str
    chat: str  # the chat's guid
    chat_name: str  # a group's name, if it has one
    group: bool
    handle: str  # who sent it; empty when you did
    me: bool
    at: dt.datetime
    text: str
    others: list[str] = field(default_factory=list)  # everyone else's handles in the chat


def apple_time(value: int | float) -> dt.datetime:
    # Nanoseconds since 2001 on a recent Mac, seconds on an old one.
    seconds = value / 1e9 if abs(value) > 1e11 else value
    return APPLE_EPOCH + dt.timedelta(seconds=seconds)


def apple_value(moment: dt.datetime, nanoseconds: bool) -> int:
    seconds = (moment - APPLE_EPOCH).total_seconds()
    return int(seconds * 1e9) if nanoseconds else int(seconds)


@contextmanager
def opened(path: Path) -> Iterator[sqlite3.Connection]:
    """The database, read-only. Raises ``ChatDbError``."""
    state = probe(path)
    if state == "no_access":
        raise ChatDbError("no_access", "Full Disk Access is missing")
    if state == "missing":
        raise ChatDbError("missing", "There is no Messages database here")
    scratch: Path | None = None
    db: sqlite3.Connection | None = None
    try:
        try:
            db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
            db.execute("PRAGMA query_only = ON")
            db.execute("SELECT 1 FROM message LIMIT 1").fetchall()  # fails now if the WAL can't be read
        except sqlite3.Error:
            if db is not None:  # the first try is closed before the second opens
                db.close()
                db = None
            # Messages has it open in a way a read-only open can't share: read a copy, WAL files too.
            scratch = Path(tempfile.mkdtemp(prefix="june-chat-"))
            for suffix in ("", "-wal", "-shm"):
                source = Path(str(path) + suffix)
                if source.exists():
                    shutil.copy2(source, scratch / ("chat.db" + suffix))
            db = sqlite3.connect(f"{(scratch / 'chat.db').as_uri()}?mode=ro", uri=True, timeout=10)
            db.execute("PRAGMA query_only = ON")
        yield db
    except PermissionError as problem:
        raise ChatDbError("no_access", "Full Disk Access is missing") from problem
    except sqlite3.Error as problem:
        text = str(problem).lower()
        kind = "no_access" if "not permitted" in text or "authorization" in text or "unable to open" in text else "broken"
        raise ChatDbError(kind, "The Messages database can't be read") from problem
    finally:
        if db is not None:
            db.close()
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


def _nanoseconds(db: sqlite3.Connection) -> bool:
    row = db.execute("SELECT MAX(date) FROM message").fetchone()
    return bool(row and row[0] and abs(row[0]) > 1e11)


def read(path: Path, since: dt.datetime, before: dt.datetime | None = None, chat: str | None = None) -> list[Text]:
    """Texts with a time from ``since`` up to ``before``, oldest first, from one chat (by its guid) if ``chat`` is given.
    Reactions, group events and empty rows are left out."""
    with opened(path) as db:
        ns = _nanoseconds(db)
        low = apple_value(since, ns)
        high = apple_value(before, ns) if before else 2**62
        rows = db.execute(
            """
            SELECT m.guid, m.text, m.attributedBody, m.date, m.is_from_me, m.associated_message_type, m.item_type,
                   h.id, c.guid, c.display_name, c.style, c.ROWID
            FROM message m
            JOIN chat_message_join j ON j.message_id = m.ROWID
            JOIN chat c ON c.ROWID = j.chat_id
            LEFT JOIN handle h ON h.ROWID = m.handle_id
            WHERE m.date >= ? AND m.date < ? AND (? IS NULL OR c.guid = ?)
            ORDER BY m.date, m.ROWID
            """,
            (low, high, chat, chat),
        ).fetchall()
        members: dict[int, list[str]] = {}
        for chat_id, handle in db.execute(
            "SELECT j.chat_id, h.id FROM chat_handle_join j JOIN handle h ON h.ROWID = j.handle_id"
        ):
            members.setdefault(chat_id, []).append(handle)
    found: list[Text] = []
    for guid, text, blob, date, mine, reaction, item, handle, chat, name, style, chat_id in rows:
        if (reaction or 0) in TAPBACKS or item:
            continue
        words = (text or decode_body(blob)).replace(OBJECT_REPLACEMENT, "").strip()
        if not words:
            continue
        found.append(
            Text(
                guid=guid,
                chat=chat,
                chat_name=(name or "").strip(),
                group=style == 43 or len(members.get(chat_id, [])) > 1,
                handle=(handle or "").strip(),
                me=bool(mine),
                at=apple_time(date),
                text=words,
                others=members.get(chat_id, []),
            )
        )
    return found


def ids_between(path: Path, since: dt.datetime, before: dt.datetime | None) -> set[str]:
    """The guids of the messages in a time window, to tell which ones were deleted."""
    with opened(path) as db:
        ns = _nanoseconds(db)
        rows = db.execute(
            "SELECT m.guid FROM message m JOIN chat_message_join j ON j.message_id = m.ROWID WHERE m.date >= ? AND m.date < ?",
            (apple_value(since, ns), apple_value(before, ns) if before else 2**62),
        ).fetchall()
    return {guid for (guid,) in rows}


def oldest(path: Path) -> dt.datetime | None:
    with opened(path) as db:
        row = db.execute("SELECT MIN(date) FROM message WHERE date > 0").fetchone()
    return apple_time(row[0]) if row and row[0] else None

"""What June has read of mail and Messages, in ``<data_dir>/inbox/inbox.sqlite``.

Two tables. ``messages`` holds one row per mail or text: who, when, and a short excerpt that is
kept only until June has read the thread, then emptied. ``threads`` holds one row per
conversation: its title, who is in it, who wrote last, and what the model made of it (what is
coming up, what was promised). No password is here. The facts June learned are not here either:
they are in the wiki, each with its source.

A thread is one of:

- ``person``: someone wrote to you, or you wrote to them. Can be waiting on your reply.
- ``auto``: a shop, a bank, a service. Read for orders, deliveries and bills; never waiting on a reply.
- ``group``: a group chat. Read; never waiting on a reply.
- ``bulk``: a newsletter or promotion you never wrote to. Not read.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .redact import redact

SCHEMA = "2"
EXCERPT = 1500  # characters kept of each message until its thread is read
MOST_TO_SCAN = 20_000  # characters of one message looked at for codes: the rest is not kept anyway

_TABLES = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE messages (
  id TEXT PRIMARY KEY, source TEXT NOT NULL, account TEXT NOT NULL, folder TEXT NOT NULL,
  thread TEXT NOT NULL, title TEXT NOT NULL, at TEXT NOT NULL, sender TEXT NOT NULL, addr TEXT NOT NULL,
  me INTEGER NOT NULL, flag TEXT NOT NULL, people TEXT NOT NULL, body TEXT NOT NULL, idate TEXT NOT NULL DEFAULT ''
);
CREATE INDEX messages_thread ON messages (thread, at);
CREATE INDEX messages_where ON messages (source, account, folder);
CREATE TABLE threads (
  key TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL, people TEXT NOT NULL,
  first_at TEXT NOT NULL, last_at TEXT NOT NULL, last_me INTEGER NOT NULL, last_sender TEXT NOT NULL,
  count INTEGER NOT NULL, version TEXT NOT NULL, learned TEXT NOT NULL DEFAULT '', verdict TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX threads_pending ON threads (source, last_at);
CREATE TABLE wrote_to (addr TEXT PRIMARY KEY);
CREATE TABLE cursors (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def stamp(moment: dt.datetime) -> str:
    """A time as kept here: UTC, so the text sorts the same as the time."""
    return moment.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def parse_stamp(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text)


def is_outlook(key: str) -> bool:
    """A thread of the work account (``con_outlook``), kept in a store of its own."""
    return key.startswith("mail:con_outlook:")


def short_id(key: str) -> str:
    """A short name for a thread, for a model to quote back (the thread's own key can be a long message id). The work
    account's threads start ``work_``, so a tool can tell them apart before it opens one."""
    head = "work_" if is_outlook(key) else "mail_" if key.startswith("mail:") else "chat_"
    return head + hashlib.sha256(key.encode()).hexdigest()[:10]


def _like(word: str) -> str:
    """``word`` as a LIKE pattern that matches it anywhere, with ``%`` and ``_`` taken literally (ESCAPE '\\')."""
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@dataclass
class Entry:
    """One mail or text, as the readers hand it over."""

    id: str
    source: str  # mail | messages
    account: str  # a mail account id, or "mac"
    folder: str
    thread: str
    title: str
    at: dt.datetime
    sender: str  # a name to show
    me: bool
    flag: str = "person"  # person | auto | bulk | group
    addr: str = ""  # the other side's address: who it came from, or (mail you wrote) who it went to
    idate: str = ""  # mail: the date part of the server's INTERNALDATE, the day its searches go by
    people: list[str] = field(default_factory=list)  # everyone else in it, by name
    body: str = ""


@dataclass
class Thread:
    key: str
    source: str
    title: str
    kind: str
    people: list[str]
    first_at: dt.datetime
    last_at: dt.datetime
    last_me: bool
    last_sender: str
    count: int
    version: str
    learned: str
    verdict: dict


class InboxStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        with self._lock, self._db:
            row = None
            try:
                row = self._db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
            except sqlite3.OperationalError:
                pass
            if row is None or row[0] != SCHEMA:
                for (name,) in self._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                    self._db.execute(f"DROP TABLE IF EXISTS {name}")
                self._db.executescript(_TABLES)
                self._db.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA,))

    def close(self) -> None:
        """Let go of the file. The store can't be used after this."""
        with self._lock:
            self._db.close()

    # --- cursors ---

    def cursor(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM cursors WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_cursor(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO cursors VALUES (?, ?)", (key, value))

    def sender_counts(self, source: str, since: dt.datetime) -> list[tuple[str, int]]:
        """Who wrote to you since then, as (address, how many messages): mail that isn't yours."""
        with self._lock:
            rows = self._db.execute(
                "SELECT addr, COUNT(*) FROM messages WHERE source = ? AND me = 0 AND addr != '' AND at >= ? GROUP BY addr",
                (source, stamp(since)),
            ).fetchall()
        return [(addr, count) for addr, count in rows]

    def last_senders(self, keys: list[str]) -> dict[str, str]:
        """For each of these threads, the address the newest message that is not yours came from: one question for many
        threads, since Today asks it for every thread that waits on a reply. A thread with no such address is left out."""
        found: dict[str, str] = {}
        for start in range(0, len(keys), 400):
            chunk = keys[start : start + 400]
            with self._lock:
                rows = self._db.execute(
                    f"SELECT thread, addr FROM messages WHERE thread IN ({','.join('?' * len(chunk))}) AND me = 0 AND addr != '' ORDER BY at, id",
                    chunk,
                ).fetchall()
            for key, addr in rows:  # oldest first, so the newest is the one that stays
                found[key] = addr
        return found

    # --- who you have written to ---

    def note_wrote_to(self, addresses: list[str]) -> None:
        with self._lock, self._db:
            self._db.executemany("INSERT OR IGNORE INTO wrote_to VALUES (?)", [(a.lower(),) for a in addresses if a])

    def first_time(self, key: str) -> bool:
        """Whether a mail thread is from someone you have never written to: none of its senders, and none of the
        people you wrote to in it, is in the list of people you have written to."""
        with self._lock:
            rows = self._db.execute("SELECT me, addr FROM messages WHERE thread = ?", (key,)).fetchall()
            wrote = {a for (a,) in self._db.execute("SELECT addr FROM wrote_to")}
        if not rows:
            return False
        # A sender's address is taken whole (a quoted address can hold a comma); only the ones you wrote to are a list.
        names = [a.strip() for me, addr in rows for a in (addr.split(",") if me else [addr])]
        return not any(a.lower() in wrote for a in names)

    def senders(self, key: str) -> list[tuple[str, str]]:
        """Who wrote the messages of a thread that are not yours, as (name as sent, address), each address once, the newest
        first. Only mail has addresses: a thread with none comes back empty."""
        with self._lock:
            rows = self._db.execute(
                "SELECT sender, addr FROM messages WHERE thread = ? AND me = 0 AND addr != '' ORDER BY at DESC, id DESC", (key,)
            ).fetchall()
        found: dict[str, tuple[str, str]] = {}
        for name, addr in rows:
            found.setdefault(addr.casefold(), (name, addr))
        return list(found.values())

    # --- taking in and dropping ---

    def known_ids(self, source: str, account: str, folder: str) -> dict[str, tuple[str, str]]:
        """id -> (time, the server's date for it), of everything kept from one folder."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, at, idate FROM messages WHERE source = ? AND account = ? AND folder = ?", (source, account, folder)
            ).fetchall()
        return {i: (at, idate) for i, at, idate in rows}

    # Mail that could not be read (no one sender in its From header): the id of each, with its day, kept in the cursors table
    # under ``mail:unread:<id>`` (so forgetting the mail forgets these too). They are not fetched again, and they are counted.

    def note_unreadable(self, days: dict[str, str]) -> None:
        with self._lock, self._db:
            self._db.executemany("INSERT OR REPLACE INTO cursors VALUES (?, ?)", [(f"mail:unread:{i}", day) for i, day in days.items()])

    def unreadable(self, account: str, folder: str) -> dict[str, str]:
        """id -> day of the mail of one folder that could not be read."""
        with self._lock:
            rows = self._db.execute("SELECT key, value FROM cursors WHERE key LIKE ?", (f"mail:unread:mail:{account}:{folder}:%",)).fetchall()
        return {key.removeprefix("mail:unread:"): day for key, day in rows}

    def drop_unreadable(self, ids: list[str]) -> None:
        with self._lock, self._db:
            self._db.executemany("DELETE FROM cursors WHERE key = ?", [(f"mail:unread:{i}",) for i in ids])

    def unreadable_count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM cursors WHERE key LIKE 'mail:unread:%'").fetchone()[0]

    def add(self, entries: list[Entry]) -> set[str]:
        """Keep messages (ones already kept are left alone). Returns the threads that changed."""
        touched: set[str] = set()
        # Codes and sign-in links never get past here: not kept, so never read, filed or shown. Done before the
        # lock is taken, so a long text can't hold up the other readers and writers.
        rows = [
            (
                e.id, e.source, e.account, e.folder, e.thread, redact(e.title[:500]), stamp(e.at), e.sender, e.addr,
                int(e.me), e.flag, json.dumps(e.people), redact(e.body[:MOST_TO_SCAN])[:EXCERPT], e.idate,
            )
            for e in entries
        ]  # fmt: skip
        with self._lock, self._db:
            for e, row in zip(entries, rows):
                added = self._db.execute("INSERT OR IGNORE INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
                if added.rowcount:
                    touched.add(e.thread)
        return self.refresh(touched)

    def drop(self, ids: list[str]) -> tuple[set[str], set[str]]:
        """Forget messages that are gone from their source. Returns (threads that changed, threads now empty)."""
        touched: set[str] = set()
        with self._lock, self._db:
            for chunk in range(0, len(ids), 500):
                part = ids[chunk : chunk + 500]
                marks = ",".join("?" * len(part))
                touched |= {t for (t,) in self._db.execute(f"SELECT DISTINCT thread FROM messages WHERE id IN ({marks})", part)}
                self._db.execute(f"DELETE FROM messages WHERE id IN ({marks})", part)
        before = {key for (key,) in self._db.execute("SELECT key FROM threads")}
        self.refresh(touched)
        after = {key for (key,) in self._db.execute("SELECT key FROM threads")}
        return touched, before - after

    def refresh(self, keys: set[str]) -> set[str]:
        """Work out each thread's row again from its messages. Returns the keys that changed."""
        changed: set[str] = set()
        with self._lock, self._db:
            for key in keys:
                rows = self._db.execute(
                    "SELECT id, source, title, at, sender, addr, me, flag, people FROM messages WHERE thread = ? ORDER BY at, id",
                    (key,),
                ).fetchall()
                if not rows:
                    self._db.execute("DELETE FROM threads WHERE key = ?", (key,))
                    continue
                kind = self._kind(rows)
                if kind == "bulk":  # never read, so nothing to keep of it
                    self._db.execute("UPDATE messages SET body = '' WHERE thread = ?", (key,))
                people: list[str] = []
                for row in rows:
                    for name in [*json.loads(row[8]), *([] if row[6] else [row[4]])]:
                        if name and name not in people:
                            people.append(name)
                last = rows[-1]
                title = next((r[2] for r in reversed(rows) if r[2]), "")
                version = hashlib.sha256("|".join(r[0] for r in rows).encode()).hexdigest()[:16]
                old = self._db.execute("SELECT version, learned, verdict FROM threads WHERE key = ?", (key,)).fetchone()
                self._db.execute(
                    "INSERT OR REPLACE INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        key, rows[0][1], title, kind, json.dumps(people[:12]), rows[0][3], last[3], int(last[6]), last[4],
                        len(rows), version, old[1] if old else "", old[2] if old else "{}",
                    ),
                )  # fmt: skip
                if old is None or old[0] != version:
                    changed.add(key)
        return changed

    def _kind(self, rows) -> str:
        """The thread's kind from its messages (see the module's notes)."""
        flags = {r[7] for r in rows}
        if flags == {"skip"}:
            return "bulk"  # a chat with a number June can't name
        if any(r[6] for r in rows) and "group" not in flags:
            return "person"  # you wrote in it
        if "group" in flags:
            return "group"
        if "person" in flags:
            return "person"
        addresses = {r[5] for r in rows if r[5]}
        with self._lock:
            wrote = {a for (a,) in self._db.execute("SELECT addr FROM wrote_to")} if addresses else set()
        if "bulk" in flags and not (addresses & wrote):
            return "bulk"
        return "auto"

    def rekind(self) -> set[str]:
        """After more was learned about who you have written to, a bulk thread may stop being bulk.

        Its text was never kept, so those threads are dropped here, and the readers fetch them again
        (see ``Inbox``). Returns their keys."""
        with self._lock:
            bulk = [k for (k,) in self._db.execute("SELECT key FROM threads WHERE kind = 'bulk'")]
            promoted = set()
            for key in bulk:
                self.refresh({key})
                row = self._db.execute("SELECT kind FROM threads WHERE key = ?", (key,)).fetchone()
                if row and row[0] != "bulk":
                    promoted.add(key)
            for key in promoted:
                with self._db:
                    self._db.execute("DELETE FROM messages WHERE thread = ?", (key,))
                    self._db.execute("DELETE FROM threads WHERE key = ?", (key,))
        return promoted

    # --- reading ---

    def _thread(self, row) -> Thread:
        return Thread(
            key=row[0], source=row[1], title=row[2], kind=row[3], people=json.loads(row[4]),
            first_at=parse_stamp(row[5]), last_at=parse_stamp(row[6]), last_me=bool(row[7]), last_sender=row[8],
            count=row[9], version=row[10], learned=row[11], verdict=json.loads(row[12] or "{}"),
        )  # fmt: skip

    def threads(self, source: str | None = None, kinds: tuple[str, ...] | None = None) -> list[Thread]:
        sql, args = "SELECT * FROM threads WHERE 1 = 1", []
        if source:
            sql += " AND source = ?"
            args.append(source)
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += kinds
        with self._lock:
            return [self._thread(row) for row in self._db.execute(sql + " ORDER BY last_at DESC", args)]

    def find(
        self,
        words: list[str],
        person: str = "",
        sources: set[str] | None = None,
        since: dt.datetime | None = None,
        before: dt.datetime | None = None,
        limit: int = 8,
    ) -> list[Thread]:
        """Threads that hold every word (in the title, the people, a message still kept, or what June noted of it),
        written by or with ``person``, with a message between ``since`` and ``before``. Newest first."""
        sql, args = "SELECT t.* FROM threads t WHERE 1 = 1", []
        if sources is not None:
            if not sources:
                return []
            sql += f" AND t.source IN ({','.join('?' * len(sources))})"
            args += sorted(sources)
        for word in words:
            pattern = _like(word)
            sql += (
                " AND (t.title LIKE ? ESCAPE '\\' OR t.people LIKE ? ESCAPE '\\' OR EXISTS"
                " (SELECT 1 FROM messages m WHERE m.thread = t.key AND (m.body LIKE ? ESCAPE '\\' OR m.title LIKE ? ESCAPE '\\'))"
                " OR EXISTS (SELECT 1 FROM json_tree(t.verdict) j WHERE j.key IN ('fact', 'about', 'what', 'to') AND j.atom LIKE ? ESCAPE '\\'))"
            )
            args += [pattern] * 5
        if person:
            pattern = _like(person)
            sql += (
                " AND (t.title LIKE ? ESCAPE '\\' OR t.people LIKE ? ESCAPE '\\' OR t.last_sender LIKE ? ESCAPE '\\' OR EXISTS"
                " (SELECT 1 FROM messages m WHERE m.thread = t.key AND (m.sender LIKE ? ESCAPE '\\' OR m.addr LIKE ? ESCAPE '\\')))"
            )
            args += [pattern] * 5
        if since is not None or before is not None:
            sql += " AND EXISTS (SELECT 1 FROM messages m WHERE m.thread = t.key"
            if since is not None:
                sql += " AND m.at >= ?"
                args.append(stamp(since))
            if before is not None:
                sql += " AND m.at < ?"
                args.append(stamp(before))
            sql += ")"
        with self._lock:
            return [self._thread(row) for row in self._db.execute(sql + " ORDER BY t.last_at DESC LIMIT ?", [*args, limit])]

    def thread_for(self, name: str) -> Thread | None:
        """The thread a ``short_id`` names."""
        with self._lock:
            keys = [k for (k,) in self._db.execute("SELECT key FROM threads")]
        key = next((k for k in keys if short_id(k) == name), None)
        return self.thread(key) if key else None

    def correspondents(self, key: str) -> list[tuple[str, str]]:
        """The people on the other side of a thread, as (name, address), each once, the newest first: the senders of the
        messages in it that are not yours. A name with no address (a sender whose address was not kept) is left out."""
        with self._lock:
            rows = self._db.execute(
                "SELECT sender, addr FROM messages WHERE thread = ? AND me = 0 AND addr != '' ORDER BY at DESC, id DESC", (key,)
            ).fetchall()
        found: dict[tuple[str, str], None] = {}
        for name, addr in rows:
            found.setdefault((name, addr.casefold()), None)
        return [(name, addr) for name, addr in found]

    def messages_of(self, key: str) -> list[dict]:
        """Every message of a thread that is still kept, oldest first, with where it came from (for reading it again)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, account, folder, at, sender, me, body FROM messages WHERE thread = ? ORDER BY at, id", (key,)
            ).fetchall()
        return [
            {"id": i, "account": a, "folder": f, "at": parse_stamp(at), "sender": s, "me": bool(m), "body": b}
            for i, a, f, at, s, m, b in rows
        ]

    def threads_for_cards(self, since: dt.datetime) -> list[Thread]:
        """Threads that can matter to Today: recent ones, and any that has something coming up or promised."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM threads WHERE kind != 'bulk' AND (last_at >= ? OR verdict LIKE '%\"what\"%') ORDER BY last_at DESC",
                (stamp(since),),
            ).fetchall()
        return [self._thread(row) for row in rows]

    def thread(self, key: str) -> Thread | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM threads WHERE key = ?", (key,)).fetchone()
        return self._thread(row) if row else None

    def pending(self, limit: int, sources: set[str] | None = None) -> list[Thread]:
        """Threads of these sources with something new since they were last read, newest first."""
        marks = ",".join("?" * len(sources)) if sources is not None else ""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM threads WHERE version != learned AND kind != 'bulk'"
                + (f" AND source IN ({marks})" if sources is not None else "")
                + " ORDER BY last_at DESC LIMIT ?",
                [*(sorted(sources) if sources is not None else []), limit],
            ).fetchall()
        return [self._thread(row) for row in rows]

    def has_pending(self, sources: set[str] | None = None) -> bool:
        return bool(self.pending(1, sources))

    def lines(self, key: str, limit: int) -> list[dict]:
        """The latest messages of a thread, oldest first, for the model to read."""
        with self._lock:
            rows = self._db.execute(
                "SELECT at, sender, me, body FROM messages WHERE thread = ? ORDER BY at DESC, id DESC LIMIT ?", (key, limit)
            ).fetchall()
        return [{"at": parse_stamp(a), "sender": s, "me": bool(m), "body": b} for a, s, m, b in reversed(rows)]

    def last_body(self, key: str) -> str:
        with self._lock:
            row = self._db.execute("SELECT body FROM messages WHERE thread = ? ORDER BY at DESC, id DESC LIMIT 1", (key,)).fetchone()
        return row[0] if row else ""

    def last_sender_address(self, key: str) -> str:
        """The address the newest message of a thread that is not yours came from, or "" when there is none."""
        with self._lock:
            row = self._db.execute(
                "SELECT addr FROM messages WHERE thread = ? AND me = 0 AND addr != '' ORDER BY at DESC, id DESC LIMIT 1", (key,)
            ).fetchone()
        return row[0] if row else ""

    def mark_learned(self, key: str, version: str, verdict: dict) -> None:
        """The model has read the thread as it was at ``version``. The excerpts are emptied: only the verdict stays."""
        with self._lock, self._db:
            self._db.execute("UPDATE threads SET learned = ?, verdict = ? WHERE key = ?", (version, json.dumps(verdict), key))
            self._db.execute("UPDATE messages SET body = '' WHERE thread = ?", (key,))

    def mark_unread(self, key: str, version: str) -> None:
        """The model could not make sense of the thread at ``version``. It is not asked again until the thread
        changes, and what was learned before stays."""
        with self._lock, self._db:
            self._db.execute("UPDATE threads SET learned = ? WHERE key = ?", (version, key))
            self._db.execute("UPDATE messages SET body = '' WHERE thread = ?", (key,))

    def count(self, source: str) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM threads WHERE source = ? AND kind != 'bulk'", (source,)).fetchone()[0]

    def forget(self, source: str) -> list[str]:
        """Everything kept from one source. Returns the thread keys that were there."""
        with self._lock, self._db:
            keys = [k for (k,) in self._db.execute("SELECT key FROM threads WHERE source = ?", (source,))]
            self._db.execute("DELETE FROM messages WHERE source = ?", (source,))
            self._db.execute("DELETE FROM threads WHERE source = ?", (source,))
            self._db.execute("DELETE FROM cursors WHERE key LIKE ?", (f"{source}:%",))
            if source == "mail":
                self._db.execute("DELETE FROM wrote_to")
        return keys

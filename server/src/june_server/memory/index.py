"""The search index: one SQLite file built from the pages.

It holds nothing the pages do not. Delete it and it is rebuilt from the wiki,
which is why a damaged or outdated index is never a problem.

So far it does full-text search (SQLite's FTS5, ranked with BM25, ignoring
case and accents) and remembers when each source was written. Vectors come
later; see server/docs/memory.md.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from pathlib import Path

from .pagefile import Page, source_title

SCHEMA = "1"
MOST_HITS = 2000  # chunks looked at for one query

_TABLES = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE chunks (id INTEGER PRIMARY KEY, page_id TEXT NOT NULL, fact_id TEXT);
CREATE INDEX chunks_page ON chunks (page_id);
CREATE VIRTUAL TABLE chunks_fts USING fts5(title, text, tokenize = 'unicode61 remove_diacritics 2');
CREATE TABLE sources (id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, at TEXT NOT NULL);
"""

_WORD = re.compile(r"\w+")


def fts_query(query: str) -> str | None:
    """The full-text query for words typed by a person: every word, quoted, joined with AND, and the last one
    may be unfinished (a prefix). None if there are no words. One place, so a check made on other text (see
    ``inbox/hidden.py``) can use the very same rules."""
    words = _WORD.findall(query)
    if not words:
        return None
    # Each word quoted, so nothing typed can be read as a search operator.
    return " AND ".join([*(f'"{word}"' for word in words[:-1]), f'"{words[-1]}"*'])


class WikiIndex:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            if self._meta("schema") != SCHEMA:
                self._start_over()

    def close(self) -> None:
        """Let go of the file. The index can't be used after this."""
        with self._lock:
            self._db.close()

    def _meta(self, key: str) -> str | None:
        try:
            row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        except sqlite3.OperationalError:  # no tables yet
            return None
        return row[0] if row else None

    def _start_over(self) -> None:
        # Sources are kept if they can be: they come from the archive, not the pages.
        try:
            sources = self._db.execute("SELECT id, kind, title, at FROM sources").fetchall()
        except sqlite3.OperationalError:
            sources = []
        for (name,) in self._db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'chunks_fts_%'").fetchall():
            self._db.execute(f"DROP TABLE IF EXISTS {name}")
        self._db.executescript(_TABLES)
        self._db.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA,))
        self._db.executemany("INSERT INTO sources VALUES (?, ?, ?, ?)", sources)

    # --- which commit of the wiki this index reflects ---

    def commit(self) -> str | None:
        with self._lock:
            return self._meta("commit")

    def _set_commit(self, commit: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO meta VALUES ('commit', ?)", (commit,))

    # --- filling ---

    def _add(self, page: Page) -> None:
        def chunk(text: str, fact_id: str | None = None) -> None:
            row = self._db.execute("INSERT INTO chunks (page_id, fact_id) VALUES (?, ?)", (page.id, fact_id))
            self._db.execute("INSERT INTO chunks_fts (rowid, title, text) VALUES (?, ?, ?)", (row.lastrowid, page.title, text))

        names = " ".join([page.title, *page.aliases])
        # The whole page as one chunk, so words from different facts still find it...
        chunk(" ".join([names, page.summary, *(fact.text for fact in page.facts)]))
        # ...and each part on its own, so a hit in one fact ranks above a page that merely mentions the words.
        if page.summary:
            chunk(page.summary)
        for fact in page.facts:
            chunk(fact.text, fact.id)

    def _drop(self, page_id: str) -> None:
        rows = [row[0] for row in self._db.execute("SELECT id FROM chunks WHERE page_id = ?", (page_id,))]
        self._db.executemany("DELETE FROM chunks_fts WHERE rowid = ?", [(row,) for row in rows])
        self._db.execute("DELETE FROM chunks WHERE page_id = ?", (page_id,))

    def rebuild(self, pages: list[Page], commit: str) -> None:
        """Throw the index away and build it again from these pages."""
        with self._lock, self._db:
            self._start_over()
            for page in pages:
                self._add(page)
            self._set_commit(commit)

    def update(self, page: Page, commit: str) -> None:
        """One page changed."""
        with self._lock, self._db:
            self._drop(page.id)
            self._add(page)
            self._set_commit(commit)

    # --- searching ---

    def search(self, query: str, limit: int) -> list[str] | None:
        """Ids of the pages that hold every word of the query, best first.

        The last word may be unfinished ("ether" finds Ethernet), for search as
        you type. None means the query had no words in it.
        """
        wanted = fts_query(query)
        if wanted is None:
            return None
        with self._lock:
            rows = self._db.execute(
                """
                SELECT chunks.page_id
                FROM chunks_fts JOIN chunks ON chunks.id = chunks_fts.rowid
                WHERE chunks_fts MATCH ?
                ORDER BY bm25(chunks_fts, 4.0, 1.0) LIMIT ?
                """,
                (wanted, MOST_HITS),
            ).fetchall()
        # Best chunk first; a page is as good as its best chunk.
        return list(dict.fromkeys(page_id for (page_id,) in rows))[:limit]

    # --- sources ---

    def remember_source(self, source_id: str, kind: str, title: str, at: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?)", (source_id, kind, source_title(title, kind), at))

    def remember_sources(self, rows: list[tuple[str, str, str, str]]) -> None:
        """``remember_source`` for many, as one transaction (one commit, not one for each)."""
        if rows:
            with self._lock, self._db:
                self._db.executemany(
                    "INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?)", [(i, kind, source_title(title, kind), at) for i, kind, title, at in rows]
                )

    def clean_source_titles(self) -> int:
        """Rewrite the titles kept here that ``source_title`` changes. Returns how many."""
        with self._lock, self._db:
            changed = [(source_title(title, kind), i) for i, kind, title in self._db.execute("SELECT id, kind, title FROM sources").fetchall() if source_title(title, kind) != title]
            self._db.executemany("UPDATE sources SET title = ? WHERE id = ?", changed)
        return len(changed)

    def source_time(self, source_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT at FROM sources WHERE id = ?", (source_id,)).fetchone()
        return row[0] if row else None

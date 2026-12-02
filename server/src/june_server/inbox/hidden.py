"""Which facts must not leave home, by where they came from.

``never_send`` (see the contract's Privacy section) names sources. Facts carry their source's
kind, so a path that talks to a cloud model can drop the facts whose kind is in the list.
Messages are in ``never_send`` by default, and so are health, money and location. Mail is the
same if the owner adds it.

The local model sees everything. This is for what a cloud model, or Claude through MCP, may read.
"""

from __future__ import annotations

import copy
import sqlite3
from collections import Counter

from ..brain import RECALL_PAGES, meaningful_words, recall
from ..memory.index import fts_query

# A source id in never_send -> the kind its facts carry (the contract's SourceRef kinds).
KINDS = {
    "mail": "mail",
    "messages": "message",
    "notes": "note",
    "photos": "photo",
    "calendar": "calendar",
    "reminders": "task",
}


def hidden_kinds(never_send: list[str]) -> set[str]:
    return {KINDS[source] for source in never_send if source in KINDS}


def shown(page, hidden: set[str]):
    """The page as a cloud model may see it: without the facts that came from a source kept at home.

    The page's history goes too while anything is hidden: a fact that was taken off a page leaves its
    words there as "no longer true", and those lines don't say where the fact came from."""
    if not hidden:
        return page
    visible = copy.copy(page)
    visible.facts = [fact for fact in page.facts if fact.source is None or fact.source.kind not in hidden]
    visible.history = []
    return visible


MANY = 100  # pages looked at per word: the index's own top pages, before a page is judged by what is visible


def _text_of(page) -> str:
    return " ".join([page.title, *page.aliases, page.summary, *(fact.text for fact in page.facts)])


def _holding(pages: dict, words: list[str]) -> dict[str, set[str]]:
    """For each word, the pages that, as shown, hold it. Judged by SQLite's own full-text tokenizer with the index's
    settings and the index's query form, so a page counts exactly when the index would have matched its visible text
    (Python and SQLite do not agree on every character, so a Python re-implementation would let a page through that
    only a hidden fact matched)."""
    ids = list(pages)
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE VIRTUAL TABLE t USING fts5(text, tokenize = 'unicode61 remove_diacritics 2')")
        db.executemany("INSERT INTO t (rowid, text) VALUES (?, ?)", [(n, _text_of(pages[i])) for n, i in enumerate(ids)])
        held: dict[str, set[str]] = {}
        for word in words:
            try:
                rows = db.execute("SELECT rowid FROM t WHERE t MATCH ?", (fts_query(word),)).fetchall()
            except sqlite3.Error:
                rows = []
            held[word] = {ids[n] for (n,) in rows}
        return held
    finally:
        db.close()


def recalled(wiki, text: str, hidden: set[str], limit: int = RECALL_PAGES) -> list:
    """The pages a question is about, for a cloud caller: ``recall`` but scored on what is visible.

    ``recall`` takes the best few pages by the index, which counts hidden facts, and a page that only a hidden
    fact matched would take a slot from one that matches in the open, and its coming back would say the fact is
    there. Here each word's candidate pages are judged by the page as shown, then the best are taken."""
    if not hidden:
        return recall(wiki, text, limit)
    words = list(dict.fromkeys(meaningful_words(text)))
    candidates = {word: wiki.index.search(word, MANY) or [] for word in words}
    pages: dict[str, object] = {}
    for page_ids in candidates.values():
        for page_id in page_ids:
            if page_id not in pages:
                try:
                    pages[page_id] = shown(wiki.store.get(page_id), hidden)
                except Exception:  # a page removed since the index saw it
                    continue
    held = _holding(pages, words)
    score: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    for word in words:
        for page_id in candidates[word]:
            if page_id in held[word]:
                score[page_id] += 1
                first_seen.setdefault(page_id, len(first_seen))
    best = sorted(score, key=lambda page_id: (-score[page_id], first_seen[page_id]))[:limit]
    return [pages[page_id] for page_id in best]

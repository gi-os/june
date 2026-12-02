"""Which facts must not leave home, by where they came from.

``never_send`` (see the contract's Privacy section) names sources. Facts carry their source's
kind, so a path that talks to a cloud model can drop the facts whose kind is in the list.
Messages are in ``never_send`` by default, and so are health, money and location. Mail is the
same if the owner adds it.

The local model sees everything. This is for what a cloud model, or Claude through MCP, may read.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from collections import Counter

from ..brain import RECALL_PAGES, meaningful_words, recall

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


_WORD = re.compile(r"[^\W_]+")  # letters and digits: the index splits at an underscore too
MANY = 100  # pages looked at per word: the index's own top pages, before a page is judged by what is visible


def _tokens(text: str) -> list[str]:
    """Words the way the search index reads them: lower case, accents taken off, split at anything that is not a
    letter or a digit. (Accents only: the index doesn't fold ligatures or full-width letters, so neither does this.)"""
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return _WORD.findall(plain.lower())


def holds(page, word: str) -> bool:
    """Does the page, as shown, have a word that starts with this one? (The index matches the start of a word.)"""
    start = _tokens(word)
    if not start:
        return False
    wanted = start[0]
    text = " ".join([page.title, *page.aliases, page.summary, *(fact.text for fact in page.facts)])
    return any(token.startswith(wanted) for token in _tokens(text))


def recalled(wiki, text: str, hidden: set[str], limit: int = RECALL_PAGES) -> list:
    """The pages a question is about, for a cloud caller: ``recall`` but scored on what is visible.

    ``recall`` takes the best few pages by the index, which counts hidden facts, and a page that only a hidden
    fact matched would take a slot from one that matches in the open, and its coming back would say the fact is
    there. Here each word's candidate pages are judged by the page as shown, then the best are taken."""
    if not hidden:
        return recall(wiki, text, limit)
    score: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    seen: dict[str, object] = {}
    for word in dict.fromkeys(meaningful_words(text)):
        for page_id in wiki.index.search(word, MANY) or []:
            if page_id not in seen:
                try:
                    seen[page_id] = shown(wiki.store.get(page_id), hidden)
                except Exception:  # a page removed since the index saw it
                    seen[page_id] = None
            page = seen[page_id]
            if page is not None and holds(page, word):
                score[page_id] += 1
                first_seen.setdefault(page_id, len(first_seen))
    best = sorted(score, key=lambda page_id: (-score[page_id], first_seen[page_id]))[:limit]
    return [seen[page_id] for page_id in best]

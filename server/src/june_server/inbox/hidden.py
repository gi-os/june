"""Which facts must not leave home, by where they came from.

``never_send`` (see the contract's Privacy section) names sources. Facts carry their source's
kind, so a path that talks to a cloud model can drop the facts whose kind is in the list.
Messages are in ``never_send`` by default, and so are health, money and location. Mail is the
same if the owner adds it.

The local model sees everything. This is for what a cloud model, or Claude through MCP, may read.
"""

from __future__ import annotations

import copy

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


def matches(page, words: list[str]) -> bool:
    """Does the page, as shown, still hold any of the words asked for? A search that found a page only through
    a fact that is hidden must not hand the page back: that would say the fact is there."""
    if not words:
        return True
    text = " ".join([page.title, *page.aliases, page.summary, *(fact.text for fact in page.facts)]).lower()
    return any(word in text for word in words)

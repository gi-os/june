"""Today cards from mail and Messages.

At most four, in the words of the other cards in ``life.py``:

- "Reply": real people waiting on you, after about a day. One card for mail, one for Messages.
- up to two more, nearest first: something you promised, a delivery on its way, an event coming up.

They are worked out from what June has read (``store.py``), so forgetting a source or deleting a
message takes its cards away.
"""

from __future__ import annotations

import datetime as dt
import hashlib

from .. import clock
from ..models import Card, SourceRef
from .redact import redact
from .settings import InboxSettings
from .store import InboxStore, Thread

SOURCE_KIND = {"mail": "mail", "messages": "message"}
LONGEST_WAIT = dt.timedelta(days=30)  # after this a reply is not worth a card
SOON = dt.timedelta(days=3)
MOST_AHEAD = 2


def _id(*parts: str) -> str:
    return "card_" + hashlib.sha256(":".join(parts).encode()).hexdigest()[:12]


def _source(thread: Thread) -> SourceRef:
    digest = hashlib.sha256(f"{thread.source}:{thread.key}".encode()).hexdigest()[:16]
    return SourceRef(kind=SOURCE_KIND[thread.source], id=f"src_{digest}", title=(thread.title or "Conversation")[:80], at=thread.last_at)


def ago(then: dt.datetime, now: dt.datetime) -> str:
    days = (now.date() - then.astimezone(now.tzinfo).date()).days
    if days <= 0:
        return "today"
    return "yesterday" if days == 1 else f"{days} days ago"


def when_phrase(day: dt.date, today: dt.date) -> str:
    gap = (day - today).days
    if gap == 0:
        return "today"
    if gap == 1:
        return "tomorrow"
    if 1 < gap < 7:
        return f"on {clock.weekday(day)}"
    return f"on {day:%B} {day.day}"


def _moment(text: str, tz) -> tuple[dt.date, dt.time | None]:
    """A date, and a time when the text has one, from what the model wrote."""
    if len(text) == 10:
        return dt.date.fromisoformat(text), None
    moment = dt.datetime.fromisoformat(text)
    if moment.tzinfo is not None:
        moment = moment.astimezone(tz)
    return moment.date(), moment.time().replace(second=0, microsecond=0)


def _waiting(thread: Thread, store: InboxStore, now: dt.datetime, wait: dt.timedelta) -> bool:
    if thread.kind != "person" or thread.last_me:
        return False
    age = now - thread.last_at
    if not wait <= age <= LONGEST_WAIT:
        return False
    waiting = thread.verdict.get("waiting")
    if waiting is None:  # the model has not read it yet: a question in the last message will do
        return "?" in store.last_body(thread.key)
    return bool(waiting)


def _reply_card(source: str, threads: list[Thread], now: dt.datetime) -> Card | None:
    if not threads:
        return None
    threads = sorted(threads, key=lambda t: t.last_at)  # the one waiting longest first
    names = [(t.last_sender or "Someone").strip() for t in threads]
    if len(threads) == 1:
        title = f"{names[0]} is waiting on a reply"
        body = f"{threads[0].title}, {ago(threads[0].last_at, now)}" if source == "mail" and threads[0].title else f"By {'email' if source == 'mail' else 'text'}, {ago(threads[0].last_at, now)}"
    else:
        title = f"{names[0]} and {names[1]} are waiting on a reply" if len(threads) == 2 else f"{len(threads)} people are waiting on a reply"
        body = "\n".join(f"{name}, {ago(t.last_at, now)}" for name, t in list(zip(names, threads))[:3])
    key = f"reply:{source}:" + ",".join(t.key for t in threads)
    return Card(
        id=_id(key, str(now.date())),
        kind="people",
        tag="Reply",
        pebble="ochre",
        title=title,
        body=body,
        actions=[],
        sources=[_source(t) for t in threads[:3]],
        created_at=clock.now(),
    )


def _ahead(threads: list[Thread], now: dt.datetime) -> list[tuple[int, dt.datetime, Card]]:
    """Promises, deliveries and events worth a card now, as (rank, when, card)."""
    today, tz = now.date(), now.tzinfo
    found: list[tuple[int, dt.datetime, Card]] = []
    promises: list[tuple[dt.date, dict, Thread]] = []
    for thread in threads:
        if thread.kind == "bulk":
            continue
        for item in thread.verdict.get("promises", []):
            by = item.get("by")
            if by:
                day = _moment(by, tz)[0]
                if today - dt.timedelta(days=7) <= day <= today + SOON:
                    promises.append((day, item, thread))
            elif now - thread.last_at <= SOON:
                promises.append((today, item, thread))
        for item in thread.verdict.get("deliveries", []):
            day = _moment(item["when"], tz)[0]
            if today - dt.timedelta(days=1) <= day <= today + SOON:
                found.append(
                    (
                        1,
                        dt.datetime.combine(day, dt.time(), tzinfo=tz),
                        Card(
                            id=_id("delivery", thread.key, item["what"], str(day)),
                            kind="other",
                            tag="Delivery",
                            pebble="sage",
                            title=f"{item['what']} {'was due' if day < today else 'arrives'} {when_phrase(day, today)}".replace("was due today", "arrives today"),
                            body=thread.title or None,
                            actions=[],
                            sources=[_source(thread)],
                            created_at=clock.now(),
                        ),
                    )
                )
        for item in thread.verdict.get("events", []):
            day, time = _moment(item["when"], tz)
            start = dt.datetime.combine(day, time or dt.time(23, 59), tzinfo=tz)
            if now - dt.timedelta(hours=1) <= start <= now + SOON + dt.timedelta(days=0):
                at = f" at {time.hour:02d}:{time.minute:02d}" if time else ""
                found.append(
                    (
                        2,
                        start,
                        Card(
                            id=_id("event", thread.key, item["what"], item["when"]),
                            kind="other",
                            tag="Coming up",
                            pebble="ochre",
                            title=f"{item['what']} {when_phrase(day, today)}{at}",
                            body=thread.title or None,
                            actions=[],
                            sources=[_source(thread)],
                            created_at=clock.now(),
                        ),
                    )
                )
    if promises:
        promises.sort(key=lambda p: p[0])
        first = promises[0]
        if len(promises) == 1:
            title = f"You said you'd {first[1]['what']}"
            late = (today - first[0]).days
            body = (None if not first[1].get("by") else "Due today" if late == 0 else f"Due {when_phrase(first[0], today)}" if late < 0 else "Due yesterday" if late == 1 else f"Due {late} days ago")
        else:
            title = f"{len(promises)} things you promised"
            body = "\n".join(p[1]["what"] for p in promises[:4])
        key = "promise:" + ",".join(f"{p[2].key}:{p[1]['what']}" for p in promises)
        found.append(
            (
                0,
                dt.datetime.combine(first[0], dt.time(), tzinfo=tz),
                Card(
                    id=_id(key),
                    kind="promise",
                    tag="Promised",
                    pebble="clay",
                    title=title,
                    body=body,
                    actions=[],
                    sources=[_source(p[2]) for p in promises[:3]],
                    created_at=clock.now(),
                ),
            )
        )
    return sorted(found, key=lambda entry: (entry[0], entry[1]))


def build(store: InboxStore, settings: InboxSettings, now: dt.datetime, sources: set[str]) -> list[Card]:
    """The cards for what is on, in the order Today shows them: replies, then what is coming."""
    wait = dt.timedelta(hours=settings.wait_hours)
    cards: list[Card] = []
    threads = [t for t in store.threads_for_cards(now - LONGEST_WAIT - dt.timedelta(days=1)) if t.source in sources]
    for source in ("mail", "messages"):
        if source not in sources:
            continue
        card = _reply_card(source, [t for t in threads if t.source == source and _waiting(t, store, now, wait)], now)
        if card:
            cards.append(card)
    cards += [card for _, _, card in _ahead(threads, now)[:MOST_AHEAD]]
    for card in cards:  # last line of defense: no code or sign-in link on a card
        card.title = redact(card.title)
        card.body = redact(card.body) if card.body else card.body
    return cards

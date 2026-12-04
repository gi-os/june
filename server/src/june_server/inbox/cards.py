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
import re
from collections.abc import Iterable

from .. import clock
from ..models import Card, SourceRef
from .redact import redact
from .settings import InboxSettings
from .store import InboxStore, Thread
from ..memory.personal import PLAIN_EVENT, stays_personal

SOURCE_KIND = {"mail": "mail", "messages": "message"}
LONGEST_WAIT = dt.timedelta(days=30)  # after this a reply is not worth a card
SOON = dt.timedelta(days=3)
MOST_AHEAD = 2
ORDERS_FOR = dt.timedelta(days=7)  # how long the card about a mail that tried to give June orders stays on Today
# What an address looks like when it is safe to put on a card: nothing a sender could use to carry words in.
SAFE_ADDRESS = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


def _id(*parts: str) -> str:
    return "card_" + hashlib.sha256(":".join(parts).encode()).hexdigest()[:12]


PLAIN_SOURCE = {"mail": "Mail", "messages": "Messages"}  # a quiet thread's source, named without its subject


def quiet(thread: Thread) -> bool:
    """A thread with something in it that stays personal (#457): its cards say who wrote and when, and none of its words,
    not even its subject. Known once the reader has been through it, or from the subject alone before then."""
    return bool(thread.verdict.get("personal")) or stays_personal(thread.title)


# A quiet thread's things, each by its plain word: the day stays, the reader's words don't (#457). The reader wrote
# them from a thread that holds something personal, and the floor is a short list, so none of them is shown.
PLAIN_WHAT = {"deliveries": "A delivery", "events": PLAIN_EVENT, "promises": "do something"}
PLAIN_PROMISE = "Something you promised"  # one line of several promises


# Words that tell nothing about which event a title is: it still takes a shared word that says something to be the same one.
_PLAIN_TITLE_WORDS = frozenset("the and for with from our your you meeting call".split())


def _title_words(text: str) -> set[str]:
    return {word for word in re.findall(r"[^\W_]+", text.casefold()) if len(word) > 2 and word not in _PLAIN_TITLE_WORDS}


def on_calendar(what: str, day: dt.date, time: dt.time | None, events: Iterable[tuple[dt.datetime, str, bool]]) -> bool:
    """Whether an event learned from mail is one the calendar already has. ``events`` are the calendar's, as (start, title,
    all day). The same day; the same time when both have one (one with no time, or an all-day one, takes two words in common
    instead of one); and words in common that say something. The calendar's cards cover it, so mail makes none."""
    mine = _title_words(what)
    for start, title, all_day in events:
        if start.date() != day:
            continue
        timed = time is not None and not all_day
        if timed and (start.hour, start.minute) != (time.hour, time.minute):
            continue
        theirs = _title_words(title)
        need = min(1 if timed else 2, len(mine), len(theirs))
        if need and len(mine & theirs) >= need:
            return True
    return False


def _what(thread: Thread, kind: str, item: dict) -> str:
    return PLAIN_WHAT[kind] if quiet(thread) else item["what"]


def _source(thread: Thread) -> SourceRef:
    digest = hashlib.sha256(f"{thread.source}:{thread.key}".encode()).hexdigest()[:16]
    title = PLAIN_SOURCE[thread.source] if quiet(thread) else (thread.title or "Conversation")
    return SourceRef(kind=SOURCE_KIND[thread.source], id=f"src_{digest}", title=title[:80], at=thread.last_at)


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


def _people(source: str, threads: list[Thread], senders: dict[str, str]) -> list[list[Thread]]:
    """The threads that wait, grouped by who they wait on, the one waited on longest first. In mail a person is an address: one
    person writes several threads, and one name can be two people. A chat in Messages is a person."""
    groups: dict[str, list[Thread]] = {}
    for thread in sorted(threads, key=lambda t: t.last_at):
        who = senders.get(thread.key, "").casefold() if source == "mail" else ""
        groups.setdefault(who or thread.key, []).append(thread)
    return list(groups.values())


def _reply_card(source: str, threads: list[Thread], now: dt.datetime, senders: dict[str, str] | None = None) -> Card | None:
    if not threads:
        return None
    people = _people(source, threads, senders or {})
    names = [(group[-1].last_sender or "Someone").strip() for group in people]
    if len(people) == 1 and len(people[0]) == 1:
        only = people[0][0]
        title = f"{names[0]} is waiting on a reply"
        named = source == "mail" and only.title and not quiet(only)
        body = f"{only.title}, {ago(only.last_at, now)}" if named else f"By {'email' if source == 'mail' else 'text'}, {ago(only.last_at, now)}"
    elif len(people) == 1:
        title = f"{names[0]} has {len(people[0])} threads waiting"
        quietly = "By email" if source == "mail" else "By text"
        body = "\n".join(f"{quietly if quiet(t) else (t.title or 'No subject')}, {ago(t.last_at, now)}" for t in people[0][:3])
    else:
        if len(people) == 2 and names[0].casefold() != names[1].casefold():
            title = f"{names[0]} and {names[1]} are waiting on a reply"
        else:
            title = f"{len(people)} people are waiting on a reply"
        body = "\n".join(f"{name}, {ago(group[0].last_at, now)}" for name, group in list(zip(names, people))[:3])
    key = f"reply:{source}:" + ",".join(t.key for t in sorted(threads, key=lambda t: t.last_at))
    return Card(
        id=_id(key, str(now.date())),
        kind="people",
        tag="Reply",
        pebble="ochre",
        title=title,
        body=body,
        actions=[],
        sources=[_source(group[0]) for group in people[:3]],
        created_at=clock.now(),
    )


def _orders_card(store: InboxStore, threads: list[Thread], now: dt.datetime) -> Card | None:
    """A mail the model that read it says tried to give June orders (``verdict.instructs``). June did none of it: she has no tool
    while she reads. The card says so and who sent it, by address, and never has an action. None of the mail's words is on it: no
    subject, no name as sent (a name is whatever its sender wrote), only a yes or a no from the model and the address."""
    flagged = sorted(
        (t for t in threads if t.source == "mail" and t.verdict.get("instructs") is True and now - t.last_at <= ORDERS_FOR),
        key=lambda t: t.last_at, reverse=True,
    )  # fmt: skip
    if not flagged:
        return None
    addresses = [a if SAFE_ADDRESS.match(a := store.last_sender_address(t.key)) else "" for t in flagged]
    if len(flagged) == 1:
        title = f"A mail from {addresses[0]} tried to give June orders" if addresses[0] else "A mail tried to give June orders"
        body = "June ignored it. Nothing it asked was done."
    else:
        title = f"{len(flagged)} mails tried to give June orders"
        body = "\n".join([*(f"From {a}" for a in addresses[:3] if a), "June ignored them. Nothing they asked was done."])
    return Card(
        id=_id("orders", *(t.key for t in flagged)),
        kind="other",
        tag="Heads up",
        pebble="clay",
        title=title,
        body=body,
        actions=[],
        sources=[
            SourceRef(kind="mail", id=_source(t).id, title=a or "A mail", at=t.last_at) for t, a in list(zip(flagged, addresses))[:3]
        ],
        created_at=clock.now(),
    )


def _ahead(threads: list[Thread], now: dt.datetime, calendar: Iterable[tuple[dt.datetime, str, bool]] = ()) -> list[tuple[int, dt.datetime, Card]]:
    """Promises, deliveries and events worth a card now, as (rank, when, card). An event the ``calendar`` has already (today's
    events, as for ``on_calendar``) is not one more card: Today has its own for it."""
    calendar = list(calendar)
    today, tz = now.date(), now.tzinfo
    found: list[tuple[int, dt.datetime, Card]] = []
    promises: list[tuple[dt.date, dict, Thread]] = []
    for thread in threads:
        if thread.kind == "bulk":
            continue
        for item in thread.verdict.get("promises", []):
            if item.get("done"):
                continue  # kept: a later mail showed it was done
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
                            title=f"{_what(thread, 'deliveries', item)} {'was due' if day < today else 'arrives'} {when_phrase(day, today)}".replace("was due today", "arrives today"),
                            body=None if quiet(thread) else (thread.title or None),
                            actions=[],
                            sources=[_source(thread)],
                            created_at=clock.now(),
                        ),
                    )
                )
        for item in thread.verdict.get("events", []):
            day, time = _moment(item["when"], tz)
            start = dt.datetime.combine(day, time or dt.time(23, 59), tzinfo=tz)
            if on_calendar(item["what"], day, time, calendar):
                continue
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
                            title=f"{_what(thread, 'events', item)} {when_phrase(day, today)}{at}",
                            body=None if quiet(thread) else (thread.title or None),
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
            title = f"You said you'd {_what(first[2], 'promises', first[1])}"
            late = (today - first[0]).days
            body = (None if not first[1].get("by") else "Due today" if late == 0 else f"Due {when_phrase(first[0], today)}" if late < 0 else "Due yesterday" if late == 1 else f"Due {late} days ago")
        else:
            title = f"{len(promises)} things you promised"
            body = "\n".join(PLAIN_PROMISE if quiet(p[2]) else p[1]["what"] for p in promises[:4])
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


def build(store: InboxStore, settings: InboxSettings, now: dt.datetime, sources: set[str],
          calendar: Iterable[tuple[dt.datetime, str, bool]] = ()) -> list[Card]:
    """The cards for what is on, in the order Today shows them: replies, then what is coming. ``calendar`` is today's calendar
    (start, title, all day): an event the mail tells about that is on it makes no card here."""
    wait = dt.timedelta(hours=settings.wait_hours)
    cards: list[Card] = []
    threads = [t for t in store.threads_for_cards(now - LONGEST_WAIT - dt.timedelta(days=1)) if t.source in sources]
    for source in ("mail", "messages"):
        if source not in sources:
            continue
        waiting = [t for t in threads if t.source == source and _waiting(t, store, now, wait)]
        card = _reply_card(source, waiting, now, store.last_senders([t.key for t in waiting]) if source == "mail" else {})
        if card:
            cards.append(card)
    cards += [card for _, _, card in _ahead(threads, now, calendar)[:MOST_AHEAD]]
    if "mail" in sources and (warning := _orders_card(store, threads, now)) is not None:
        cards.insert(0, warning)  # first: it is the one thing here that is about someone trying something
    for card in cards:  # last line of defense: no code or sign-in link on a card
        card.title = redact(card.title)
        card.body = redact(card.body) if card.body else card.body
    return cards

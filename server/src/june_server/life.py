"""Today, the day pages and the map, from your own data (phase 2).

On a real home server (a config file was loaded) these replace the sample
screens. They're built from what June actually has: the items the phone sent
(calendar, reminders, contacts, photos), your wiki, the chat, the skills June
learned, and what's waiting for your OK. Nothing here is invented; a screen
with nothing to show says so with an empty list.

Times from the phone are UTC; everything here is in the server's timezone,
which is yours.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import re
import unicodedata
from collections import Counter

from .memory.personal import RULE, left_out, stays_personal
from . import clock
from .activity import RECAP_AT
from .importer import PLACED
from .places import MOST_PLACES, observe
from .redact_text import redact_all
from .taint import fact_outside
from .voice import check
from .notes_service import meeting_id
from .models import (
    Action,
    Board,
    BoardItem,
    Card,
    DayEntry,
    DayNext,
    DayPage,
    DaySummary,
    Place,
    SourceRef,
    Today,
    Proposal,
)

log = logging.getLogger("june.life")

CARD_LIMIT = 8
EPOCH = dt.datetime.min.replace(tzinfo=dt.timezone.utc)  # "kept before it was written down" sorts as the oldest
KEPT_PLACES = 3  # of those places, the most that cards you kept hold when there are more cards than places
SOON = dt.timedelta(hours=3)
BIRTHDAYS_AHEAD = 7
MOST_REMINDER_CARDS = 3
HELD_TRANSCRIBE, HELD_DELETE = "act_transcribe", "act_delete_recording"  # the two `server` actions on a held recording
RESTART_SEEN = "act_restart_seen"  # "Got it" on a card about a step a restart cut off (a `server` action)
# The two answers on the one-time card about meetings (issue 763), both `server` actions.
MEETINGS_KEEP = "act_meetings_keep"
MEETINGS_LET_CLAUDE = "act_meetings_let_claude"
REMINDER_DONE = "act_reminder_done"  # the "Done" action on a reminder card (a `server` action)


def _plain(name: object) -> str:
    """A device's name as the owner reads it in a card's words: it is the name the device gave when it paired, so only
    letters, digits, spaces, hyphens, dots and underscores stay, cut short."""
    kept = "".join(char for char in str(name or "") if unicodedata.category(char)[0] in "LN" or char in " -._")
    return " ".join(kept.split())[:40].strip()


def _id(*parts: str) -> str:
    return hashlib.sha256(":".join(parts).encode()).hexdigest()[:12]


def _when(item: dict) -> dt.datetime | None:
    raw = item.get("at")
    if not raw:
        return None
    try:
        moment = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    try:
        return moment.astimezone(clock.now().tzinfo).replace(microsecond=0)
    except (OverflowError, ValueError):
        return None  # a date at the edge of what a date can hold, in this zone: it can't be shown, so it is left out, and the rest still shows


def _ends(item: dict, moment: dt.datetime) -> dt.datetime:
    """When an event is over: the end the phone sent (``data.ends``), or its start when it sent none."""
    raw = (item.get("data") or {}).get("ends")
    try:
        end = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
        if end is not None and end.tzinfo is None:
            end = end.replace(tzinfo=dt.timezone.utc)
        return max(end.astimezone(clock.now().tzinfo), moment) if end is not None else moment
    except (ValueError, OverflowError):
        return moment


def _hhmm(moment: dt.datetime) -> str:
    return f"{moment.hour:02d}:{moment.minute:02d}"


def _event_line(item: dict, moment: dt.datetime, *, with_time: bool = True) -> str:
    title = (item.get("title") or "Event").strip()
    people = [p for p in item.get("people") or [] if "@" not in p]
    where = (item.get("place") or "").splitlines()[0].strip() if item.get("place") else ""
    text = title + (f" with {', '.join(people[:3])}" if people else "") + (f" at {where}" if where else "")
    if not with_time:
        return text
    all_day = bool((item.get("data") or {}).get("all_day"))
    return text if all_day else f"{_hhmm(moment)} {text}"


def _source(kind: str, source: str, item: dict, moment: dt.datetime | None) -> SourceRef:
    return SourceRef(
        kind=kind,
        id="src_" + hashlib.sha256(f"{source}:{item.get('id')}".encode()).hexdigest()[:16],
        title=(item.get("title") or kind.title())[:80],
        at=moment or clock.now(),
    )


class Life:
    def __init__(self, state) -> None:
        self.state = state
        self._writing: set[dt.date] = set()  # days whose line the model is writing now
        self._places_kept: tuple[tuple, list[Place]] | None = None  # what ``places`` worked out, and what it was worked out from
        self._dated_kept: dict[str, tuple[tuple, list[tuple[dt.datetime, dict]]]] = {}  # the same, for ``_dated``

    # --- what June has ---

    def _dated(self, source: str) -> list[tuple[dt.datetime, dict]]:
        """The source's items that have a time, with it in the Mac's own zone, earliest first. Worked out once and kept
        until the file changes (or the zone's offset does, in a change of summer time): it is shared, so never change it."""
        importer = self.state.importer
        source_now = (importer.stamp(source), clock.now().tzinfo)
        kept = self._dated_kept.get(source)
        if kept is not None and kept[0] == source_now:
            return kept[1]
        found = []
        for item in importer.view(source).values():
            moment = _when(item)
            if moment is not None:
                found.append((moment, item))
        found.sort(key=lambda pair: pair[0])
        self._dated_kept[source] = (source_now, found)
        return found

    def _events_on(self, day: dt.date) -> list[tuple[dt.datetime, dict]]:
        return [(m, item) for m, item in self._dated("calendar") if m.date() == day]

    def event_ends(self, source_ids, now: dt.datetime) -> list[dt.datetime]:
        """When the timed calendar events of today and tomorrow with these source ids (``SourceRef.id``) are over, for those not
        over yet: a check-in about them has nothing to say after the last of them."""
        wanted = set(source_ids)
        found = []
        for day in (now.date(), now.date() + dt.timedelta(days=1)):
            for moment, item in self._events_on(day):
                if (item.get("data") or {}).get("all_day") or _source("calendar", "calendar", item, moment).id not in wanted:
                    continue
                if (end := _ends(item, moment)) > now:
                    found.append(end)
        return found

    def _open_reminders(self) -> list[tuple[dt.datetime, dict]]:
        return [(m, item) for m, item in self._dated("reminders") if not (item.get("data") or {}).get("done")]

    # --- Today ---

    def today(self) -> Today:
        now = clock.now()
        cards = self._first_screen(self._cards(now))
        self.state.stream.mark_seen(cards)  # a follow-up's three days start when it is really sent, not when it is cut off
        if any(action.id == MEETINGS_KEEP for card in cards for action in card.actions):
            self.state.privacy.meetings_card_shown()  # really on Today now, not only made
        name = self.state.settings.you.name.strip()
        part = "morning" if now.hour < 12 else "afternoon" if now.hour < 18 else "evening"
        greeting = f"Good {part}, {name}." if name else f"Good {part}."
        return Today(date=now.date(), greeting=greeting, summary=self._summary(now), cards=cards)

    def _first_screen(self, cards: list[Card]) -> list[Card]:
        """The few cards Today shows, out of ``_cards`` (new ones first, kept ones last). Cards you kept hold places: up to
        ``KEPT_PLACES`` of the ``CARD_LIMIT``, the ones you kept last, so a card you kept is not out of view just because
        Today has many new ones, and however many you keep they still can't push a due reminder or what is coming up off the
        screen. Places new cards leave empty go to more kept ones; the rest are on Today, past the limit, until you remove them."""
        if len(cards) <= CARD_LIMIT:
            return cards
        kept = [c for c in cards if c.stream and c.stream.kept]
        new = [c for c in cards if not (c.stream and c.stream.kept)]
        shown = new[: CARD_LIMIT - min(len(kept), KEPT_PLACES)]
        last = sorted(kept, key=lambda c: self.state.stream.kept_since(c.id) or EPOCH, reverse=True)[: CARD_LIMIT - len(shown)]
        held = {c.id for c in last}
        return shown + [c for c in kept if c.id in held]

    def all_cards(self) -> list[Card]:
        """Every card Today has right now, past the few it shows."""
        return self._cards(clock.now())

    def _summary(self, now: dt.datetime) -> str:
        left = [m for m, _ in self._events_on(now.date()) if m >= now]
        due = len(self._due_reminders(now))
        bits = []
        if left:
            bits.append(f"{len(left)} more on your calendar" if len(left) > 1 else "one more thing on your calendar")
        if due:
            bits.append(f"{due} reminder{'s' if due != 1 else ''} due")
        return " · ".join(bits) if bits else "Nothing on the calendar for the rest of today"

    def _due_reminders(self, now: dt.datetime) -> list[tuple[dt.datetime, dict]]:
        end = dt.datetime.combine(now.date(), dt.time(23, 59), tzinfo=now.tzinfo)
        return [(m, item) for m, item in self._open_reminders() if (item.get("data") or {}).get("due") and m <= end]

    def _cards(self, now: dt.datetime) -> list[Card]:
        cards: list[Card] = []
        live = list(self.state.today.cards.values())  # live ones: June needs you in the browser, a check-in
        said = {s.id for c in live if c.stream and c.stream.from_ == "check_in" for s in c.sources if s.kind == "calendar"}  # events a check-in is about
        cards += [c for c in live if not (c.stream and c.stream.kept)]
        cards += self._waiting_cards()
        cards += self._held_recording_cards()
        cards += self._restart_cards()
        cards += self._meetings_kept_card()
        cards += self.state.connectors.cards()  # an app or service June suggests connecting
        cards += self._recap_cards(now)
        # One event is one card: a check-in about it stands for the "Coming up" card, and the day's list has no card of its own for
        # the one event that already has one.
        coming = [c for c in self._next_event_card(now) if not any(s.id in said for s in c.sources)]
        cards += coming
        cards += self._agenda_card(now, said | {s.id for c in coming for s in c.sources})
        cards += self._reminder_cards(now)
        cards += self._inbox_cards(now)
        cards += self._birthday_cards(now)
        cards += self._learned_cards(now)
        cards += self._meeting_cards(now)
        cards += [c for c in live if c.stream and c.stream.kept]
        # What you kept (a card of the stream's, a follow-up, a recap) stays, but after everything that needs you now, so
        # however many you keep they can't push a due reminder or what is coming up off the few cards Today shows.
        return [c for c in cards if not (c.stream and c.stream.kept)] + [c for c in cards if c.stream and c.stream.kept]

    def _meeting_cards(self, now: dt.datetime) -> list[Card]:
        """From a notes service: prep before a meeting, what was decided, and what you owe."""
        services, cards, owed_cards = self.state.services, [], []
        for service, meeting in services.upcoming(now, SOON)[:1]:
            if meeting.prep:
                cards.append(self._card(
                    f"prep:{meeting.id}", kind="other", tag=f"Prep · {service.settings.name}", pebble="mist",
                    title=f"{meeting.title} at {meeting.starts_at.astimezone():%H:%M}", body=meeting.prep.summary,
                    actions=[Action(id="act_open", label="Open", kind="link", target=f"june://meetings/{meeting.id}")],
                    sources=[doc.source for doc in meeting.prep.docs][:1],
                ))
        for service, found in services.recent(now):
            ref = services._ref(service, found)
            link = [Action(id="act_open", label="Open", kind="link", target=f"june://meetings/{meeting_id(service.settings.id, found.ext_id)}")]
            if found.starts_at.astimezone().date() == now.date() and found.decisions:
                cards.append(self._card(
                    f"decided:{ref.id}", kind="other", tag=f"Decided · {service.settings.name}", pebble="sage",
                    title=found.title, body="; ".join(found.decisions), actions=link, sources=[ref],
                ))
            for owed in services.owed(found):
                card = self._card(
                    f"owed:{ref.id}:{owed.text}", kind="promise", tag=f"You owe · {service.settings.name}", pebble="ochre",
                    title=f"{owed.text}{_due(owed.due, now.date())}",
                    body=(f"For {owed.to}, from " if owed.to else "From ") + f"{found.title}, {found.starts_at.astimezone():%b %-d}",
                    actions=link, sources=[ref],
                )
                # A follow-up is in the stream: grounded in the meeting it came from, with Keep and Not now.
                said = f"{owed.text} {owed.to or ''} {found.title} {found.starts_at.astimezone():%b %-d} {_due(owed.due, now.date())} {owed.due or ''}"
                if (card := self.state.stream.decorate(card, "follow_up", [said])) is not None:
                    owed_cards.append(card)
        return cards + self.state.stream.admit(owed_cards)  # follow-ups come at the stream's pace

    def _held_recording_cards(self) -> list[Card]:
        """A recording a removed device sent in full waits here until the owner says what to do with it."""
        return [
            self._card(
                f"held:{meeting_id}", kind="other", tag="Held", pebble="ochre",
                title=f"A recording from '{_plain(name) or 'a device'}', which you removed, wasn't transcribed",
                actions=[
                    Action(id=HELD_TRANSCRIBE, label="Transcribe", kind="server", target=meeting_id),
                    Action(id=HELD_DELETE, label="Delete", kind="server", target=meeting_id),
                ],
            )
            for meeting_id, name in self.state.meetings.held()
        ]

    def _restart_cards(self) -> list[Card]:
        """An approved step a restart cut off stays on Today until it is closed: it may or may not have happened."""
        return [
            self._card(
                f"restarted:{p.id}", kind="other", tag="Did not finish", pebble="clay", title=p.title, body=p.result,
                proposal_id=p.id, actions=[Action(id=RESTART_SEEN, label="Got it", kind="server", target=p.id)],
            )
            for p in self.state.proposals.unfinished_by_restart()
        ]

    def _meetings_kept_card(self) -> list[Card]:
        """Once, on a server set up before meetings joined never_send: they stay home now. It stays until it is answered,
        and no answer keeps them home. The way out asks for the owner's key (``PrivacyService.ask_to_send``)."""
        if not self.state.privacy.meetings_card_open():
            return []
        return [self._card(
            "privacy:meetings", kind="other", tag="Privacy", pebble="mist", title="Meetings now stay home",
            body="Your meeting notes and transcripts stay on your server. Claude doesn't see them.",
            actions=[
                Action(id=MEETINGS_KEEP, label="Keep at home", kind="server", target=""),
                Action(id=MEETINGS_LET_CLAUDE, label="Let Claude read meeting notes and transcripts", kind="server", target=""),
            ],
        )]

    def _card(self, key: str, **fields) -> Card:
        fields.setdefault("actions", [])
        fields.setdefault("sources", [])
        fields.setdefault("created_at", clock.now())
        return Card(id=f"card_{_id(key)}", **fields)

    def _waiting_cards(self) -> list[Card]:
        # An app June offers has a card of its own, so it isn't also "waiting on you".
        return [self.waiting_card(p) for p in self.state.proposals.all("waiting") if not self.state.suggestions.owns(p.id)]

    def _recap_cards(self, now: dt.datetime) -> list[Card]:
        """In the evening, if June did anything on her own today: a line about it, and a way to the whole list. If quiet hours
        kept it from coming that evening, yesterday's comes in the morning (until noon), once, worded as yesterday's. One
        you kept stays until you remove it (up to 30 days): its day is built again each time, worded for that day."""
        days = []
        if _hhmm(now) >= RECAP_AT:
            days.append((now.date(), False))
        elif now.hour < 12:
            days.append((now.date() - dt.timedelta(days=1), True))
        kept = self.state.stream.derived_kept
        for back in range(0, 31):
            day = now.date() - dt.timedelta(days=back)
            if f"card_{_id(f'recap:{day}')}" in kept and all(day != d for d, _ in days):
                days.append((day, False))
        cards = []
        for day, late in days:
            card = self._recap_card(day, now)
            if card is None:
                continue
            if late and card.id not in kept and (seen_at := self.state.stream.derived_seen.get(card.id)):
                if dt.datetime.fromisoformat(seen_at).astimezone(now.tzinfo).date() == day:
                    continue  # it did come that evening (one sent this morning is the same card, and stays)
            shown = self.state.stream.decorate(card, "recap", self._recap_texts(day))
            if shown is not None:
                cards += self.state.stream.admit([shown])
        return cards

    def _recap_texts(self, day: dt.date) -> list[str]:
        done = self.state.activity.on_her_own(day)
        texts = [" ".join(str(part) for part in (item["title"], item.get("detail"), item.get("count", 1), item.get("noun")) if part) for item in done]
        totals = Counter()
        for item in done:
            totals[item.get("noun") or item["kind"]] += int(item.get("count", 1))
        return texts + [f"{noun} {count}" for noun, count in totals.items()] + [day.isoformat()]  # the day the card names is the day of the items

    def _recap_card(self, day: dt.date, now: dt.datetime) -> Card | None:
        sentence = self.state.activity.recap(day)
        if sentence is None:
            return None
        label = "Today" if day == now.date() else "Yesterday" if day == now.date() - dt.timedelta(days=1) else f"On {day:%b} {day.day}"
        sentence = label + sentence.removeprefix("Today")  # the card keeps the day it is about
        done = self.state.activity.on_her_own(day)
        return self._card(
            f"recap:{day}",
            kind="other",
            tag="What June did",
            pebble="sage",
            title=sentence,
            actions=[Action(id="act_activity", label="See", kind="link", target="june://activity")],
            # A source is text handed on (a thread opened from the card carries it), so it is masked like every such text.
            sources=[SourceRef(kind="activity", id=item["id"], title=redact_all(item["title"])[:80], at=dt.datetime.fromisoformat(item["at"])) for item in done[:5]],
        )

    def waiting_card(self, proposal: Proposal) -> Card:
        """Today's card for a proposal that waits for your yes."""
        return self._card(
            f"waiting:{proposal.id}",
            kind="other",
            tag="Waiting on you",
            pebble="ochre",
            title=proposal.title,
            body=proposal.summary,
            proposal_id=proposal.id,
            actions=[Action(id="act_look", label="Look", kind="approve", target=proposal.id)],
        )

    def _next_event_card(self, now: dt.datetime) -> list[Card]:
        for moment, item in self._events_on(now.date()):
            if now <= moment <= now + SOON and not (item.get("data") or {}).get("all_day"):
                minutes = int((moment - now).total_seconds() // 60)
                when = f"in {minutes} min" if minutes < 60 else f"at {_hhmm(moment)}"
                return [
                    self._card(
                        f"next:{item.get('id')}",
                        kind="travel" if item.get("place") else "other",
                        tag="Coming up",
                        pebble="ochre",
                        title=f"{(item.get('title') or 'Event').strip()} {when}",
                        body=_event_line(item, moment, with_time=False),
                        sources=[_source("calendar", "calendar", item, moment)],
                    )
                ]
        return []

    def _agenda_card(self, now: dt.datetime, covered: set[str] = frozenset()) -> list[Card]:
        """The day's list. ``covered`` are the source ids of events that already have a card: a list of that one event adds nothing."""
        left = [(m, item) for m, item in self._events_on(now.date()) if m >= now or (item.get("data") or {}).get("all_day")]
        if not left or (len(left) == 1 and _source("calendar", "calendar", left[0][1], left[0][0]).id in covered):
            return []
        title = "One more thing today" if len(left) == 1 else f"{len(left)} more things today"
        return [
            self._card(
                f"agenda:{now.date()}",
                kind="other",
                tag="Today",
                pebble="sage",
                title=title,
                body="\n".join(_event_line(item, m) for m, item in left[:6]),
                actions=[Action(id="act_day", label="Day page", kind="link", target=f"june://days/{now.date()}")],
                sources=[_source("calendar", "calendar", item, m) for m, item in left[:5]],
            )
        ]

    def _reminder_cards(self, now: dt.datetime) -> list[Card]:
        due = self._due_reminders(now)
        cards = []
        for moment, item in due[:MOST_REMINDER_CARDS]:
            late = (now.date() - moment.date()).days
            body = "Due today" if late <= 0 else "Due yesterday" if late == 1 else f"Due {late} days ago"
            cards.append(
                self._card(
                    f"reminder:{item.get('id')}",
                    kind="reminder",
                    tag="Reminder",
                    pebble="clay",
                    title=(item.get("title") or "Reminder").strip(),
                    body=body,
                    # The reminder's own id on the phone (its ``external_id``), so Done knows which one it is (docs/api.md, "On the phone").
                    sources=[SourceRef(kind="task", id=str(item.get("id")), title=(item.get("title") or "Reminder")[:80], at=moment)],
                    # Only where a phone can be asked to tick it off: one that sent it and does tasks.
                    actions=[Action(id=REMINDER_DONE, label="Done", kind="server", target="")] if self.state.phone.owner_of(str(item.get("id"))) else [],
                )
            )
        undated = [item for _, item in self._open_reminders() if not (item.get("data") or {}).get("due")]
        if len(due) > MOST_REMINDER_CARDS or undated:
            count = len(due) - MOST_REMINDER_CARDS + len(undated) if len(due) > MOST_REMINDER_CARDS else len(undated)
            names = [(item.get("title") or "").strip() for item in undated[:3] if item.get("title")]
            more = " more" if cards else ""
            cards.append(
                self._card(
                    f"reminders:{now.date()}",
                    kind="reminder",
                    tag="Reminders",
                    pebble="clay",
                    title=f"{count}{more} open reminder{'s' if count != 1 else ''}",
                    body=", ".join(names) or None,
                )
            )
        return cards

    def _inbox_cards(self, now: dt.datetime) -> list[Card]:
        """Replies waiting on you, and what is coming from mail and Messages (see inbox/cards.py). An event a mail tells about that
        is on today's calendar has its cards from the calendar, so the mail makes none."""
        calendar = [(m, (item.get("title") or "").strip(), bool((item.get("data") or {}).get("all_day"))) for m, item in self._events_on(now.date())]
        try:
            return self.state.inbox.cards(now, calendar)
        except Exception:  # Today shows without these rather than not at all
            log.warning("Cards from mail and Messages are not available", exc_info=True)
            return []

    def _birthday_cards(self, now: dt.datetime) -> list[Card]:
        cards = []
        for item in self.state.importer.view("contacts").values():
            raw = str((item.get("data") or {}).get("birthday") or "")
            month_day = raw[-5:]
            try:
                month, day = (int(part) for part in month_day.split("-"))
                birthday = dt.date(now.year, month, day)
            except ValueError:
                continue
            if birthday < now.date():
                try:
                    birthday = birthday.replace(year=now.year + 1)
                except ValueError:
                    continue
            ahead = (birthday - now.date()).days
            if ahead > BIRTHDAYS_AHEAD:
                continue
            name = (item.get("title") or "").strip()
            when = "today" if ahead == 0 else "tomorrow" if ahead == 1 else clock.weekday(birthday)
            page = self.state.mine.store.find(name) if name else None
            cards.append(
                self._card(
                    f"birthday:{item.get('id')}:{birthday.year}",
                    kind="people",
                    tag="Birthday",
                    pebble="lilac",
                    title=f"{name}'s birthday is {when}",
                    actions=[Action(id="act_page", label="Open", kind="open", target=page.id)] if page else [],
                )
            )
        return sorted(cards, key=lambda card: card.title)

    def _learned_cards(self, now: dt.datetime) -> list[Card]:
        yesterday = now.date() - dt.timedelta(days=1)
        nights = [night for night in self.state.recent_nights(7) if night.date in (yesterday, now.date())]
        changes = [change for night in nights for change in night.changes]
        if not changes:
            return []
        card = self._card(
            f"learned:{now.date()}:{len(changes)}",
            kind="overnight",
            tag="Learned",
            pebble="sage",
            title=changes[0].text if len(changes) == 1 else f"{len(changes)} new things June learned",
            actions=[Action(id="act_learned", label="See", kind="link", target="june://learned")],
            sources=[_source("note", "learned", {"id": change.id, "title": change.text}, now) for change in changes[:5]],
        )
        # It rests on what the night changed: each change is a source, and the words are checked against them.
        shown = self.state.stream.decorate(card, "overnight", [change.text for change in changes] + [f"{len(changes)} new things June learned"])
        return self.state.stream.admit([shown]) if shown is not None else []

    # --- the day pages ---

    def _entries(self, day: dt.date, withheld: frozenset[str] = frozenset(), outside: list[str] | None = None) -> list[DayEntry]:
        """The day's entries. ``withheld`` leaves out the entries of those categories (for a cloud model). ``outside``, when
        given, gets the words of each "Noted on" line made from a fact that is outside text (``taint.fact_outside``: one saved in
        a turn that read something from outside), for a caller that hands the lines to a model."""
        entries = []
        for moment, item in [] if "calendar" in withheld else self._events_on(day):
            all_day = bool((item.get("data") or {}).get("all_day"))
            entries.append(
                DayEntry(
                    time="00:00" if all_day else _hhmm(moment),
                    text=_event_line(item, moment, with_time=False),
                    source=_source("calendar", "calendar", item, moment),
                    ink="sage",
                )
            )
        for moment, item in [] if "reminders" in withheld else self._dated("reminders"):
            if moment.date() == day and (item.get("data") or {}).get("done"):
                entries.append(
                    DayEntry(time=_hhmm(moment), text=f"Done: {(item.get('title') or '').strip()}", source=_source("task", "reminders", item, moment), ink="clay")
                )
        by_place: dict[str, list[dt.datetime]] = {}
        for moment, item in [] if "photos" in withheld else self._dated("photos"):
            if moment.date() == day:
                by_place.setdefault((item.get("place") or "").strip(), []).append(moment)
        for place, moments in sorted(by_place.items(), key=lambda pair: pair[1][0]):
            n = len(moments)
            where = f" at {place}" if place else ""
            entries.append(DayEntry(time=_hhmm(moments[0]), text=f"Took {n} photo{'s' if n != 1 else ''}{where}", ink="lilac"))
        seen_places = set()
        for moment, item in [] if "location" in withheld else self._dated("location"):
            place = (item.get("place") or "").strip()
            if moment.date() == day and place and place not in seen_places:
                seen_places.add(place)
                entries.append(DayEntry(time=_hhmm(moment), text=f"At {place}", ink="ochre"))
        chats = [m for m in self.state.messages if m.role == "you" and m.created_at.astimezone(clock.now().tzinfo).date() == day]
        if chats:
            first = chats[0].created_at.astimezone(clock.now().tzinfo)
            entries.append(DayEntry(time=_hhmm(first), text=f"Talked with June ({len(chats)} message{'s' if len(chats) != 1 else ''})", ink="mist"))
        # A cloud model is told only of facts noted while Claude answered: one from a chat at home may hold anything.
        claude_chats = self.state.cloud_chat_sources() if withheld else None
        alone = self.state._alone() if outside is not None else None
        for page in self.state.mine.store.pages():
            if "personal" in withheld and stays_personal(page.title, *page.aliases):
                continue  # a page named in words that stay personal stays home whole, its name with it (#457)
            for fact in page.facts:
                if fact.date == day and fact.source is not None and fact.source.kind == "chat":
                    if "personal" in withheld and stays_personal(fact.text):
                        continue  # what stays personal never goes to a cloud model (#457)
                    if claude_chats is None or fact.source.id in claude_chats:
                        entries.append(DayEntry(time=self._noted_at(fact), text=f"Noted on {page.title}: {fact.text}", ink="ochre"))
                        if outside is not None and fact_outside(fact, alone):
                            outside.append(fact.text)
        return sorted(entries, key=lambda entry: entry.time)

    def _noted_at(self, fact) -> str:
        """When a fact from chat was noted: the time its source was kept (``index.remember_source``), on the clock of the
        day page. A fact from before that time was kept stays at the end of its day."""
        at = self.state.mine.index.source_time(fact.source.id)
        try:
            moment = dt.datetime.fromisoformat(at).astimezone(clock.now().tzinfo) if at else None
        except ValueError:
            moment = None
        return _hhmm(moment) if moment is not None and moment.date() == fact.date else "23:59"

    def went_to(
        self, wanted: str, withheld: frozenset[str] = frozenset(), *, first: dt.date | None = None, last: dt.date | None = None,
        most: int = 5,
    ) -> list[tuple[dt.datetime, str]]:
        """The newest days they were at a place whose name holds every word of ``wanted``, as (when, the day page's own words):
        a visit ("At the gym"), or photos taken there. One line a day for a place, from its first time that day. Only what the
        day page shows (``_entries``), and what ``withheld`` keeps home is left out: places for ``location``, photos for ``photos`` and, with
        ``location`` kept home, no photo's place either."""
        words = [word for word in re.findall(r"[\w'-]+", wanted.casefold()) if len(word) > 1]
        if not words:
            return []
        found: dict[tuple[dt.date, str, str], tuple[dt.datetime, str]] = {}
        for source, words_for in (("location", "At {}"), ("photos", "Took photos at {}")):
            if source in withheld or "location" in withheld:
                continue  # the places of photos are where they were: with location kept home, they are looked up no more than visits are
            for moment, item in self._dated(source):
                place = (item.get("place") or "").strip()
                day = moment.date()
                if not place or (first is not None and day < first) or (last is not None and day > last):
                    continue
                if all(word in place.casefold() for word in words):
                    found.setdefault((day, place, source), (moment, words_for.format(place)))  # earliest first: the first time that day
        return sorted(found.values(), key=lambda pair: pair[0], reverse=True)[:most]

    def day_page(self, day: dt.date) -> DayPage:
        now = clock.now()
        entries = self._entries(day)
        upcoming = []
        if day == now.date():
            upcoming = [
                DayNext(time=None if (item.get("data") or {}).get("all_day") else _hhmm(m), text=_event_line(item, m, with_time=False))
                for m, item in self._events_on(day)
                if m >= now
            ]
        if entries or upcoming:
            busy = len([e for e in entries if e.ink == "sage"]) + len(upcoming)
            note = "A quiet one." if busy <= 1 else "A full day." if busy >= 5 else "A few things on."
            note = self.written_note(day) or note
        else:
            note = "Nothing here yet."
        return DayPage(
            date=day,
            weekday=clock.weekday(day),
            moon=clock.moon(day),
            entries=entries,
            next=upcoming,
            note=note,
        )

    def summaries(self, first: dt.date, last: dt.date) -> list[DaySummary]:
        counts: dict[dt.date, int] = {}
        for source in ("calendar", "reminders", "photos"):
            seen_photo_days = set()
            for moment, item in self._dated(source):
                day = moment.date()
                if not first <= day <= last:
                    continue
                if source == "reminders" and not (item.get("data") or {}).get("done"):
                    continue
                if source == "photos":
                    if day in seen_photo_days:
                        continue
                    seen_photo_days.add(day)
                counts[day] = counts.get(day, 0) + 1
        result = []
        day = first
        while day <= last:
            result.append(DaySummary(date=day, entry_count=counts.get(day, 0)))
            day += dt.timedelta(days=1)
        return result

    # --- the map ---

    def boards(self) -> list[Board]:
        """One board per kind of page in your wiki, the pages laid out in a circle."""
        titles = {"person": "People", "place": "Places", "project": "Projects", "device": "Devices"}
        pebbles = {"person": "lilac", "place": "sage", "project": "ochre", "device": "clay"}
        pages = self.state.mine.store.pages()
        boards = []
        for kind, title in titles.items():
            mine = sorted((page for page in pages if page.kind == kind), key=lambda page: page.title.lower())
            if not mine:
                continue
            items = []
            for n, page in enumerate(mine):
                angle = 2 * math.pi * n / max(len(mine), 1)
                radius = 0.36 if len(mine) > 1 else 0
                items.append(
                    BoardItem(
                        page_id=page.id,
                        title=page.title,
                        subtitle=(page.summary or title.rstrip("s"))[:60],
                        x=round(0.5 + radius * math.cos(angle), 3),
                        y=round(0.5 + radius * math.sin(angle), 3),
                    )
                )
            boards.append(
                Board(id=f"bd_{kind}", title=title, pebble=pebbles[kind], count=len(mine), items=items, links=[], notes=[])
            )
        return self._flag_places(boards)

    def _flag_places(self, boards: list[Board]) -> list[Board]:
        """Mark the board items whose page is on the map, so an app that draws the map leaves them out."""
        on_map = {place.page_id for place in self.places()}
        for board in boards:
            for item in board.items:
                if item.page_id in on_map:
                    item.on_map = True
        return boards

    def places(self) -> list[Place]:
        """The places with a page and a spot: one per place page in your named photos and visits (``places.observe``).

        A place stands at the spot (the phone's coordinates, rounded to three decimals) most of its photos and
        visits share. One without a spot isn't listed. Newest first. Coordinates are read here and nowhere
        else: they are not in any page, card or prompt (``brain.shielded``).

        Worked out once: the answer is kept until the pages or the imported photos and visits change."""
        importer, store = self.state.importer, self.state.mine.store
        source = (store.version, *(importer.stamp(name) for name in PLACED))
        kept = self._places_kept
        if kept is not None and kept[0] == source:
            return [place.model_copy() for place in kept[1]]
        places = []
        for here in observe(importer, store).values():
            if here.spot is None:
                continue
            lat, lon = here.spot
            places.append(
                Place(
                    id="plc_" + hashlib.sha256(here.page.id.encode()).hexdigest()[:12],
                    name=here.page.title,
                    lat=lat,
                    lon=lon,
                    count=here.count,
                    last_seen=here.last,
                    page_id=here.page.id,
                )
            )
        found = sorted(places, key=lambda place: (-place.last_seen.timestamp(), place.name))[:MOST_PLACES]
        self._places_kept = (source, found)
        return [place.model_copy() for place in found]


    # --- June's line for a day ---

    def _note_path(self, day: dt.date):
        return self.state.settings.server.data_dir / "days" / f"{day.isoformat()}.json"

    @staticmethod
    def _entries_key(entries: list[DayEntry]) -> str:
        return _id(*(f"{e.time} {e.text}" for e in entries))

    def _seen(self, day: dt.date, brain) -> list[DayEntry]:
        """The entries the day's line is written from by ``brain``: all of them for a model at home, and for a
        cloud model only those that may leave home. A line is kept against these, so it's written again when
        they change (a category let out or kept home again), not only when the day does."""
        return self._entries(day, self.state.withheld_for(brain))

    def _saved_note(self, day: dt.date) -> dict | None:
        """What was kept for what the model sees now: {"note": line} or {"note": None} after a line that wasn't kept."""
        try:
            saved = json.loads(self._note_path(day).read_text())
        except (OSError, ValueError):
            return None
        return saved if saved.get("entries") == self._entries_key(self._seen(day, self.state.light_brain)) else None

    def written_note(self, day: dt.date) -> str | None:
        """June's own line for the day, if it has written one for what the model sees now."""
        saved = self._saved_note(day)
        return saved.get("note") if saved else None

    def needs_note(self, day: dt.date) -> bool:
        return (
            day not in self._writing
            and bool(self._entries(day))
            and self.state.light_brain is not None
            and self._saved_note(day) is None  # tried once per set of entries
        )

    async def write_note(self, day: dt.date, call=None, brain=None) -> str | None:
        """Ask the model for the day's line, check it, and keep it. None if it couldn't be had.

        ``brain`` is the model that will be asked (the brain for small jobs by default). ``call`` is how to ask
        (that model's ``call`` by default; the background worker passes its own, for the same ``brain``)."""
        brain = brain or self.state.light_brain  # one lookup: what is private is decided for the model that is sent to
        if not self._entries(day) or brain is None or day in self._writing:
            return None
        self._writing.add(day)
        try:
            return await self._write_note(day, call, brain)
        finally:
            self._writing.discard(day)

    async def _write_note(self, day: dt.date, call, brain) -> str | None:
        shown = self._seen(day, brain)  # a cloud model is shown only the entries that may leave home
        listing = "\n".join(f"- {e.time} {e.text}" for e in shown)
        prompt = [
            {"role": "system", "content": self.state.voice.system_prompt()},
            {
                "role": "user",
                "content": (
                    f"Write your line for the day page of {clock.weekday(day)}, {day:%B} {day.day}. "
                    "It's written, not texted: normal case, one sentence under 14 words, no list, no emoji, "
                    "no names of the days or dates. They read it, so call them \"you\". " + RULE + " Use only these entries:\n" + listing
                ),
            },
        ]
        try:
            answer = await (call or brain.call)(prompt) if shown else {}
        except Exception:  # the model is optional here: the plain line stays
            return None
        note = " ".join((answer.get("content") or "").split()).strip('"')
        if note and stays_personal(note):
            left_out()  # the day page gets no line rather than this one
            note = None
        if not note or len(note) > 140 or check(note):
            note = None  # not kept, and not asked for again until the day changes
        path = self._note_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"entries": self._entries_key(shown), "note": note}))
        return note


def _due(due: dt.date | None, today: dt.date) -> str:
    """" by Friday" this week, " by Dec 18" later, ", was due Dec 1" when it's late."""
    if due is None:
        return ""
    if due < today:
        return f", was due {due:%b %-d}"
    return f" by {due:%A}" if (due - today).days < 7 else f" by {due:%b %-d}"

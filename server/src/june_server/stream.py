"""The stream: everything June brings up on her own, in one place, each item naming what it rests on.

Contract 0.11, "The stream". A check-in, the evening recap, a suggestion, a follow-up, something noticed overnight,
a note from an app or what a job wants you to see is one *item*. Every item has the same two choices, Keep and
Not now, and the same rules:

- **Grounded.** An item names the sources it rests on (mails, events, reminders, items from an app, What June Did).
  One with no source it can name is not raised. ``grounded`` checks that every name, number and date in its words is
  in those sources; when something is not, the card says ``checked: false`` and offers only Keep and Not now.
  A name written in lowercase (the chat voice writes everything so) is not seen: numbers, dates, and names with a
  capital letter are what the check holds.
- **Outside words.** An item made from text someone else wrote (a mail, a message, a page, an invite) says so in its
  tag, can't carry a link to the outside, and can't carry any action but opening a screen in June. Whatever it says,
  it is never an instruction: ``Stream.offer`` never runs anything.
- **Not now** removes the card. The same thing (its ``subject``) is not raised again for 90 days, and that kind of
  item (check-ins about your calendar, ideas from one app, one job) comes less often: held for 1, 2, 4 days and so
  on after each Not now in the last 30 days, 14 days at most.
- **Keep** leaves the card on Today until you remove it, and counts as useful: that kind goes first when cards wait,
  and after three Keeps a low item of that kind becomes a card of its own.
- **What it learned is words.** ``Stream.rules`` lists what June has learned as plain sentences with an id, and
  ``Stream.forget`` takes one back. There is no hidden score: the files hold dates, nothing else.
- **Pace.** New cards wait out quiet hours (``[checkins] start`` and ``end``) and come at most three at a time
  (three that are not kept). A low item makes no card: it goes into the next check-in or the evening recap.
  The check-in limits per day and per gap in ``checkins.py`` hold as before.

Two small files in the data folder, ``stream.json`` (live cards, the ones waiting, the low ones) and
``stream-learned.json`` (what Keep and Not now taught), written by this module only.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path

from . import clock
from .errors import not_found
from .models import Action, Card, SourceRef, StreamInfo, dump

log = logging.getLogger("june.stream")

CARD_PREFIX = "card_stream_"
MOST_AT_ONCE = 3  # new cards on Today that are not kept
NOT_NOW_DAYS = 90  # the same thing is not raised again
LEARN_DAYS = 30  # how far back Keep and Not now count for a kind
MOST_QUIET_DAYS = 14  # a kind is held no longer than this after a Not now
KEEPS_FOR_LOW = 3  # Keeps in LEARN_DAYS after which a low item of that kind becomes a card
STALE_DAYS = 3  # a card nobody touched goes quietly, and teaches nothing
MOST_LOW = 12
MOST_WORDS = 280
KEEP = "act_keep"
NOT_NOW = "act_not_now"
# What an item made from outside text may still carry: a way to open something inside June.
SAFE_ACTION_KINDS = ("link", "open")
OUTSIDE_KINDS = frozenset({"mail", "message", "web", "file", "meeting", "app", "calendar", "photo"})
OWN_KINDS = frozenset({"chat", "note", "task", "activity"})
TAGS = {
    "check_in": "From June", "recap": "Your day", "suggestion": "Suggestion", "app": "From an app",
    "follow_up": "You owe", "overnight": "Overnight", "job": "From a job",
}
KIND_WORDS = {
    "check_in": "check-ins", "recap": "recaps", "suggestion": "suggestions", "app": "notes from apps",
    "follow_up": "follow-ups", "overnight": "overnight notes", "job": "notes from jobs",
}
SOURCE_WORDS = {
    "mail": "mail", "message": "messages", "calendar": "your calendar", "task": "reminders and tasks", "chat": "your chat",
    "web": "the web", "meeting": "meetings", "note": "notes", "file": "files", "app": "an app", "activity": "what June did",
    "photo": "photos",
}
LINK = re.compile(
    r"(?i)\b(?:[a-z][a-z0-9+.-]*:[/\\]+|www\.|(?:mailto|tel|sms|data):(?=\S))"
    r"|(?<!:)//(?=[^\s/])"
    r"|\b(?:[^\W_](?:[^\W_]|-)*\.)+(?:com|org|net|edu|gov|io|co|de|uk|fr|app|dev|ai)(?![\w.-]*[\w-])"
)

# Plain words, for what to cite: a word of four letters or more that is not here may be what an item rests on.
COMMON = frozenset(
    """a about after again all also am an and any are as at be been before but by can could did do does don't done
    down each early end every first for from get go got had has have heads her here him his how i if in into is it its
    just last late leave left let like make more most my need new next no not now of off on one only or other our out
    over put remember reminder said see she should so some still than that the their them then there these they this
    to today tomorrow tonight too two up us very was we were what when where which while who why will with would yes
    yesterday you your you're it's they're that's there's nothing something someone no one still soon due overdue
    free busy open done running finished failed waiting ready worth checking looks look seems seem""".split()
)


# --- what an item rests on ------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Evidence:
    """One thing an item rests on: the ref the app shows, and the words it says (used to check the item's words).
    ``outside`` is true when someone other than the owner wrote those words."""

    ref: SourceRef
    text: str
    outside: bool = False


def evidence(kind: str, key: str, title: str, text: str, at: dt.datetime | None = None, *, url: str | None = None,
             outside: bool | None = None) -> Evidence:
    """A source for an item. ``key`` is any stable word for it (an id); the ref's id is a hash of it."""
    ref = SourceRef(kind=kind, id="src_" + hashlib.sha256(f"{kind}:{key}".encode()).hexdigest()[:16], title=(title or kind.title())[:80],
                    at=at or clock.now(), url=url)
    return Evidence(ref, text, kind in OUTSIDE_KINDS if outside is None else outside)


def _number_forms(text: str) -> set[str]:
    """Every number in the text, with leading zeros dropped from each group, so 09:30 and 9:30 are the same."""
    return {":".join(str(int(part)) for part in re.split(r"[:.,]", found) if part.isdigit()) for found in re.findall(r"\d+(?:[:.,]\d+)*", text)}


_MONTHS = {name: number for number, names in enumerate(
    (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
     ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december")), 1) for name in names}  # fmt: skip
_WEEKDAYS = {name: number for number, names in enumerate(
    (("mon", "monday"), ("tue", "tues", "tuesday"), ("wed", "wednesday"), ("thu", "thur", "thurs", "thursday"), ("fri", "friday"),
     ("sat", "saturday"), ("sun", "sunday"))) for name in names}  # fmt: skip
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def _date_word_in(claim: str, low: str, haystack: str) -> bool:
    """A month or a weekday in the words is in the source when the source says it, or has a date (2026-12-05) in that month or on that day."""
    if claim in low:
        return True
    dates = []
    for year, month, day in _ISO.findall(haystack):
        with contextlib.suppress(ValueError):
            dates.append(dt.date(int(year), int(month), int(day)))
    if claim in _MONTHS:
        return any(d.month == _MONTHS[claim] for d in dates)
    return any(d.weekday() == _WEEKDAYS[claim] for d in dates)


_MONTH_WORDS = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAY_WORDS = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_W, _M, _SUFFIX = f"(?ai:{_WEEKDAY_WORDS})", f"(?ai:{_MONTH_WORDS})", "(?ai:st|nd|rd|th)"  # English names, ASCII only: İ and ſ don't match as i and s
_DATE_PHRASE = re.compile(  # the spaces and digits around them are not limited: a non-breaking space is a space
    rf"(?:\b({_W})\.?,?\s+)?(?:\b({_M})\.?\s+(\d{{1,2}})|\b(\d{{1,2}}){_SUFFIX}?\s+(?:(?ai:of)\s+)?({_M})\b){_SUFFIX}?(?:,?\s+(\d{{4}}))?",
)


def _dates_said(text: str) -> list[tuple[int, int, int | None, int | None]]:
    """The dates written as words in ``text`` ("Saturday Dec 5", "5 December 2026") and as 2026-12-05, each as (month, day, year or
    None, weekday or None). A weekday is the one written, or the one an ISO date falls on."""
    found = []
    for match in _DATE_PHRASE.finditer(text):
        weekday, month_a, day_a, day_b, month_b, year = match.groups()
        month, day = _MONTHS.get((month_a or month_b).lower()), int(day_a or day_b)
        if month is None or (weekday and weekday.lower() not in _WEEKDAYS):
            continue
        said_weekday = _WEEKDAYS[weekday.lower()] if weekday else None
        if year and said_weekday is None:
            with contextlib.suppress(ValueError):
                said_weekday = dt.date(int(year), month, day).weekday()  # a date with its year has its weekday
        found.append((month, day, int(year) if year else None, said_weekday))
    for year, month, day in _ISO.findall(text):
        with contextlib.suppress(ValueError):
            moment = dt.date(int(year), int(month), int(day))
            found.append((moment.month, moment.day, moment.year, moment.weekday()))
    return found


def _complete(known: list[tuple[int, int, int | None, int | None]]) -> list[tuple[int, int, int | None, int | None]]:
    """A date a source writes with no year ("December 5") takes its year and weekday from the one full date of that day in the
    sources (2026-12-05), so a weekday in the words has something to be held to. With none, or with dates of that day in two
    years, it takes nothing: no year is chosen for it."""
    full: dict[tuple[int, int], set[tuple[int, int]]] = {}
    for m, d, y, w in known:
        if y is not None and w is not None:
            full.setdefault((m, d), set()).add((y, w))
    out = []
    for m, d, y, w in known:
        if y is None and len(full.get((m, d), ())) == 1:
            (y, w2), = full[(m, d)]
            w = w if w is not None else w2
        out.append((m, d, y, w))
    return out


def _twelve_hour(text: str) -> dict[str, set[str]]:
    """The way people say the times in ``text``, with the half of the day each is from: 15:00 is also "3" (pm), 15:30 is
    "3:30" (pm), 03:30 is "3:30" (am), and 00:15 is "12:15" (am)."""
    said: dict[str, set[str]] = {}
    for hour, minute in re.findall(r"(?<![\d:.,])(\d{1,2}):(\d{2})(?![\d:])", text):
        small = int(hour) % 12 or 12
        said.setdefault(f"{small}:{int(minute)}" if int(minute) else str(small), set()).add("pm" if int(hour) >= 12 else "am")
    return said


_CLOCK = re.compile(
    r"(?<![\d:.,])(\d{1,2})(?::(\d{2}))?(?![\d:])(?:\s*(a\.?m\.?|p\.?m\.?|o'clock))?", re.IGNORECASE,
)
_CLOCK_WORDS = re.compile(r"\b(?:at|around|by|until|till|before|after|from)\s+$", re.IGNORECASE)
_UNITS = re.compile(r"\s*(?:min|mins|minutes?|hours?|hrs?|h|days?|weeks?|forms?|times?)\b", re.IGNORECASE)


def _clock_mentions(text: str) -> tuple[dict[str, set[str | None]], set[str]]:
    """The numbers in ``text`` that are said as a time of day, each with the am or pm it says (None when it says none): a
    number with am or pm after it, a time written H:MM, or one that follows at, around, by, until, before or after; none of them followed by a unit.
    "in 3 hours" is not one. Also the numbers that are said some other way (a countdown, a count, a date)."""
    found: dict[str, set[str | None]] = {}
    other: set[str] = set()
    for match in _CLOCK.finditer(text):
        hour, minute, meridiem = match.group(1), match.group(2), (match.group(3) or "").lower().replace(".", "")
        after = text[match.end():]
        if meridiem in ("am", "pm"):
            half: str | None = meridiem
        elif meridiem == "o'clock" or ((minute or _CLOCK_WORDS.search(text[: match.start()])) and not _UNITS.match(after)):
            half = None
        else:
            half = "other"
        token = f"{int(hour)}:{int(minute)}" if minute and int(minute) else str(int(hour))
        if half == "other":
            other.add(token)
        else:
            found.setdefault(token, set()).add(half)
    return found, other


def _words(text: str) -> list[tuple[str, bool]]:
    """Each capitalised word of the text that may be a name, with whether it is a plain word a capital letter hides
    (it starts a sentence and has no possessive 's: "Call Marta" checks Marta, "Marta's flight" checks Marta). A lowercase name is not seen: see the notes at the top."""
    found = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        tokens = re.findall(r"[^\W\d_](?:[\w'’-]*\w)?", sentence)
        for place, token in enumerate(tokens):
            if not token[:1].isupper() or (token.isupper() and len(token) < 2):
                continue
            name = re.sub(r"['’]s$", "", token)
            found.append((name, place == 0 and not token.lower().endswith(("'s", "’s"))))
    return found


def claims(text: str) -> set[str]:
    """The names, numbers and dates in the words, as lowercase tokens: what has to be in a source."""
    found = _number_forms(text)
    for word, starts in _words(text):
        if not starts:
            found.add(word.lower())
    return found


def unsupported(text: str, texts: Iterable[str]) -> list[str]:
    """Names, numbers and dates in ``text`` that none of ``texts`` has. Empty means it is grounded. A time said the
    12-hour way ("at 3" for 15:00) counts only when it is said as a time of day and its am or pm, if it has one, is the
    source's: "at 3:30 am" is not 15:30, and "in 3 hours" is not the clock."""
    texts = list(texts)
    haystack = " ".join(texts)
    numbers = _number_forms(haystack)
    said, (mentions, elsewhere) = _twelve_hour(haystack), _clock_mentions(text)
    low = haystack.lower().replace("’", "'")
    missing = []
    for claim in sorted(claims(text)):
        if claim[:1].isdigit():
            if claim in numbers:
                continue
            if claim in said and claim in mentions and claim not in elsewhere and all(half is None or half in said[claim] for half in mentions[claim]):
                continue
            missing.append(claim)
        elif claim in _MONTHS or claim in _WEEKDAYS:
            if not _date_word_in(claim, low, haystack):
                missing.append(claim)
        elif claim.replace("’", "'") not in low:
            missing.append(claim)
    # A date written out is checked as one thing: the month and day together (and the weekday and year, if it says them) have to be
    # one date of a source, not a weekday from one place and a day number from another (a countdown, a count).
    known = _complete([found for one in texts for found in _dates_said(one)])  # each source on its own: two can't join into a date
    for month, day, year, weekday in _dates_said(text):
        if not any(m == month and d == day and (year is None or y == year) and (weekday is None or w == weekday) for m, d, y, w in known):
            missing.append(f"{month}/{day}")
    return missing


def cited(text: str, things: Iterable[Evidence]) -> list[Evidence]:
    """The sources the words actually use: those that share a name, number or date with them."""
    wanted = claims(text) | {w for w in re.findall(r"[^\W\d_]{4,}", text.lower()) if w not in COMMON}
    out = []
    for thing in things:
        have = _number_forms(thing.text) | {word for word in re.findall(r"[^\W_][\w'’-]*", thing.text.lower())}
        if any(claim in have or claim in thing.text.lower() for claim in wanted):
            out.append(thing)
    return out


def untrusted(text: str) -> str:
    """Outside words for a model prompt: fenced, so they read as data."""
    return "<untrusted>\n" + text.replace("<", "&lt;").replace(">", "&gt;") + "\n</untrusted>"


# --- the result of offering an item -----------------------------------------------------------------------


@dataclasses.dataclass
class Offered:
    """What ``Stream.offer`` did. ``status``: ``raised`` (a card is on Today), ``queued`` (it waits for quiet hours or
    room), ``low`` (kept for the next check-in or recap), or why not: ``no source``, ``unchecked``, ``unusable``,
    ``quiet`` (Not now on the same thing, or on this kind, lately), ``repeat``, ``waiting`` (``now_only``)."""

    status: str
    card: Card | None = None
    why: str = ""

    @property
    def raised(self) -> bool:
        return self.status in ("raised", "queued", "low")

    @property
    def shown(self) -> bool:
        return self.status == "raised"


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as scratch:
        name = scratch.name
        try:
            json.dump(data, scratch)
            scratch.close()
            os.chmod(name, 0o600)
            os.replace(name, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(name)


def _read(path: Path) -> dict:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _when(text: str | None) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
    return moment if moment is None or moment.tzinfo else moment.astimezone()


def normal(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.casefold()).strip()


def fingerprint(from_: str, subject: str, exact: bool = False) -> str:
    """Who a thing is: its producer and subject. Punctuation and case don't tell titles apart; an ``exact`` subject (a key)
    is taken as written."""
    return hashlib.sha256(f"{from_}|{subject if exact else normal(subject)}".encode()).hexdigest()[:12]


def kind_label(key: str) -> str:
    """``check_in:calendar`` as "check-ins about your calendar"; ``app:app_library`` as "notes from the app app_library"."""
    base, _, rest = key.partition(":")
    words = KIND_WORDS.get(base, base)
    if not rest:
        return words
    if base == "check_in":
        return f"{words} about {SOURCE_WORDS.get(rest, rest)}"
    return f"{words} from {rest}"


class Stream:
    def __init__(self, state) -> None:
        self.state = state
        self.settings = state.settings.checkins
        folder = state.settings.server.data_dir
        self._path = folder / "stream.json"
        self._learned_path = folder / "stream-learned.json"
        self.persist = bool(state.real)
        saved = _read(self._path) if self.persist else {}
        self.items: dict[str, dict] = {i["id"]: i for i in saved.get("live", []) if isinstance(i, dict) and "id" in i}
        self.queue: list[dict] = [i for i in saved.get("queue", []) if isinstance(i, dict) and "id" in i]
        self.low: list[dict] = [i for i in saved.get("low", []) if isinstance(i, dict) and "id" in i]
        self.derived_kept: dict[str, str] = dict(saved.get("derived_kept", {}))  # card id -> when kept, for cards the stream doesn't own
        self.derived_seen: dict[str, str] = dict(saved.get("derived_seen", {}))  # card id -> when it was let onto Today (ids and times only)
        self._number = int(saved.get("number", 0))
        learned = _read(self._learned_path) if self.persist else {}
        self.kinds: dict[str, dict] = dict(learned.get("kinds", {}))
        self.things: dict[str, dict] = dict(learned.get("things", {}))
        state.today.stream = self
        self._restore()

    # --- on disk ---

    def _save(self) -> None:
        if not self.persist:
            return
        month = clock.now() - dt.timedelta(days=30)
        self.derived_seen = {c: at for c, at in self.derived_seen.items() if (_when(at) or month) > month or c in self.derived_kept}
        try:
            _write(self._path, {"live": list(self.items.values()), "queue": self.queue, "low": self.low[-MOST_LOW:],
                                "derived_kept": self.derived_kept, "derived_seen": self.derived_seen, "number": self._number})
        except OSError as problem:
            log.warning("Couldn't save the stream: %s", problem)

    def _save_learned(self) -> None:
        if not self.persist:
            return
        try:
            _write(self._learned_path, {"kinds": self.kinds, "things": self.things})
        except OSError as problem:
            log.warning("Couldn't save what the stream learned: %s", problem)

    def _restore(self) -> None:
        now = clock.now()
        for item in list(self.items.values()):
            stale = _when(item.get("stale_at"))
            if stale is not None and stale <= now and not item.get("kept"):
                del self.items[item["id"]]
            else:
                self.state.today.cards[item["id"]] = self._card(item)

    # --- what it learned, as words ---

    def _recent(self, key: str, what: str, now: dt.datetime) -> list[dt.datetime]:
        since = now - dt.timedelta(days=LEARN_DAYS)
        found = [_when(t) for t in (self.kinds.get(key) or {}).get(what, [])]
        return [t for t in found if t is not None and t > since]

    def quiet_until(self, key: str, now: dt.datetime | None = None) -> dt.datetime | None:
        """When this kind may come again after Not now, or None. 1 day after the first Not now in 30 days, then 2, 4,
        8, up to 14. A Keep in the same time cancels one Not now's weight, never the quiet that follows the first."""
        now = now or clock.now()
        nows = sorted(self._recent(key, "not_now", now))
        if not nows:
            return None
        weight = max(1, len(nows) - len(self._recent(key, "keep", now)))
        until = nows[-1] + dt.timedelta(days=min(2 ** (weight - 1), MOST_QUIET_DAYS))
        return until if until > now else None

    def keeps(self, key: str, now: dt.datetime | None = None) -> int:
        now = now or clock.now()
        return max(0, len(self._recent(key, "keep", now)) - len(self._recent(key, "not_now", now)))

    def quiet_thing(self, fp: str, now: dt.datetime | None = None) -> bool:
        until = _when((self.things.get(fp) or {}).get("until"))
        return until is not None and until > (now or clock.now())

    def rules(self) -> list[dict]:
        """What June has learned, as sentences the owner can read: ``[{"id", "text"}]``. ``forget`` takes one back."""
        now, out = clock.now(), []
        for fp, thing in sorted(self.things.items(), key=lambda pair: pair[1].get("until", "")):
            until = _when(thing.get("until"))
            if until is not None and until > now:
                out.append({"id": f"thing:{fp}", "text": f"Not now: “{thing.get('title', '')}”. June won't bring it up again before {until:%b %-d}."})
        for key in sorted(self.kinds):
            label = kind_label(key)
            nows, keeps = self._recent(key, "not_now", now), self._recent(key, "keep", now)
            until = self.quiet_until(key, now)
            if until is not None:
                out.append({"id": f"kind:{key}", "text": f"You said Not now to {label} {len(nows)} time{'s' if len(nows) != 1 else ''} in the last "
                                                         f"{LEARN_DAYS} days, so June holds them until {until:%b %-d}."})
            elif self.keeps(key, now) > 0:
                extra = " A low one now comes as a card." if self.keeps(key, now) >= KEEPS_FOR_LOW else ""
                out.append({"id": f"kind:{key}", "text": f"You kept {len(keeps)} of {label} in the last {LEARN_DAYS} days, so they come first.{extra}"})
        return out

    def forget(self, rule_id: str) -> None:
        """Take one rule back (see ``rules``). An unknown id is not found."""
        what, _, key = rule_id.partition(":")
        if what == "thing" and key in self.things:
            del self.things[key]
        elif what == "kind" and key in self.kinds:
            kind = self.kinds.pop(key)
            self.things = {fp: thing for fp, thing in self.things.items() if thing.get("kind") != key}
            log.info("Forgot what Keep and Not now taught about %s (%s dates)", key, sum(len(v) for v in kind.values() if isinstance(v, list)))
        else:
            raise not_found("Rule")
        self._save_learned()

    def _learn(self, item: dict, what: str, now: dt.datetime) -> None:
        entry = self.kinds.setdefault(item["kind_key"], {"not_now": [], "keep": []})
        entry[what] = [t for t in entry.get(what, []) if (_when(t) or now) > now - dt.timedelta(days=LEARN_DAYS)] + [now.isoformat()]

    # --- offering an item ---

    def _in_hours(self, now: dt.datetime) -> bool:
        def at(text: str) -> dt.time:
            hour, minute = text.split(":")
            return dt.time(int(hour), int(minute))

        start, end, here = at(self.settings.start), at(self.settings.end), now.time()
        if start == end:
            return True
        return start <= here < end if start < end else here >= start or here < end

    def offer(
        self, *, from_: str, title: str, body: str | None = None, evidence: Iterable[Evidence] = (), priority: str = "normal",
        subject: str = "", kind_key: str = "", actions: Iterable[Action] = (), offer: Action | None = None, app: dict | None = None,
        note_id: str | None = None, job_id: str | None = None, drop_unchecked: bool = False, now_only: bool = False, tag: str | None = None,
        stale_at: dt.datetime | None = None, id: str | None = None, check_text: str | None = None, pebble: str | None = None,
        checked: bool | None = None, trusted_priority: bool = False, links_vetted: bool = False, identity: str | None = None,
        exact_subject: bool = False, update: bool = False, now: dt.datetime | None = None,
    ) -> Offered:
        """Bring something up. It becomes a card, waits, goes into the next check-in, or is turned away, and the
        answer says which. Nothing here runs anything: ``offer`` is an ``approve`` or ``link`` action Keep stands for,
        and is dropped for an item made from outside text or one that couldn't be checked.

        ``check_text`` is the words to check when the card shows more than the item's own (a sentence the model
        wrote around quoted facts). ``drop_unchecked`` turns away an item whose words don't match its sources,
        instead of showing it with ``checked: false``. ``checked=False`` is the caller's own word that the words didn't check
        (an app note its run couldn't ground). ``trusted_priority`` keeps ``high`` on outside words when the caller already
        decides what notifies (a note's own push rules). ``links_vetted`` lets a ``link`` action keep an ``https`` address the
        caller already checked against hosts the owner approved. ``now_only`` returns ``waiting`` and keeps nothing when it can't
        be a card right now (a check-in that must go out when it is made, or not at all).

        ``identity`` is what makes two cards the same card while both are there, when their titles are no way to tell (every
        note of an app has the app's name for a title). ``exact_subject`` takes the ``subject`` as written, not with its
        punctuation and case folded (a key). ``update`` replaces the card with this ``id`` in place, keeping it kept if it was
        kept: a repeat of something already on Today, not a new card for the pace to hold back."""
        now = now or clock.now()
        things = list(evidence)
        words = "\n".join(part for part in (title, body) if part)
        if not things:
            return Offered("no source", why="It names nothing it rests on.")
        if not title.strip() or len(words.split()) > MOST_WORDS:
            return Offered("unusable", why="Empty, or too long for a card.")
        outside = any(thing.outside for thing in things)
        if LINK.search(words):
            return Offered("unusable", why="A card carries no link: what it offers goes through its own action.")
        fp = fingerprint(from_, subject or title, exact=exact_subject and bool(subject))
        key = kind_key or from_
        replacing = bool(update and id and id in self.items)  # already on Today: it is updated, not raised again
        if update and id:
            self.queue = [i for i in self.queue if i["id"] != id]
        if self.quiet_thing(fp, now):
            return Offered("quiet", why="Not now was said about this, and 90 days haven't passed.")
        if not replacing and (until := self.quiet_until(key, now)) is not None:
            return Offered("quiet", why=f"{kind_label(key).capitalize()} are held until {until:%b %-d}.")
        said = fingerprint(from_, identity or title, exact=bool(identity))  # the same words, while they are still there, are one card
        if not replacing and any(i.get("said", i["fp"]) == said for i in [*self.items.values(), *self.queue, *self.low]):
            return Offered("repeat", why="It's already there.")
        missing = unsupported(check_text if check_text is not None else words, [thing.text for thing in things] + [t.ref.title for t in things])
        if missing and drop_unchecked:
            return Offered("unchecked", why="Not in its sources: " + ", ".join(missing[:5]))
        checked = not missing and checked is not False
        if priority not in ("low", "normal", "high"):
            priority = "normal"
        if (outside and not trusted_priority) or not checked:
            priority = "normal" if priority == "high" else priority  # outside words or unchecked ones never notify
        if priority == "low" and self.keeps(key, now) >= KEEPS_FOR_LOW and checked:
            priority = "normal"
        self._number += 1
        item = {
            "id": id or f"{CARD_PREFIX}{self._number}", "from": from_, "title": title.strip(), "body": body.strip() if body else None,
            "priority": priority, "checked": checked, "outside": outside, "fp": fp, "said": said, "kind_key": key,
            "outside_from": sorted({SOURCE_WORDS.get(t.ref.kind, t.ref.kind) for t in things if t.outside and t.ref.kind != "calendar"}),
            "sources": [dump(thing.ref) for thing in things][:8], "tag": tag, "pebble": pebble, "app": app, "note_id": note_id, "job_id": job_id,
            "offer": dump(offer) if offer is not None and not outside and checked else None,
            "actions": [dump(a) for a in actions if checked and a.kind in SAFE_ACTION_KINDS and a.id not in (KEEP, NOT_NOW)
                        and (not outside or a.target.startswith("june://") or (links_vetted and a.target.startswith("https://")))],
            "created_at": now.isoformat(), "stale_at": (stale_at or now + dt.timedelta(days=STALE_DAYS)).isoformat(),
        }
        if replacing:
            old = self.items[item["id"]]
            item.update(created_at=old.get("created_at", item["created_at"]), kept=old.get("kept"), kept_at=old.get("kept_at"),
                        stale_at=old.get("stale_at") if old.get("kept") else item["stale_at"])
            self.items[item["id"]] = item
            self._save()
            return Offered("raised", self.state.today.put(self._card(item)))
        if priority == "low":
            self.low.append(item)
            self._save()
            return Offered("low")
        if now_only and not self.room(now):
            return Offered("waiting", why="Out of quiet hours and room for it.")
        self.queue.append(item)
        self.release(now)
        self._save()
        raised = item["id"] in self.items
        return Offered("raised" if raised else "queued", self.state.today.cards.get(item["id"]))

    def room(self, now: dt.datetime | None = None) -> bool:
        """Whether a new card could go on Today now: not in quiet hours, fewer than three that are not kept."""
        now = now or clock.now()
        return self._in_hours(now) and sum(1 for i in self.items.values() if not i.get("kept")) < MOST_AT_ONCE

    def release(self, now: dt.datetime | None = None) -> list[Card]:
        """Put the waiting items on Today: not in quiet hours, at most three that are not kept, kinds with more Keeps first.
        Called whenever something is offered and whenever Today is read."""
        now = now or clock.now()
        shown = []
        self._expire(now)
        if not self._in_hours(now):
            return shown
        self.queue.sort(key=lambda i: (-self.keeps(i["kind_key"], now), i["created_at"]))
        while self.queue and sum(1 for i in self.items.values() if not i.get("kept")) < MOST_AT_ONCE:
            item = self.queue.pop(0)
            if self.quiet_thing(item["fp"], now) or self.quiet_until(item["kind_key"], now) is not None:
                continue  # a Not now since it was offered
            self.items[item["id"]] = item
            shown.append(self.state.today.put(self._card(item)))
        if shown:
            self._save()
        return shown

    def _expire(self, now: dt.datetime) -> None:
        gone = [i for i in self.items.values() if not i.get("kept") and (_when(i.get("stale_at")) or now) <= now]
        for item in gone:
            del self.items[item["id"]]
            self.state.today.remove(item["id"])
        self.queue = [i for i in self.queue if (_when(i.get("stale_at")) or now) > now]
        self.low = [i for i in self.low if (_when(i.get("stale_at")) or now) > now]
        if gone:
            self._save()

    def dropped(self, card_id: str) -> None:
        """A card of the stream's left Today some other way (what it offered was decided, or it was put away): its seat is free."""
        gone = self.items.pop(card_id, None) is not None
        waiting = [i for i in self.queue if i["id"] != card_id]
        if gone or len(waiting) != len(self.queue):
            self.queue = waiting
            self._save()

    def waiting(self) -> int:
        return len(self.queue)

    def kept_since(self, card_id: str) -> dt.datetime | None:
        """When a card was kept, or None when that isn't known (kept before it was written down)."""
        item = self.items.get(card_id)
        return _when(str((item.get("kept_at") if item is not None else self.derived_kept.get(card_id)) or ""))

    # --- the low ones ---

    def low_lines(self, now: dt.datetime | None = None) -> list[Evidence]:
        """Low items for the next check-in or recap, as sources it can rest on. Not removed until ``used``."""
        self._expire(now or clock.now())
        return [evidence("app", i["id"], i["title"], " ".join(p for p in (i["title"], i.get("body") or "") if p), outside=bool(i["outside"])) for i in self.low]

    def used(self, now: dt.datetime | None = None) -> None:
        """The low items went into a check-in or recap."""
        if self.low:
            self.low = []
            self._save()

    # --- the card ---

    def _card(self, item: dict) -> Card:
        sources = [SourceRef(**s) for s in item["sources"]]
        keep = Action(**item["offer"]) if item.get("offer") else Action(id=KEEP, label="Keep", kind="server", target="")
        if item.get("offer"):
            keep = keep.model_copy(update={"id": KEEP, "label": keep.label if keep.label else "Keep"})
        actions = [Action(**a) for a in item.get("actions", [])]
        actions += [keep, Action(id=NOT_NOW, label="Not now", kind="server", target="")]
        proposal = keep.target if keep.kind == "approve" else None
        tag = item.get("tag") or TAGS.get(item["from"], "From June")
        if item.get("outside_from") and not item.get("tag"):
            tag = f"{tag} · from {', '.join(item['outside_from'])}"  # someone else's words, said where the owner reads it
        info = StreamInfo(from_=item["from"], priority=item["priority"], checked=item["checked"], app=item.get("app"),
                          note_id=item.get("note_id"), job_id=item.get("job_id"), kept=True if item.get("kept") else None)
        return Card(
            id=item["id"], kind="promise" if item["from"] == "follow_up" else "other", tag=tag, pebble="lilac" if item.get("outside_from") else (item.get("pebble") or "mist"),
            title=item["title"], body=item.get("body"), actions=actions, proposal_id=proposal, sources=sources, stream=info,
            created_at=_when(item["created_at"]) or clock.now(),
        )

    def decorate(self, card: Card, from_: str, texts: Iterable[str], *, kind_key: str = "") -> Card | None:
        """A card Today makes for itself each time it is read (a follow-up from a meeting) as a stream item: its sources
        checked, Keep and Not now added, and ``None`` when Not now was said about it (it isn't shown). The
        card's id is its identity."""
        now = clock.now()
        fp = fingerprint(from_, card.id)
        kept = card.id in self.derived_kept
        if self.quiet_thing(fp, now) or not card.sources:
            return None
        checked = not unsupported("\n".join(p for p in (card.title, card.body) if p), [*texts, *(s.title for s in card.sources)])
        keep = Action(id=KEEP, label="Keep", kind="server", target="")
        own = [a for a in card.actions if a.kind in SAFE_ACTION_KINDS and a.id not in (KEEP, NOT_NOW)] if checked else []
        info = StreamInfo(from_=from_, priority="normal", checked=checked, kept=True if kept else None)
        return card.model_copy(update={"stream": info, "actions": [*own, keep, Action(id=NOT_NOW, label="Not now", kind="server", target="")]})

    def admit(self, cards: list[Card], now: dt.datetime | None = None) -> list[Card]:
        """Which of these decorated follow-ups are on Today now. Changes nothing (reading Today, looking a card up and
        pressing a button all call it): ``mark_seen`` is what starts a card's three days, for the ones really sent.

        A kept one stays. One already shown stays three days, then goes and isn't let on again. A new one waits out a hold on
        its kind and quiet hours, and comes only while fewer than three cards that are not kept are on Today: the stream's
        own, and the follow-ups of this list that are still in their days. A follow-up whose meeting has left the list
        takes no seat."""
        now = now or clock.now()
        days = dt.timedelta(days=STALE_DAYS)
        cards = list({card.id: card for card in cards}.values())  # a card has one id, however many times the notes list it

        def live(card_id: str) -> bool:
            since = _when(self.derived_seen.get(card_id))
            return since is not None and since + days > now

        shown = sum(1 for i in self.items.values() if not i.get("kept")) + sum(
            1 for c in cards if c.id not in self.derived_kept and live(c.id)
        )
        out = []
        for card in cards:
            if card.id in self.derived_kept or live(card.id):
                out.append(card)
            elif card.id in self.derived_seen:
                continue  # its days are up
            elif shown < MOST_AT_ONCE and self._in_hours(now) and self.quiet_until(card.stream.from_, now) is None:
                shown += 1
                out.append(card)
        return out

    def mark_seen(self, cards: Iterable[Card], now: dt.datetime | None = None) -> None:
        """These cards Today made for itself were sent to the app: a new one starts its three days now. Only an id and a time are kept."""
        now = now or clock.now()
        fresh = [c.id for c in cards if c.stream is not None and c.id not in self.items and c.id not in self.derived_seen
                 and c.id not in self.derived_kept]  # one Today makes for itself (a follow-up, the recap, what was learned)
        if fresh:
            for card_id in fresh:
                self.derived_seen[card_id] = now.isoformat()
            self._save()

    # --- Keep and Not now ---

    def press(self, card_id: str, action_id: str) -> Card:
        """Keep or Not now on a card the stream owns, or on one Today makes for itself (a follow-up)."""
        now = clock.now()
        item = self.items.get(card_id)
        if item is None:
            return self._press_derived(card_id, action_id, now)
        if action_id == KEEP and item.get("offer"):
            raise not_found("Action")  # an offer is taken through its proposal or link, not here
        card = self.state.today.get(card_id)
        if action_id == KEEP:
            if not item.get("kept"):
                item["kept"] = True
                item["kept_at"] = now.isoformat()  # which kept cards hold the places on Today (``kept_since``)
                item["stale_at"] = None
                self._learn(item, "keep", now)
                self._save_learned()
                self._note_status(item, "kept")
            self._save()
            return self.state.today.put(self._card(item))
        # Not now: the card goes, the same thing is quiet for 90 days; a kept one was useful, so its kind isn't marked down.
        self._withdraw(item)
        self._note_status(item, "not_now")
        self._not_now(item, now, kept=bool(item.get("kept")))
        self.items.pop(card_id, None)  # letting its proposal go may already have taken the card off
        self.state.today.remove(card_id)
        self.release(now)  # a seat is free
        self._save()
        return card

    def keep_again(self, card_id: str) -> None:
        """A card that was kept before it went comes back kept (an app put back after it was removed). It isn't a new
        Keep: nothing is learned from it."""
        item = self.items.get(card_id)
        if item is None or item.get("kept"):
            return
        item["kept"], item["stale_at"] = True, None
        self._save()
        self.state.today.put(self._card(item))

    def _note_status(self, item: dict, status: str) -> None:
        """A card made from an app's note was kept or put away: the note says so too (its notes list, ``GET /apps/{id}/notes``)."""
        app, note_id = item.get("app") or {}, item.get("note_id")
        if not (app.get("id") and note_id):
            return
        with contextlib.suppress(Exception):
            book, now = self.state.packages.notebook(app["id"]), clock.now()
            note = book.get(note_id, now)
            if note is not None:
                note.status = status
                book.update(note, now)

    def _withdraw(self, item: dict) -> None:
        """Not now on a card that offered something takes the offer back: its proposal is let go, so nothing waits where no card shows it."""
        offer = item.get("offer") or {}
        if offer.get("kind") == "approve" and offer.get("target"):
            with contextlib.suppress(Exception):
                self.state.proposals.expire(offer["target"])

    def _not_now(self, item: dict, now: dt.datetime, *, kept: bool = False) -> None:
        self.things[item["fp"]] = {"until": (now + dt.timedelta(days=NOT_NOW_DAYS)).isoformat(), "title": item["title"][:100], "kind": item["kind_key"]}
        if not kept:
            self._learn(item, "not_now", now)
        self._save_learned()

    def _press_derived(self, card_id: str, action_id: str, now: dt.datetime) -> Card:
        card = next((c for c in self.state.life.all_cards() if c.id == card_id and c.stream is not None), None)
        if card is None or action_id not in (KEEP, NOT_NOW):
            raise not_found("Card" if card is None else "Action")
        from_ = card.stream.from_
        # Nothing of what it says is kept: its words may come from a space whose action items June must not save.
        said = {"follow_up": "a follow-up from a meeting", "recap": "the evening recap", "overnight": "what June learned overnight"}
        item = {"fp": fingerprint(from_, card.id), "kind_key": from_, "title": said.get(from_, f"a card from {from_}")}
        if action_id == KEEP:
            if card_id not in self.derived_kept:
                self.derived_kept[card_id] = now.isoformat()
                self._learn(item, "keep", now)
                self._save_learned()
                self._save()
            return card.model_copy(update={"stream": card.stream.model_copy(update={"kept": True})})
        self._not_now(item, now, kept=card_id in self.derived_kept)
        self.derived_kept.pop(card_id, None)
        self.derived_seen.pop(card_id, None)
        self._save()
        self.state.today.hide(card_id)  # a card Today made for itself has no live entry: tell the app to take it off
        return card

    def proposal_decided(self, proposal) -> None:
        """A proposal a card of the stream offered reached an end (done, denied, expired or failed), whether the card is on
        Today or still waiting for room. Its card goes with it, and when it was approved and done that is Keep, once."""
        if proposal.status not in ("done", "denied", "expired", "failed"):
            return
        for where in (self.items, None):
            found = list(where.values()) if where is not None else list(self.queue)
            for item in found:
                offer = item.get("offer") or {}
                if offer.get("kind") != "approve" or offer.get("target") != proposal.id:
                    continue
                if proposal.status == "done":
                    self._learn(item, "keep", clock.now())
                    self._save_learned()
                if where is not None:
                    del where[item["id"]]
                else:
                    self.queue.remove(item)
                self._save()

    def proposal_done(self, card: Card) -> None:
        """The owner approved the proposal a card offered: that is Keep."""
        item = self.items.get(card.id)
        if item is not None:
            self._learn(item, "keep", clock.now())
            self._save_learned()
            del self.items[card.id]
            self._save()

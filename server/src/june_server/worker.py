"""June keeps working while nobody is using her model.

The model on the GPU box costs only electricity, so time when nobody is talking to it is wasted
time. A background loop, started with the server, uses that time. Its jobs, highest priority first:

1. **import**: turn newly imported items (photos, places, reminders, and whatever importers
   ``queue``) into wiki facts and links;
2. **day**: write June's line for today's day page (and tomorrow's and yesterday's) before you open the app;
3. **tidy**: merge duplicate pages, fill empty summaries, make pages for people and places that are
   mentioned but have none, and ask one profile question when it would really help;
4. **ahead**: look at tomorrow, what to prepare and what's still open, and leave notes for check-ins;
5. **tasks**: start Desk tasks again that failed only because the model was down;
6. **apps**: when she sees a use for an app (Money is here and there's no budget yet), make it and offer it as a
   suggestion you can keep or deny. It asks no model, and nothing goes to Claude (``app_suggestions.py``).

Each job takes one step at a time (one model call), and the loop starts again from the top after
every step, so new work always goes before older work.

**Chat first.** A chat turn, a call, a check-in or a Desk task that is working goes before all of this:

- background work pauses before its next step, and waits a few seconds after the last one ends;
- a background call already under way on the local model is cut off, so LM Studio is free at once
  (the answer is read as a stream, and closing the stream stops the model);
- there is never more than one background call at a time.

**Kind to the GPU box.** The speed of each background call is tracked. When calls get much slower
(a laptop with its lid closed gets hot) or fail, the gaps between steps grow, and after that the
worker pauses for an hour with one line in the log. ``[worker] quiet_hours = "23:00-07:00"`` keeps
it still at night.

**Only at home, by default.** On a Claude brain (``where == "cloud"``) the worker only runs inside
``[worker] cloud_daily_tokens`` a day, and every job says which privacy categories its prompt draws
on: anything in your never-send list stays home (see ``Worker._ask``).

What June learned this way shows in Learned, one entry a day per kind, each with an undo. Facts made
from an item are kept with it in the importer's books, so sending the item again, or forgetting its
source, takes them out.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import functools
import hashlib
import inspect
import json
import logging
import re
import secrets
import statistics
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

from . import clock
from .brain import WRITE_YOU, ModelError, describe, looks_broken, recall, scheduled, tidy, you_in_notes
from .activity import Undo
from .errors import ApiError
from .importer import CALENDAR_PAGE, REMINDERS_PAGE, _LOOKS_LIKE_A_NAME, _local, _source_id, clean, clean_fact
from .life import _event_line, _hhmm
from .memory.categories import about
from .memory.personal import RULE, left_out, stays_personal
from .memory.pagefile import Page, Source as PageSource
from .memory.review import held
from .memory.store import ChangedSince, NoSuchPage, OwnersWord, StaysPersonal, UndoConflict, WikiError, least_trusted
from .models import Change, Question

log = logging.getLogger("june.worker")

# --- timing (seconds): instances copy these, so a test can change them before it builds the server ---

FIRST_AFTER = 45.0  # after the server starts, so startup is quiet
GAPS = (5.0, 30.0, 120.0, 600.0)  # between steps: healthy, then each step of backing off
PAUSE = 3600.0  # after the last step of backing off
IDLE_GAP = 60.0  # before looking for work again when there was none
POLL = 1.0  # before looking again when chat is busy
CALM = 4.0  # quiet after chat, a call or a Desk task ends, before work starts again
CALL_LIMIT = 240.0  # one background call that takes longer than this has failed
NOTE_EVERY = 20 * 60.0  # least time between two tries at one day's line
AHEAD_EVERY = 45 * 60.0  # least time between two looks ahead
APPS_EVERY = 10 * 60.0  # least time between two looks for a use for an app

# --- sizes ---

MAX_TOKENS = 2000  # the most a background answer may write, thinking included
BATCH = 6  # items per call
BATCH_OF = {"photos": 40, "location": 40}  # photos and visits are read in groups, so more at a time
MOST_QUEUED = 3000  # per source; the oldest go first
MOST_FACTS = 12  # a call's answer is read up to this many facts
MOST_LINKS = 8
MOST_SEEN = 20000  # items read, with what they said, so unchanged ones aren't read again
MOST_MEMBERS = 200  # photos of one group kept with its fact
MOST_TRIED = 20000  # what it already looked at, so it doesn't ask twice; about 1 MB at most
MOST_TASKS_KEPT = 40
RETRY_WITHIN = dt.timedelta(hours=24)
QUESTION_EVERY = dt.timedelta(days=3)
SLOW_BELOW = 0.4  # a call this much slower than usual counts as slow
SLOW_IN_A_ROW = 3
USUAL_AFTER = 5  # calls before "slower than usual" means anything

# What the importer's own rules cover, or the worker can't read: never queued.
SKIP_SOURCES = {"contacts", "calendar", "health"}
LABELS = {
    "reminders": "your reminders",
    "photos": "your photos",
    "location": "your places",
    "mail": "your mail",
    "messages": "your messages",
    "notes": "your notes",
}
# The kind of source a fact made from an item of each source has.
FACT_KIND = {"reminders": "task", "photos": "photo", "location": "note", "mail": "mail", "messages": "message", "notes": "note"}
# The privacy category each wiki source kind belongs to, for what may go to a cloud model.
SOURCE_CATEGORY = {
    "mail": "mail",
    "calendar": "calendar",
    "note": "notes",
    "photo": "photos",
    "message": "messages",
    "task": "reminders",
    "meeting": "meetings",  # a meeting June recorded or one from a notes service: never_send ``meetings`` (issue 763)
}
ANSWERS = {"Family": "Family.", "Friend": "A friend.", "Coworker": "A coworker."}  # as a summary
ANSWER_FACTS = {"Family": "Is family", "Friend": "Is a friend", "Coworker": "Is a coworker"}  # as a fact, when the summary is yours
ASK_CHOICES = ["Family", "Friend", "Coworker", "Someone else"]
MERGE_CHOICES = ["Yes, the same person", "No, someone else"]

MODEL_DOWN = "couldn't reach the model on the GPU box, so this stopped"


def _when(moment: dt.datetime, now: dt.datetime) -> str:
    """A message's time as a model reads it next to the others: the hour for today's, the weekday and hour for an older one."""
    local = moment.astimezone(now.tzinfo)
    return _hhmm(local) if local.date() == now.date() else f"{clock.weekday(local.date())[:3]} {_hhmm(local)}"


class Paused(Exception):
    """Not now. ``why`` says why: busy, quiet hours, backing off, paused, budget, withheld."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


# --- small pure helpers (tested on their own) ---


def tokens_of(*texts: str) -> int:
    """A rough count of the tokens in some text: four characters each."""
    return max(1, sum(len(text) for text in texts) // 4)


def parse_json(text: str) -> dict | None:
    """The JSON object in a model's answer, which may come in a code fence or with words around it."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


_NUMBER = re.compile(r"\d+(?:[:.,/-]\d+)*")
_WORD = re.compile(r"[\w'’-]+")


def grounded(fact: str, source_text: str, names: Iterable[str] = ()) -> bool:
    """A fact says only what its source says: each number in it, and each capitalized word after
    the first, is in the source text or in the name of a page. It's what keeps a model from adding
    a name or a time of its own."""
    have = source_text.casefold()
    known = " ".join(names).casefold()
    if any(number not in have for number in _NUMBER.findall(fact)):
        return False
    for word in _WORD.findall(fact)[1:]:
        if len(word) > 1 and word[0].isupper() and word.casefold() not in have and word.casefold() not in known:
            return False
    return True


def title_words(title: str) -> list[str]:
    """The words of a name, in any script: letters, digits and the marks that belong to them (vowel signs, accents),
    case ignored. Accents are kept (José is not Jose, समीर is not समर): two people may differ only by them."""
    words: list[str] = []
    word: list[str] = []
    for char in unicodedata.normalize("NFC", title).casefold():
        if char.isalnum() or unicodedata.category(char).startswith("M"):
            word.append(char)
        elif word:
            words.append("".join(word))
            word = []
    if word:
        words.append("".join(word))
    return words[1:] if len(words) > 1 and words[0] in ("the", "a", "an") else words


def visible(page: Page) -> list:
    """The facts a night job may read: not those waiting in the owner's review list (``memory/review.py``)."""
    return [fact for fact in page.facts if not held(fact)]


def seen_as(page: Page) -> str:
    """What a night job read of a page, for its attempt key: the ids of the facts it may read. A fact the owner keeps,
    adds or takes out changes it, so the job looks again, even when the count comes back to what it was."""
    return hashlib.sha256(",".join(sorted(fact.id for fact in visible(page))).encode()).hexdigest()[:12]


def shown_facts(page: Page, most: int = 12) -> list:
    """The facts a night job puts in front of its model, newest first."""
    return sorted(visible(page), key=lambda fact: fact.date, reverse=True)[:most]


def review_digest(*pages: Page) -> str:
    """A fingerprint of what pages say: names, summaries and facts, without fact ids (a sync that rewrites
    a fact gives it a new id and says the same). A decision about pages is for these words only."""
    body = [
        [
            page.kind,
            page.title,
            sorted(page.aliases),
            page.summary,
            page.summary_by,
            [(fact.date.isoformat(), fact.text, fact.set_by, fact.source.id if fact.source else None) for fact in visible(page)],
        ]
        for page in pages
    ]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False).encode()).hexdigest()[:16]


def verdict(answer: str) -> str | None:
    """``same`` or ``different`` if that, and only that, is the answer (case and punctuation aside).
    Anything else, such as "Not the same", is no verdict, and never counts as a yes."""
    word = re.sub(r"[\W_]+", " ", answer.casefold()).strip()
    return word if word in ("same", "different") else None


def has_yours(page: Page) -> bool:
    """Whether the page holds your words: a fact you set, or a summary you wrote."""
    return (bool(page.summary) and page.summary_by == "you") or any(fact.set_by == "you" for fact in page.facts)


def merge_candidates(pages: Iterable[Page]) -> list[tuple[str, Page, Page]]:
    """Pairs of pages that may be about one thing: ``(close | maybe, keep, drop)``, closest first.

    ``close``: the same kind of page with the same name once case, spaces, punctuation and a leading
    "the" are ignored ("Mac mini" and "the mac-mini"). ``maybe``: all the words of one name are in
    the other's ("Robin" and "Robin Vale"), when there is only one page it could be. Neither is merged
    on its own: a model is asked, and only a clear yes merges them.
    """
    skip = {CALENDAR_PAGE.casefold(), REMINDERS_PAGE.casefold()}
    by_kind: dict[str, list[Page]] = {}
    for page in pages:
        if page.title.casefold() not in skip and title_words(page.title):
            by_kind.setdefault(page.kind, []).append(page)
    sure: list[tuple[str, Page, Page]] = []
    maybe: list[tuple[str, Page, Page]] = []
    for group in by_kind.values():
        same: dict[str, list[Page]] = {}
        for page in group:
            same.setdefault("".join(title_words(page.title)), []).append(page)
        for twins in same.values():
            twins.sort(key=lambda page: (-len(page.facts), page.created, page.title))
            sure += [("close", twins[0], other) for other in twins[1:]]
        words = {page.id: set(title_words(page.title)) for page in group}
        where: dict[str, list[Page]] = {}
        for page in group:
            for word in words[page.id]:
                where.setdefault(word, []).append(page)
        for small in group:
            own = words[small.id]
            if sum(len(word) for word in own) < 3:
                continue
            rarest = min(own, key=lambda word: len(where[word]))
            bigger = [page for page in where[rarest] if page.id != small.id and own < words[page.id]]
            if len(bigger) == 1:
                maybe.append(("maybe", bigger[0], small))
    return sure + maybe


def fact_category(source: PageSource | None) -> str | None:
    """The privacy category a fact belongs to by where it came from, or None for June's own words."""
    if source is None:
        return None
    if source.kind == "note" and source.title.startswith("Location at"):
        return "location"
    return SOURCE_CATEGORY.get(source.kind)


def categories_of(page: Page) -> set[str]:
    return {category for fact in page.facts if (category := fact_category(fact.source))} | {
        category for fact in page.facts for category in about(fact)
    }


# What a Desk task's steps say when they only looked (see `State._use_tool` and `_browse`).
READ_ONLY_STEPS = ("looked up ", "looked in ", "followed ", "read ", "ran ", "opened ", "scrolled ", "went back", "searched on ")


def safe_to_repeat(events: Iterable[tuple[str, dict]]) -> bool:
    """Whether a Desk task that stopped can be started again from the top without doing anything twice:
    nothing asked for approval or changed a file, and every step it took only looked at something.
    A step it doesn't know (saving a fact or a skill, a click, typing) counts as a change."""
    for name, data in events:
        if name in ("approval", "change"):
            return False
        if name == "step" and not str(data.get("summary", "")).startswith(READ_ONLY_STEPS):
            return False
    return True


def in_window(window: str, moment: dt.time) -> bool:
    """Whether a time of day is inside ``"23:00-07:00"``. An empty or one-point window is never."""
    if not window:
        return False
    first, last = (dt.time(*map(int, part.split(":"))) for part in window.split("-"))
    if first == last:
        return False
    return first <= moment < last if first < last else moment >= first or moment < last


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def names_list(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return f"{', '.join(names[:2])} and {plural(len(names) - 2, 'more')}"


# --- how the model is doing ---


class Pace:
    """How the model is doing, from how fast its background answers come.

    A call is slow when it's much slower than usual (the median of the last good ones), counted per
    token. Three slow calls in a row, or any failed call, back off one step: longer gaps, 30 s, 2 min,
    10 min, and then a pause of an hour. A good call steps back down. After a pause the baseline starts again.
    """

    def __init__(self, gaps: tuple[float, ...] = GAPS, pause: float = PAUSE) -> None:
        self.gaps, self.pause = gaps, pause
        self.rates: deque[float] = deque(maxlen=30)
        self.slow = 0
        self.level = 0
        self.until = 0.0
        self.note = ""  # what the last step of backing off was for

    @property
    def paused(self) -> bool:
        return self.level >= len(self.gaps)

    def gap(self) -> float:
        """Between two steps of work."""
        return self.gaps[min(self.level, len(self.gaps) - 1)]

    def wait(self, now: float) -> float:
        """Seconds left of a backing off."""
        return max(0.0, self.until - now)

    def good(self, seconds: float, size: int, now: float) -> None:
        rate = size / max(seconds, 0.05)
        usual = statistics.median(self.rates) if len(self.rates) >= USUAL_AFTER else None
        if usual is not None and rate < usual * SLOW_BELOW:
            self.slow += 1
            if self.slow >= SLOW_IN_A_ROW:
                self.slow = 0
                self._step_up(now, "slow")
            return
        self.slow = 0
        self.rates.append(rate)
        self.level = max(0, self.level - 1)

    def bad(self, now: float) -> None:
        self.slow = 0
        self._step_up(now, "not answering")

    def _step_up(self, now: float, why: str) -> None:
        self.level = min(self.level + 1, len(self.gaps))
        self.note = why
        if self.paused:
            self.until = now + self.pause
            self.rates.clear()  # whatever the model is now, it's the new usual
            log.warning("Background work is paused for %d minutes: the model is %s", self.pause // 60, why)
        else:
            self.until = now + self.gaps[self.level]
            log.info("Background work is backing off %d seconds: the model is %s", self.gaps[self.level], why)


# --- chat first ---


def interactive(method):
    """For a `State` method that uses the model for you (a chat turn, a call): while it runs,
    background work waits."""
    if inspect.isasyncgenfunction(method):

        @functools.wraps(method)
        async def watching(self, *args, **kwargs):
            with self.worker.busy():
                async with contextlib.aclosing(method(self, *args, **kwargs)) as items:
                    async for item in items:
                        yield item

    else:

        @functools.wraps(method)
        async def watching(self, *args, **kwargs):
            with self.worker.busy():
                return await method(self, *args, **kwargs)

    return watching


# --- what the import job reads ---


@dataclass
class Group:
    """What a model reads at once: one item, or the photos taken at a place on a day."""

    source: str
    ids: list[str]
    items: list[dict]  # as read, to tell whether they changed while the model was thinking
    line: str
    day: dt.date
    title: str
    at: dt.datetime | None = None
    context: str = ""  # other things that day, for the model to link with
    plain: bool = False  # a group of photos with nothing on the calendar that was read before: only its old reading goes

    @property
    def text(self) -> str:
        return f"{self.line}\n{self.context}"

    @property
    def key(self) -> str:
        return f"{self.source}:{self.ids[0]}"

    @property
    def expect(self) -> dict[str, dict]:
        return dict(zip(self.ids, self.items))

    @property
    def rev(self) -> str:
        """A fingerprint of everything the model was given: the items, and what was said with them (the
        calendar of the same day). If any of it changes, what was found from it may too."""
        return hashlib.sha256(json.dumps([self.ids, self.items, self.line, self.context], sort_keys=True, default=str).encode()).hexdigest()[:16]


# Sources whose items you wrote yourself. A fact learned from one of them alone is your own data; a fact
# learned with the day's calendar beside it (an invite someone else wrote) or from anything else is outside.
OWN_SOURCES = ("reminders", "photos", "location", "notes")


def learned_origin(group: Group) -> str:
    """Where a fact the night model learned from ``group`` came from."""
    return "your_data" if group.source in OWN_SOURCES and not group.context else "outside"


def describe_item(source: str, item: dict) -> str:
    """One item as a line for the model."""
    title, text, place = clean(item.get("title"), 160), clean(item.get("text"), 400), clean(item.get("place"), 80)
    people = [clean(person, 60) for person in item.get("people") or [] if "@" not in str(person)]
    when = _local(item.get("at"))
    data = item.get("data") or {}
    if item.get("kind") == "reminder":
        line = f"Reminder: {title}" + (" (done)" if data.get("done") else "")
        return line + (f", due {when.date()}" if data.get("due") and when else "")
    line = f"{(item.get('kind') or source).title()}: {title}" if title else (item.get("kind") or source).title()
    if text:
        line += f". {text}"
    if people:
        line += f". With {', '.join(people[:4])}"
    if place:
        line += f". At {place}"
    return line + (f". On {when.date()}" if when else "")


# --- the worker ---


class Worker:
    def __init__(self, state) -> None:
        self.state = state
        self.settings = state.settings.worker
        self.first_after, self.idle_gap, self.poll, self.calm = FIRST_AFTER, IDLE_GAP, POLL, CALM
        self.call_limit, self.note_every, self.ahead_every = CALL_LIMIT, NOTE_EVERY, AHEAD_EVERY
        self.apps_every, self._apps_looked = APPS_EVERY, -1e9
        self.mono = time.monotonic  # a test may swap it
        self.pace = Pace(GAPS, PAUSE)
        self.job: str | None = None  # the job taking a step now
        self.why = "idle"  # why nothing is running, from the last look
        self.changes: dict[str, dict] = {}  # Learned entries made here, by id
        self.jobs = [
            ("tag", self._tag),
            ("import", self._import),
            ("day", self._day),
            ("tidy", self._tidy),
            ("ahead", self._ahead),
            ("tasks", self._tasks),
            ("apps", self._apps),
        ]
        self._folder = state.settings.server.data_dir / "worker"
        self._kept_lock = threading.RLock()
        self.kept: dict = self._read("state.json", {}) if state.real else {}
        self._loop_job: asyncio.Task | None = None
        self._one_at_a_time = asyncio.Lock()
        self._busy = 0
        self.calls = 0  # calls open now
        self._last_busy = -1e9
        self._inflight: asyncio.Task | None = None
        self._cancels = False  # whether a call under way is cut off when chat starts
        self._noted: dict[dt.date, float] = {}
        self._stop: Paused | None = None
        self._tidy_head: tuple[str, dt.date] | None = None
        self._failing: dict[str, tuple[int, float]] = {}
        self._told_budget: dt.date | None = None
        self._out_of_tokens: dt.date | None = None  # the day a cloud call was refused for its size
        self._bad_answers: dict[str, int] = {}
        if state.real:
            state.importer.on_taken = self.queue
            state.importer.on_gone = self.gone
            self._load_changes()
            self._ask_again()

    # --- files ---

    def _read(self, name: str, empty):
        try:
            value = json.loads((self._folder / name).read_text())
        except (OSError, ValueError):
            return empty
        return value if isinstance(value, type(empty)) else empty

    def _write(self, name: str, value) -> None:
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            scratch = (self._folder / name).with_suffix(".tmp")
            scratch.write_text(json.dumps(value, indent=1))
            scratch.replace(self._folder / name)
        except OSError as problem:
            log.warning("Couldn't save %s: %s", name, problem)

    def _save(self) -> None:
        with self._kept_lock:
            self._write("state.json", self.kept)

    # --- when it runs ---

    @property
    def active(self) -> bool:
        """A real server, with a model, and the setting on."""
        return self.settings.enabled and self.state.real and self.state.brain is not None

    def start(self) -> None:
        """Begin the loop if it's active. Needs a running event loop."""
        if self._loop_job is None and self.active:
            self._loop_job = asyncio.get_running_loop().create_task(self._loop(), name="june-worker")

    async def stop(self) -> None:
        job, self._loop_job = self._loop_job, None
        if job is not None:
            job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await job

    async def _loop(self) -> None:
        await asyncio.sleep(self.first_after)
        while True:
            try:
                ran = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # one bad step never ends the loop
                log.exception("Background work failed")
                ran = None
            await asyncio.sleep(self._sleep_for(ran))

    def _sleep_for(self, ran: str | None) -> float:
        if ran:
            return self.pace.gap()
        if self.why == "busy":
            return self.poll
        if self.why in ("backing off", "paused"):
            return min(max(self.pace.wait(self.mono()), self.poll), self.idle_gap)
        return self.idle_gap

    # --- chat first ---

    @contextlib.contextmanager
    def busy(self):
        """A chat turn, a call or something else for you is using the model."""
        self._busy += 1
        self.interrupt()
        try:
            yield
        finally:
            self._busy -= 1
            self._last_busy = self.mono()

    @contextlib.contextmanager
    def on_call(self):
        """A call is open. Background work and check-ins wait for the whole call, not just while June answers,
        so nothing else uses the model between turns and what it read for the call stays cached."""
        self.calls += 1
        try:
            with self.busy():
                yield
        finally:
            self.calls -= 1

    def interrupt(self) -> None:
        """Cut off a background call under way on the local model, so it's free for you at once."""
        call = self._inflight
        if call is not None and self._cancels and not call.done():
            call.cancel()

    def _interactive(self) -> bool:
        state = self.state
        return (
            self._busy > 0
            or any(task.status == "working" for task in state.tasks.all())  # waiting for your OK isn't using the model
            or state.checkins._lock.locked()
        )

    def in_quiet_hours(self, now: dt.datetime) -> bool:
        return in_window(self.settings.quiet_hours, now.time())

    def _cloud(self) -> bool:
        return getattr(self.state.brain, "where", "local") == "cloud"

    def _you(self) -> str:
        """Who "you" is in the notes a background prompt shows (issue 511)."""
        you = getattr(self.state.settings, "you", None)
        return you_in_notes(getattr(you, "name", "") or "")

    def _withheld(self) -> set[str]:
        """The privacy categories that must stay home when the brain is a cloud one."""
        if not self._cloud():
            return set()
        ask = getattr(self.state, "withheld_for", None)
        return set(ask(self.state.brain)) if ask is not None else set(self.state.privacy.settings.never_send)

    def tokens_left(self) -> int | None:
        """What's left of today's tokens on a cloud brain, or None on a local one."""
        if not self._cloud():
            return None
        spent = self.kept.get("tokens") or {}
        used = spent.get("used", 0) if spent.get("date") == clock.today().isoformat() else 0
        return self.settings.cloud_daily_tokens - used

    def _spend(self, tokens: int) -> None:
        with self._kept_lock:
            today = clock.today().isoformat()
            spent = self.kept.get("tokens") or {}
            self.kept["tokens"] = {"date": today, "used": (spent.get("used", 0) if spent.get("date") == today else 0) + tokens}
            self._save()

    def blocked(self) -> str | None:
        """Why no background step should start now, or None."""
        if not self.active:
            return "off"
        now = self.mono()
        if self._interactive():
            self._last_busy = now
            return "busy"
        if now - self._last_busy < self.calm:
            return "busy"
        if self.in_quiet_hours(clock.now()):
            return "quiet hours"
        if self.pace.wait(now) > 0:
            return "paused" if self.pace.paused else "backing off"
        if (left := self.tokens_left()) is not None and (left <= 0 or self._out_of_tokens == clock.today()):
            if self._told_budget != clock.today():
                self._told_budget = clock.today()
                log.info("Background work is done for today: the %d token budget on the cloud brain is spent", self.settings.cloud_daily_tokens)
            return "budget"
        return None

    # --- one model call ---

    async def _ask(
        self, kind: str, messages: list[dict], uses: Iterable[str] = (), max_tokens: int = MAX_TOKENS, light: bool = False,
        brain=None,
    ) -> str:
        """The model's answer to a background question. Raises ``Paused`` when it isn't the time or
        there was no answer, and nothing has been changed then.

        ``uses`` are the privacy categories the prompt draws on. A cloud brain is never asked with a
        category you put on your never-send list. ``light`` is for a small job (a day's line): the brain
        for small jobs, which on a Claude server is the fast model. ``brain`` is the one to ask when the caller
        has already decided what may be sent to it.
        """
        if (why := self.blocked() or self.state.gate.holds("model.background", kind)) is not None:
            raise Paused(why)
        brain = brain or (self.state.light_brain if light else self.state.brain)
        if brain is None:
            raise Paused("paused")
        # A small job on a model of its own (the fast model on a Claude server): when only that one fails, it says
        # so for itself and doesn't back the whole worker off, which would hold up the jobs for the default model.
        separate = light and getattr(brain, "model", None) != getattr(self.state.brain, "model", None)
        cloud = self._cloud()
        if cloud and (self._withheld() & set(uses)):
            raise Paused("withheld")
        sent = tokens_of(*(str(message.get("content") or "") for message in messages))
        if cloud and sent > (self.tokens_left() or 0):
            self._out_of_tokens = clock.today()
            raise Paused("budget")
        began = self.mono()
        call = asyncio.ensure_future(brain.complete(messages, max_tokens=max_tokens))
        self._inflight, self._cancels = call, not cloud  # a cloud call isn't cut off: it's already paid for
        try:
            done, _ = await asyncio.wait({call}, timeout=self.call_limit)
        finally:
            self._inflight = None
            if not call.done():
                call.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await call
        if not done:
            if not separate:
                self.pace.bad(self.mono())
            raise Paused("small jobs" if separate else "backing off")
        if call.cancelled():
            raise Paused("busy")
        problem = call.exception()
        if problem is not None:
            if not isinstance(problem, ModelError):
                log.warning("The model failed on %s: %s", kind, problem)
            else:
                log.debug("No answer for %s: %s", kind, problem)
            if not separate:
                self.pace.bad(self.mono())
            raise Paused("small jobs" if separate else "backing off")
        answer = tidy(call.result())
        size = sent + tokens_of(answer)
        self.pace.good(self.mono() - began, size, self.mono())
        if cloud:
            self._spend(size)
        return answer

    async def _call(self, messages: list[dict], brain=None) -> dict:
        """``ask`` in the shape ``Life.write_note`` wants (it keeps any exception to itself)."""
        try:
            return {"content": await self._ask("day", messages, uses=self._day_uses(), light=True, brain=brain)}
        except Paused as stop:
            self._stop = stop
            raise

    # --- one step ---

    async def run_once(self) -> str | None:
        """One step of background work, if now is a good time. Returns the job that took it, or None."""
        async with self._one_at_a_time:
            self.why = self.blocked() or "idle"
            if self.why != "idle":
                return None
            for name, job in self.jobs:
                failed, until = self._failing.get(name, (0, 0.0))
                if failed >= 3 and self.mono() < until:
                    continue
                self.job, began = name, self.mono()
                try:
                    made = await job()
                except Paused as stop:
                    self.why = stop.why
                    return None
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Background job %s failed", name)
                    count = failed + 1
                    self._failing[name] = (count, self.mono() + 3600.0)
                    if count == 3:
                        log.warning("Background job %s failed three times, so it waits an hour", name)
                    continue
                finally:
                    self.job = None
                if made:
                    self._failing.pop(name, None)
                    log.info("Background %s: %s (%.1f s)", name, made, self.mono() - began)
                    self._count(name)
                    return name
            self.why = "idle"
            return None

    def _count(self, name: str) -> None:
        with self._kept_lock:
            today = clock.today().isoformat()
            done = self.kept.get("done") or {}
            if done.get("date") != today:
                done = {"date": today, "jobs": {}}
            done["jobs"][name] = done["jobs"].get(name, 0) + 1
            self.kept["done"] = done
            self._save()

    def status(self) -> dict:
        """What the worker is doing and has done today, for a later view in the app."""
        done = self.kept.get("done") or {}
        queue = self.kept.get("queue") or {}
        return {
            "state": "off" if not self.active else "working" if self.job else (self.blocked() or "idle"),
            "job": self.job,
            "done_today": done.get("jobs", {}) if done.get("date") == clock.today().isoformat() else {},
            "queued": sum(len(ids) for ids in queue.values()),
            "cloud_tokens_left": self.tokens_left(),
        }

    # --- Learned ---

    def _change_id(self, kind: str, *parts: str) -> str:
        """The id of today's entry of a kind in Learned. Once you've undone it, what comes next is a new entry."""
        base = "_".join(["chg_worker", kind, *parts, clock.today().isoformat()])
        taken, number = base, 1
        while self.changes.get(taken, {}).get("undone"):
            number += 1
            taken = f"{base}_{number}"
        return taken

    def _words(self, record: dict) -> str:
        n, kind = record.get("counts") or {}, record["kind"]
        if kind == "facts":
            bits = [plural(n.get("facts", 0), "fact")] if n.get("facts") else []
            if n.get("links"):
                bits.append(plural(n["links"], "link"))
            return f"Added {' and '.join(bits)} from {LABELS.get(record.get('source', ''), 'what you sent')}."
        if kind == "summaries":
            return f"Wrote a summary for {record['names'][0]}." if n.get("pages") == 1 else f"Wrote summaries for {n['pages']} pages."
        if kind == "pages":
            return f"Made a page for {record['names'][0]}." if len(record["names"]) == 1 else f"Made pages for {names_list(record['names'])}."
        return record["text"]  # a merge, an answer: written whole

    def _learn(self, record_id: str, kind: str, *, undo: str = "Undo", names: Iterable[str] = (), **counts) -> None:
        """Show a change in Learned, adding to today's entry of that kind if there is one."""
        with self._kept_lock:
            record = self.changes.get(record_id)
            if record is None:
                record = self.changes[record_id] = {
                    "id": record_id,
                    "date": clock.today().isoformat(),
                    "kind": kind,
                    "undo": undo,
                    "counts": {},
                    "names": [],
                }
            record.update({key: value for key, value in counts.items() if not isinstance(value, int)})
            for key, value in counts.items():
                if isinstance(value, int):
                    record["counts"][key] = record["counts"].get(key, 0) + value
            record["names"] += [name for name in names if name not in record["names"]]
            record["text"] = self._words(record) if kind in ("facts", "summaries", "pages") else record.get("text", "")
            self._show(record)
            self._write("changes.json", list(self.changes.values()))

    def _show(self, record: dict) -> None:
        """Put the entry in Learned, or bring the one already there up to date."""
        state = self.state
        day = dt.date.fromisoformat(record["date"])
        shown = next((change for night in state.nights if night.date == day for change in night.changes if change.id == record["id"]), None)
        if shown is None:
            change = Change(id=record["id"], kind="wiki", text=record["text"], undo_label=record["undo"])
            state.show_change(change, day, functools.partial(self.undo, record["id"]))
        else:
            shown.text = record["text"]

    def _load_changes(self) -> None:
        for record in self._read("changes.json", []):
            try:
                self.changes[record["id"]] = record
                self._show(record)
            except (KeyError, TypeError, ValueError):
                continue
            if record.get("undone"):
                self.state.undone.add(record["id"])

    def _take_back_photo_notes(self, ids: list[str], days: set[dt.date]) -> None:
        """What June read from photo days that now have nothing on the calendar goes (a photo count was all there was to
        say). That is a change to memory, so it is one wiki change with a line in What June Did and an Undo, and the
        Learned lines that added those facts are brought up to date."""
        change = f"chg_worker_photos_{secrets.token_hex(4)}"
        taken = self.state.importer.drop_derived("photos", ids, change=change)
        if not taken["removed"]:
            return
        n, day_count = len(taken["removed"]), len(days)
        self.state.record_change(
            "removed",
            f"Took back what I'd read from {plural(day_count, 'day')} of photos",
            detail=f"{plural(n, 'note')} removed. The photo counts on those pages stay.",
            why="Nothing on your calendar those days, so a count of photos was all there was to go on.",
            on_her_own=True,
            undo=Undo("photos.restore", "Undo", {"change": change, "notes": taken["notes"]}),
            count=n,
            noun="note",
        )
        self._reconcile_photo_lines()

    def restore_photo_notes(self, args: dict) -> None:
        """Undo for ``_take_back_photo_notes`` (the Undo in What June Did): put the notes back, as they were."""
        wiki = self.state.mine
        try:
            wiki.store.undo(args["change"])
        except UndoConflict:
            raise ApiError(409, "conflict", "Later changes built on this one, so it can't be undone cleanly") from None
        except WikiError:
            raise ApiError(409, "conflict", "This can't be undone any more") from None
        wiki.index.rebuild(wiki.store.pages(), wiki.store.head())
        self.state.importer.restore_notes(args.get("notes") or {})
        self._reconcile_photo_lines()

    def _reconcile_photo_lines(self) -> None:
        """Learned lines that say "Added N facts from your photos" count what is still there: a line with nothing left is
        hidden (it can't offer a Remove that does nothing), and one that comes back with an Undo is shown again. A line
        you removed yourself stays removed."""
        store = self.state.mine.store
        with self._kept_lock:
            for record in self.changes.values():
                if record.get("kind") != "facts" or record.get("source") != "photos":
                    continue
                if record.get("undone") and not record.get("cleaned"):
                    continue
                left = len(store.facts_added_by(record["id"]))
                made = (record.get("counts") or {}).get("facts", 0)
                if not made:
                    continue
                if left == 0:
                    record["undone"] = record["cleaned"] = True
                    self.state.undone.add(record["id"])
                else:
                    record["undone"] = record["cleaned"] = False
                    self.state.undone.discard(record["id"])
                    record["counts"]["facts"] = min(made, left)
                    record["text"] = self._words(record)
                    self._show(record)
            self._write("changes.json", list(self.changes.values()))

    def undo(self, change_id: str) -> None:
        """Take back one of this worker's Learned entries (called by `State.undo`)."""
        record = self.changes[change_id]
        wiki = self.state.mine
        try:
            wiki.store.undo(change_id)
        except UndoConflict:
            if record["kind"] != "facts":
                raise ApiError(409, "conflict", "Later changes built on this one, so it can't be undone cleanly") from None
            # Some of what it added was taken away since (see ``_take_back_photo_notes``): Remove takes what is left.
            with wiki.store.batch(f"Remove what June added ({change_id})", job="worker"):
                for page_id, fact_id in wiki.store.facts_added_by(change_id):
                    try:
                        wiki.store.remove_fact(page_id, fact_id)
                    except (NoSuchPage, OwnersWord, WikiError):
                        continue  # gone already, or you made it yours
        except WikiError as problem:
            log.info("Nothing to take back for %s: %s", change_id, problem)
        wiki.index.rebuild(wiki.store.pages(), wiki.store.head())
        if record["kind"] == "merge":
            self.state.importer.refile({fact_id: record["drop"] for fact_id in record["moved"]})
        record["undone"] = True
        self._write("changes.json", list(self.changes.values()))

    # --- what to remember between steps ---

    def _tried(self, key: str) -> bool:
        return key in (self.kept.get("tried") or {})

    def _mark(self, *keys: str) -> None:
        with self._kept_lock:
            tried = self.kept.setdefault("tried", {})
            for key in keys:
                tried[key] = clock.today().isoformat()
            while len(tried) > MOST_TRIED:
                del tried[next(iter(tried))]
            self._save()

    def _reindex(self) -> None:
        wiki = self.state.mine
        wiki.index.rebuild(wiki.store.pages(), wiki.store.head())

    # --- 1. import ---

    def queue(self, source: str, ids: Iterable[str]) -> None:
        """Items an importer brought in, for the worker to read when the model is free.

        Importers call it after each batch (``Importer`` does, for everything that goes through ``take``).
        It's safe from any thread, and does nothing on a server that isn't real or has the worker off.
        Items it has already read and that haven't changed cost no model call: what it found is put back.
        """
        if not (self.settings.enabled and self.state.real) or source in SKIP_SOURCES:
            return
        self._enqueue(source, dict.fromkeys(ids))

    def _enqueue(self, source: str, ids: Iterable[str]) -> None:
        with self._kept_lock:
            waiting = self.kept.setdefault("queue", {}).setdefault(source, [])
            have = set(waiting)
            waiting += [item_id for item_id in dict.fromkeys(ids) if item_id not in have]
            if len(waiting) > MOST_QUEUED:
                del waiting[: len(waiting) - MOST_QUEUED]
            self._save()

    def _regroup(self, source: str, ids: Iterable[str]) -> None:
        """Photos or visits read together with an item that has changed or gone aren't what they were:
        the others are read again (their fact went with the item, in the importer's books)."""
        changed, others = set(ids), set()
        with self._kept_lock:
            seen = self.kept.get("seen") or {}
            for key in [k for k, v in seen.items() if k.startswith(f"{source}:") and len(v.get("members", ())) > 1 and changed & set(v["members"])]:
                others |= set(seen.pop(key)["members"])
            if others:
                self._save()
        if others - changed:
            self._enqueue(source, others - changed)

    def gone(self, source: str, ids: Iterable[str] | None) -> None:
        """Items deleted on the phone, or (``None``) the whole source forgotten in Setup: nothing read from
        them is kept, queued or brought back."""
        if not (self.settings.enabled and self.state.real) or source in SKIP_SOURCES:
            return
        if ids is None:
            with self._kept_lock:
                (self.kept.get("queue") or {}).pop(source, None)
                seen = self.kept.get("seen") or {}
                for key in [k for k in seen if k.startswith(f"{source}:")]:
                    del seen[key]
                self._save()
            return
        ids = list(ids)
        self._unqueue(source, ids)
        self._regroup(source, ids)
        with self._kept_lock:
            for item_id in ids:
                (self.kept.get("seen") or {}).pop(f"{source}:{item_id}", None)
            self._save()

    def _unqueue(self, source: str, ids: Iterable[str]) -> None:
        with self._kept_lock:
            waiting = (self.kept.get("queue") or {}).get(source, [])
            gone = set(ids)
            waiting[:] = [item_id for item_id in waiting if item_id not in gone]
            if not waiting:
                (self.kept.get("queue") or {}).pop(source, None)
            self._save()

    def _pick(self) -> tuple[str, list[str]] | None:
        withheld = self._withheld()
        with self._kept_lock:
            for source, waiting in (self.kept.get("queue") or {}).items():
                if waiting and source not in withheld:
                    return source, list(waiting[: BATCH_OF.get(source, BATCH)])
        return None

    def _groups(self, source: str, ids: list[str], items: dict[str, dict], with_context: bool) -> tuple[list[Group], list[str]]:
        """What to read, and the ids with nothing to read (gone from the phone, no place, no time).

        Photos and visits are read by place and day, with every one of them (not only those in this batch),
        so a group is always all of what it says."""
        life = self.state.life
        gone = [item_id for item_id in ids if item_id not in items]
        live = [(item_id, items[item_id]) for item_id in ids if item_id in items]
        found: list[Group] = []
        if source in ("photos", "location"):
            wanted: set[tuple[str, dt.date]] = set()
            for item_id, item in live:
                place, moment = clean(item.get("place"), 80), _local(item.get("at"))
                if place and moment:
                    wanted.add((place, moment.date()))
                else:
                    gone.append(item_id)
            by: dict[tuple[str, dt.date], list[tuple[str, dict]]] = {}
            if wanted:
                for item_id, item in items.items():
                    place, moment = clean(item.get("place"), 80), _local(item.get("at"))
                    if place and moment and (place, moment.date()) in wanted:
                        by.setdefault((place, moment.date()), []).append((item_id, item))
            for (place, day), members in by.items():
                n = len(members)
                line = f"{plural(n, 'photo')} taken at {place} on {day}" if source == "photos" else f"Visited {place} on {day}"
                title = f"Photos at {place}" if source == "photos" else f"Location at {place}"
                found.append(Group(source, [i for i, _ in members], [m for _, m in members], line, day, title[:80], _local(members[0][1].get("at"))))
        else:
            for item_id, item in live:
                title = clean(item.get("title"), 80)
                if not title:
                    gone.append(item_id)
                    continue
                moment = _local(item.get("at"))
                found.append(Group(source, [item_id], [item], describe_item(source, item), moment.date() if moment else clock.today(), title, moment))
        if with_context:
            for group in found:
                events = life._events_on(group.day)[:4]
                if events:
                    group.context = "Same day, on the calendar:\n" + "\n".join(f"- {_event_line(item, moment)}" for moment, item in events)
        if source == "photos":
            # A group of photos at a place on a day says only how many, which the place's page already counts
            # (the importer's fact, and the map). A model reads it only when the calendar has something to add.
            # One that was read before (when the calendar had something) stays in the list as ``plain``, so what
            # that reading found goes now that nothing is there to say it.
            read_before = {i for entry in (self.kept.get("seen") or {}).values() for i in entry.get("members", ())}
            for group in found:
                if with_context and not group.context and read_before & set(group.ids):
                    group.plain = True  # only when the calendar could be read: with it withheld, no context says nothing
            gone += [item_id for group in found if not group.context and not group.plain for item_id in group.ids]
            found = [group for group in found if group.context or group.plain]
        return found, gone

    async def _import(self) -> str | None:
        importer = self.state.importer
        while True:
            pick = self._pick()
            if pick is None:
                return None
            source, ids = pick
            items = await asyncio.to_thread(importer.items, source)
            withheld = self._withheld()
            found, done = self._groups(source, ids, items, "calendar" not in withheld)
            fresh: list[Group] = []
            stale: list[str] = []
            plain_ids: list[str] = []
            plain_days: set[dt.date] = set()
            for group in found:
                seen = (self.kept.get("seen") or {}).get(group.key)
                if group.plain:
                    # What the calendar made of these photos is gone: no model is asked, the reading goes. It is a change to
                    # what June knows, so it is written down in What June Did, with an Undo (see ``_take_back_photo_notes``).
                    plain_ids += group.ids
                    plain_days.add(group.day)
                    done += group.ids
                    with self._kept_lock:
                        (self.kept.get("seen") or {}).pop(group.key, None)
                        self._save()
                    continue
                if seen is not None and seen.get("rev") == group.rev:
                    done += group.ids  # read before, and nothing it was given has changed: its facts are still there
                    continue
                fresh.append(group)
                stale += group.ids  # not what was read before (a photo added, the calendar of that day edited): what it found goes
            if stale:
                await asyncio.to_thread(importer.drop_derived, source, stale)
            if plain_ids:
                await asyncio.to_thread(self._take_back_photo_notes, plain_ids, plain_days)
            if done:
                self._unqueue(source, done)
            if fresh:
                break  # something for the model; items already read cost no step
        groups = fresh
        text = "\n".join(group.text for group in groups)
        pages = [page for page in recall(self.state.mine, text, 8) if self._page_allowed(page, withheld)]
        names = [page.title for page in pages]
        lines = "\n".join(f"{n}. {group.line}" for n, group in enumerate(groups, 1))
        context = "\n".join(group.context for group in groups if group.context)
        known = "\n".join(f"- {page.title}" + (f": {page.summary[:100]}" if page.summary else "") for page in pages)
        messages = [
            {"role": "system", "content": EXTRACT_GUIDE},
            {
                "role": "user",
                "content": f"New items from {LABELS.get(source, 'what you sent')}:\n{lines}\n"
                + (f"\n{context}\n" if context else "")
                + (f"\nPages you already have:\n{known}\n" if known else "")
                + "\nAnswer with JSON only.",
            },
        ]
        uses = [source] + (["calendar"] if context else [])
        every_id = [item_id for group in groups for item_id in group.ids]
        key = "|".join(every_id)
        answer = await self._ask("import", messages, uses=uses)
        parsed = parse_json(answer)
        if parsed is None:
            self._bad_answers[key] = self._bad_answers.get(key, 0) + 1
            if self._bad_answers[key] < 2:
                return f"{source}: the answer wasn't usable, will try once more"
            self._bad_answers.pop(key, None)
            self._unqueue(source, every_id)
            return f"{source}: the answer wasn't usable twice, so these {len(groups)} were dropped"
        self._bad_answers.pop(key, None)
        facts, links, made = await asyncio.to_thread(self._write_facts, source, groups, parsed, names)
        # What was read is kept as a fingerprint, so the same items sent again cost nothing: their facts
        # stay where they are (and stay removed, if you removed them in Learned).
        with self._kept_lock:
            seen = self.kept.setdefault("seen", {})
            for group in groups:
                for other in [k for k, v in seen.items() if k.startswith(f"{source}:") and k != group.key and set(v.get("members", ())) & set(group.ids)]:
                    del seen[other]  # an older reading of some of the same photos
                seen[group.key] = {"rev": group.rev, "members": group.ids[:MOST_MEMBERS]}
            while len(seen) > MOST_SEEN:
                del seen[next(iter(seen))]
            self._save()
        # Looked at after it is kept: an item that changed or went while the model was thinking (Setup forgot
        # its source, say) keeps nothing, and is read again if it is still there.
        now = await asyncio.to_thread(importer.items, source)
        still = [group for group in groups if all(now.get(i) == item for i, item in group.expect.items())]
        with self._kept_lock:
            for group in groups:
                if group not in still:
                    (self.kept.get("seen") or {}).pop(group.key, None)
            self._save()
        self._unqueue(source, [item_id for group in still for item_id in group.ids])
        if facts or links:
            await asyncio.to_thread(self._reindex)
            self._learn(self._change_id("facts", source), "facts", undo="Remove", source=source, facts=facts, links=links)
        if made:
            self._learn(self._change_id("pages"), "pages", undo="Remove", names=made, pages=len(made))
        return f"read {plural(len(groups), 'item')} from {source}: {plural(facts, 'fact')}, {plural(links, 'link')}"

    def _write_facts(self, source: str, groups: list[Group], parsed: dict, names: list[str]) -> tuple[int, int, list[str]]:
        """Put what the model found into the wiki. Runs in a thread. Only what the items say gets in, and
        nothing from an item that has changed or gone since it was read (Setup forgot the source, an edit
        came in while the model was thinking)."""
        store, importer = self.state.mine.store, self.state.importer
        pages_change = self._change_id("pages")
        change = self._change_id("facts", source)
        live = [group for group in groups if importer.unchanged(source, group.expect)]
        facts, links, made = 0, 0, []
        entries = parsed.get("facts") if isinstance(parsed.get("facts"), list) else []
        for entry in entries[:MOST_FACTS]:
            if not isinstance(entry, dict):
                continue
            try:
                group = groups[int(entry.get("item")) - 1]
            except (TypeError, ValueError, IndexError):
                continue
            if group not in live:
                continue
            about, fact = clean(entry.get("about"), 80), clean_fact(entry.get("fact"), 200)
            if not about or len(fact) < 6 or looks_broken(fact) or not grounded(fact, group.text, names):
                continue
            if stays_personal(about, fact):
                left_out()  # nothing of it is kept: no page for it, no fact, no line in Learned
                continue
            page = store.find(about)
            if page is None:
                kind = entry.get("kind")
                if kind not in ("person", "place") or not _LOOKS_LIKE_A_NAME.match(about) or about.casefold() not in group.text.casefold():
                    continue
                try:
                    page = store.create(kind, about, change=pages_change, job="worker")
                except StaysPersonal:
                    continue
                except WikiError as problem:
                    log.info("No page for %s: %s", about, problem)
                    continue
                made.append(page.title)
            if any(known.text.casefold() == fact.casefold() for known in page.facts):
                continue
            src = PageSource(kind=FACT_KIND.get(source, "note"), id=_source_id(source, group.ids[0]), title=group.title)
            try:
                written = importer.attach(
                    source, group.ids[0], page.id, fact, group.day, src, group.at,
                    also=group.ids[1:MOST_MEMBERS], expect=group.expect, origin=learned_origin(group), change=change, job="worker",
                )
            except StaysPersonal:
                continue  # counted where it was refused, and named nowhere
            except WikiError as problem:
                log.info("Skipped a fact on %s: %s", page.title, problem)
                continue
            facts += 1 if written else 0
        for link in (parsed.get("links") if isinstance(parsed.get("links"), list) else [])[:MOST_LINKS]:
            if not isinstance(link, dict):
                continue
            one, other = store.find(clean(link.get("from"), 80)), store.find(clean(link.get("to"), 80))
            if one is None or other is None or one.id == other.id:
                continue
            if not any(one.title.casefold() in group.text.casefold() and other.title.casefold() in group.text.casefold() for group in live):
                continue  # an item has to name both
            for here, there in ((one, other), (other, one)):
                if there.title not in store.get(here.id).linked_titles():
                    try:
                        store.link(here.id, there.title, change=change, job="worker")
                        links += 1
                    except WikiError as problem:
                        log.info("Skipped a link on %s: %s", here.title, problem)
        return facts, links, made

    # --- 2. the day's line ---

    def _day_uses(self) -> set[str]:
        return {"calendar", "reminders", "photos", "location", "messages"}

    async def _day(self) -> str | None:
        life = self.state.life
        today = clock.today()
        for day in (today, today + dt.timedelta(days=1), today - dt.timedelta(days=1)):
            if self.mono() - self._noted.get(day, -1e9) < self.note_every:
                continue  # looked at lately; a day's entries are read from disk, so not every minute
            self._noted[day] = self.mono()
            if not await asyncio.to_thread(life.needs_note, day):
                continue
            if self._withheld() & self._day_uses():
                return None  # a day's entries draw on all of these, so a cloud brain doesn't write it
            self._stop = None
            brain = self.state.light_brain  # the same model decides what is private and is asked
            if brain is None:
                return None
            note = await life.write_note(day, call=functools.partial(self._call, brain=brain), brain=brain)
            if self._stop is not None:
                stop, self._stop = self._stop, None
                if stop.why == "small jobs":
                    return None  # the fast model alone didn't answer: this day waits its own turn, the other jobs go on
                self._noted.pop(day, None)  # no answer: look again when the model is back
                raise stop
            return f"wrote the line for {day}" if note else f"no line for {day}"
        return None

    # --- 3. tidying memory ---

    async def _tag(self) -> str | None:
        """Tag the facts nobody has decided on (pages from before tags): the rules in ``memory/categories.py``, no model.
        Until then a fact from mail or Messages stays home from a cloud model."""
        count = await asyncio.to_thread(self.state.mine.store.tag_untagged, job="worker")
        return f"tagged {plural(count, 'fact')}" if count else None

    async def _tidy(self) -> str | None:
        store = self.state.mine.store
        if made := await asyncio.to_thread(self._take_answers):
            return made
        head = (await asyncio.to_thread(store.head), clock.today())  # a new day looks again: a question may be due
        if head == self._tidy_head:
            return None
        pages = await asyncio.to_thread(store.pages)
        for step in (self._merge, self._summarize, self._mentions, self._question):
            if made := await step(pages):
                return made
        self._tidy_head = head  # nothing left to do until the wiki changes
        return None

    def _page_allowed(self, page: Page, withheld: set[str]) -> bool:
        if categories_of(page) & withheld:
            return False
        if "personal" in withheld and stays_personal(page.title, *page.aliases, page.summary, *(fact.text for fact in page.facts)):
            return False  # what stays personal never goes to a cloud model, whoever wrote it, a page's names included (#457)
        if self._cloud():
            # A fact June noted in a chat goes to Claude only if Claude was answering when she noted it.
            marked = self.state.cloud_chat_sources()
            if any(fact.source is not None and fact.source.kind == "chat" and fact.source.id not in marked for fact in page.facts):
                return False
        return True

    @staticmethod
    def _facts_text(page: Page, most: int = 12) -> str:
        return "\n".join(f"- {fact.date.isoformat()}: {fact.text}" for fact in shown_facts(page, most))

    async def _merge(self, pages: list[Page]) -> str | None:
        """One pair of pages that may be the same, if a model is clear that they are. Nothing is merged on a
        guess, however close the names: only an answer that is exactly SAME, about the pages as they are
        when the merge is made, counts. Anything else merges nothing, and an unclear answer is asked again."""
        withheld = self._withheld()
        for _, keep, drop in merge_candidates(pages):
            digest = review_digest(keep, drop)
            key = f"merge:{keep.id}:{drop.id}:{digest}"  # new words on either page are a new question
            if self._tried(key):
                continue
            if has_yours(keep) or has_yours(drop):
                self._mark(key)  # your words are yours; June leaves these two alone, and asks you if they are one person
                if asked := self._ask_merge(keep, drop):
                    return asked
                continue
            if not (self._page_allowed(keep, withheld) and self._page_allowed(drop, withheld)):
                continue
            messages = [
                {"role": "system", "content": "You keep a person's notes. You say whether two pages of them are about the same thing. " + self._you()},
                {
                    "role": "user",
                    "content": f"Are these two {keep.kind} pages about the same {keep.kind}? Answer SAME only if the facts make it clear. "
                    "If you're in doubt, answer DIFFERENT. Answer with that one word and nothing else.\n\n"
                    f"Page A: {keep.title}\n{self._facts_text(keep, 8)}\n\nPage B: {drop.title}\n{self._facts_text(drop, 8)}",
                },
            ]
            answer = await self._ask("merge", messages, uses=categories_of(keep) | categories_of(drop))
            said = verdict(answer)
            if said is None:
                self._bad_answers[key] = self._bad_answers.get(key, 0) + 1
                if self._bad_answers[key] >= 2:
                    self._mark(key)  # asked twice and no clear answer: left alone
                return f"no clear answer about {drop.title} and {keep.title}: not merged"
            self._mark(key)
            if said != "same":
                # "If you're in doubt, answer DIFFERENT": the facts could not settle it, and you know. Two people with names
                # like these are asked about once.
                if asked := self._ask_merge(keep, drop):
                    return asked
                return f"{drop.title} and {keep.title} are different pages"
            return await asyncio.to_thread(self._do_merge, keep, drop, key, digest)
        return None

    def _ask_merge(self, keep: Page, drop: Page) -> str | None:
        """Two pages of people whose names fit ("Sam" and "Sam Okafor") that the facts can't settle: ask you once, in Setup's
        questions, whether they are one person. A yes merges them (it is your word, so even a page of yours is merged); a no
        leaves them apart for good. One question at a time, as with the one about who someone is."""
        if keep.kind != "person" or drop.kind != "person":
            return None
        key = f"ask_merge:{keep.id}:{drop.id}"
        onboarding = self.state.onboarding
        if self._tried(key) or any(question_id not in onboarding.answers for question_id in (self.kept.get("questions") or {})):
            return None  # asked already, or something else is waiting for you: asked on a later look
        question_id = f"q_merge_{drop.id}_{keep.id}"
        question = Question(id=question_id, text=f"Is {drop.title} the same person as {keep.title}?", choices=MERGE_CHOICES)
        onboarding.ask(question)
        with self._kept_lock:  # the whole question, so it comes back after a restart
            self.kept.setdefault("questions", {})[question_id] = {"merge": {"keep": keep.id, "drop": drop.id}, "text": question.text, "choices": question.choices}
            self._save()
        self._mark(key)
        return f"asked whether {drop.title} is {keep.title}"

    def _take_merge_answer(self, kept: dict) -> str | None:
        """Your answer to "is this the same person?". Yes merges the two pages as you; no leaves them as they are."""
        pair = kept["merge"]
        if kept.get("answer") != MERGE_CHOICES[0]:
            return None
        store = self.state.mine.store
        try:
            keep, drop = store.get(pair["keep"]), store.get(pair["drop"])
        except NoSuchPage:
            return None  # one of them is gone already
        change = f"chg_worker_merge_{secrets.token_hex(4)}"
        try:
            _, moved = store.merge(keep.id, drop.id, by="you", change=change, job="worker")
        except WikiError as problem:
            log.info("Didn't merge %s into %s: %s", drop.title, keep.title, problem)
            return None
        self.state.importer.refile({fact_id: keep.id for fact_id in moved})
        self._reindex()
        self._learn(change, "merge", text=f"Merged {drop.title} into {keep.title}, as you said.", keep=keep.id, drop=drop.id, moved=moved)
        return f"merged {drop.title} into {keep.title}"

    def _do_merge(self, keep: Page, drop: Page, key: str, digest: str) -> str | None:
        change = f"chg_worker_merge_{secrets.token_hex(4)}"
        store = self.state.mine.store
        try:
            # What moved is what was merged. The yes was for these words: if either page has changed since, nothing is merged.
            _, moved = store.merge(keep.id, drop.id, agree=lambda a, b: review_digest(a, b) == digest, change=change, job="worker")
        except ChangedSince as problem:
            log.info("Didn't merge %s into %s: %s", drop.title, keep.title, problem)
            return None  # asked again about the pages as they are now
        except (OwnersWord, WikiError) as problem:
            self._mark(key)
            log.info("Didn't merge %s into %s: %s", drop.title, keep.title, problem)
            return None
        self.state.importer.refile({fact_id: keep.id for fact_id in moved})
        self._reindex()
        self._mark(key)
        self._learn(
            change,
            "merge",
            text=f"Merged {drop.title} into {keep.title}.",
            keep=keep.id,
            drop=drop.id,
            moved=moved,
        )
        return f"merged {drop.title} into {keep.title}"

    async def _summarize(self, pages: list[Page]) -> str | None:
        withheld = self._withheld()
        lacking = sorted((p for p in pages if not p.summary and p.summary_by != "you" and len(visible(p)) >= 2), key=lambda p: -len(visible(p)))
        for page in lacking:
            key = f"summary:{page.id}:{seen_as(page)}"
            if self._tried(key) or not self._page_allowed(page, withheld):
                continue
            facts = self._facts_text(page)
            messages = [
                {"role": "system", "content": "You keep a person's notes. You write the one-line summary at the top of a page. " + self._you() + " " + WRITE_YOU + " " + RULE},
                {
                    "role": "user",
                    "content": f"Write the summary of the page called {page.title} ({page.kind}). One sentence under 25 words, in plain words. "
                    f"Use only the facts below. Don't start with the name. Leave dates out. Answer with the sentence only.\n\n{facts}",
                },
            ]
            answer = await self._ask("summary", messages, uses=categories_of(page))
            self._mark(key)
            line = clean((answer.strip().splitlines() or [""])[0].strip("\"'` "), 200)
            if len(line) < 12 or looks_broken(line) or not grounded(line, facts, [page.title]):
                return f"no summary for {page.title}: the answer wasn't usable"
            try:
                origin = least_trusted(fact.origin for fact in shown_facts(page))  # written from these, so as trusted as the least
                await asyncio.to_thread(
                    self.state.mine.store.set_summary, page.id, line, origin=origin, change=self._change_id("summaries"), job="worker"
                )
            except StaysPersonal:
                return "left a summary out: it stays personal"  # no page named: this line is logged
            except WikiError as problem:
                return f"no summary for {page.title}: {problem}"
            await asyncio.to_thread(self._reindex)
            self._learn(self._change_id("summaries"), "summaries", pages=1, names=[page.title])
            return f"wrote the summary of {page.title}"
        return None

    async def _mentions(self, pages: list[Page]) -> str | None:
        withheld = self._withheld()
        todo = [
            page
            for page in sorted(pages, key=lambda p: p.updated, reverse=True)
            if visible(page) and self._page_allowed(page, withheld) and not self._tried(f"mentions:{page.id}:{seen_as(page)}")
        ][:5]
        if not todo:
            return None
        lines: list[tuple[Page, object]] = []
        for page in todo:
            lines += [
                (page, fact)
                for fact in sorted(visible(page), key=lambda fact: fact.date, reverse=True)[:3]
                if fact.source is not None and fact.set_by == "june"
            ]
        keys = [f"mentions:{page.id}:{seen_as(page)}" for page in todo]
        if not lines:
            self._mark(*keys)
            return None
        listing = "\n".join(f"{n}. (on {page.title}) {fact.text}" for n, (page, fact) in enumerate(lines, 1))
        messages = [
            {"role": "system", "content": "You keep a person's notes. You find people and places that are named in them. " + self._you()},
            {
                "role": "user",
                "content": "Which people and places are named in these facts but are not the page the fact is on? "
                "Only a name that is written in the fact. Answer with JSON only: "
                '{"mentions": [{"name": "the name as written", "kind": "person or place", "fact": 1}]}\n'
                'If there are none, answer {"mentions": []}.\n\n' + listing,
            },
        ]
        categories = set().union(*(categories_of(page) for page in todo))
        answer = await self._ask("mentions", messages, uses=categories)
        self._mark(*keys)
        parsed = parse_json(answer) or {}
        made = await asyncio.to_thread(self._write_mentions, lines, parsed)
        if not made:
            return f"looked for names in {plural(len(todo), 'page')}: none new"
        await asyncio.to_thread(self._reindex)
        self._learn(self._change_id("pages"), "pages", undo="Remove", names=made, pages=len(made))
        return f"made {plural(len(made), 'page')}: {', '.join(made)}"

    def _write_mentions(self, lines: list[tuple[Page, object]], parsed: dict) -> list[str]:
        store, importer = self.state.mine.store, self.state.importer
        change = self._change_id("pages")
        made: list[str] = []
        for entry in (parsed.get("mentions") if isinstance(parsed.get("mentions"), list) else [])[:MOST_FACTS]:
            if not isinstance(entry, dict):
                continue
            try:
                page, fact = lines[int(entry.get("fact")) - 1]
            except (TypeError, ValueError, IndexError):
                continue
            name, kind = clean(entry.get("name"), 80), entry.get("kind")
            if kind not in ("person", "place") or not _LOOKS_LIKE_A_NAME.match(name) or name not in fact.text or store.find(name) is not None:
                continue
            try:
                new = store.create(kind, name, change=change, job="worker")
                importer.copy_fact(fact.id, new.id, fact.text, fact.date, fact.source, origin=fact.origin, change=change, job="worker")
                store.link(new.id, page.title, change=change, job="worker")
                store.link(page.id, new.title, change=change, job="worker")
            except StaysPersonal:
                continue
            except WikiError as problem:
                log.info("No page for %s: %s", name, problem)
                continue
            made.append(new.title)
        return made

    async def _question(self, pages: list[Page]) -> str | None:
        """One profile question, only when the answer would really help: someone who comes up a lot and
        June doesn't know who they are to you."""
        onboarding = self.state.onboarding
        kept = self.kept.get("questions") or {}
        if any(question_id not in onboarding.answers for question_id in kept):
            return None  # one at a time
        asked = self.kept.get("asked")
        if asked and clock.today() - dt.date.fromisoformat(asked) < QUESTION_EVERY:
            return None
        people = [p for p in pages if p.kind == "person" and len(p.facts) >= 4 and p.summary_by != "you" and not self._tried(f"question:{p.id}")]
        if not people:
            return None
        page = max(people, key=lambda p: len(p.facts))
        question_id = f"q_worker_{page.id}"
        question = Question(id=question_id, text=f"Who is {page.title} to you?", choices=ASK_CHOICES)
        onboarding.ask(question)
        with self._kept_lock:  # the whole question, so it comes back after a restart
            self.kept.setdefault("questions", {})[question_id] = {"page": page.id, "text": question.text, "choices": question.choices}
            self.kept["asked"] = clock.today().isoformat()
            self._save()
        self._mark(f"question:{page.id}")
        return f"asked who {page.title} is"

    def _ask_again(self) -> None:
        """Questions still waiting for you after a restart: Setup knows only what it was told since."""
        for question_id, kept in list((self.kept.get("questions") or {}).items()):
            if isinstance(kept, dict) and kept.get("text"):
                self.state.onboarding.ask(Question(id=question_id, text=kept["text"], choices=kept.get("choices")))
            else:
                self.kept["questions"].pop(question_id, None)  # kept in a form nothing can show

    def _take_answers(self) -> str | None:
        """What you answered to a question June asked: it goes on the page, as yours. A summary you have
        written since stays as it is, and the answer goes in as a fact. The question is forgotten only
        once the answer is written."""
        onboarding, store = self.state.onboarding, self.state.mine.store
        for question_id, kept in list((self.kept.get("questions") or {}).items()):
            answer = onboarding.answers.get(question_id)
            if answer is None:
                continue
            if "merge" in kept:  # "is this the same person?": its own kind of question
                done = self._take_merge_answer({**kept, "answer": answer})
                with self._kept_lock:
                    self.kept["questions"].pop(question_id, None)
                    self._save()
                if done:
                    return done
                continue
            page_id, said, change = kept["page"], ANSWERS.get(answer), f"chg_worker_noted_{secrets.token_hex(4)}"
            title = None
            if said is not None:
                try:
                    with store.batch("Note who someone is", by="you", change=change, job="worker"):  # one lock: no edit slips in between
                        page = store.get(page_id)
                        title = page.title
                        if page.summary and page.summary_by == "you":
                            store.add_fact(page_id, ANSWER_FACTS[answer], by="you")
                        else:
                            store.set_summary(page_id, said, by="you")
                except NoSuchPage:
                    title = None
                except WikiError as problem:
                    log.info("Couldn't write the answer about %s: %s", page_id, problem)
                    title = None
            with self._kept_lock:
                self.kept["questions"].pop(question_id, None)
                self._save()
            if title is None:
                continue
            self._reindex()
            self._learn(change, "noted", text=f"Noted that {title} is {said[:-1].lower()}.")
            return f"noted who {title} is"
        return None

    # --- 4. looking ahead ---

    def _ahead_context(self, now: dt.datetime) -> tuple[str, set[str]]:
        """What the model looks at, and the privacy categories it draws on. Nothing from a category that
        has to stay home goes in. Your chat, your Desk tasks and what's waiting for your OK stay at home."""
        state, life = self.state, self.state.life
        withheld, local = self._withheld(), not self._cloud()
        today, tomorrow = now.date(), now.date() + dt.timedelta(days=1)
        parts, uses = [], set()

        def section(title: str, lines: list[str], category: str | None = None) -> None:
            if lines:
                parts.append(title + "\n" + "\n".join(f"- {line}" for line in lines))
                if category:
                    uses.add(category)

        if "calendar" not in withheld:
            section("Rest of today on their calendar:", [_event_line(item, m) for m, item in life._events_on(today) if m >= now][:8], "calendar")
            events = life._events_on(tomorrow)
            section(f"Tomorrow ({clock.weekday(tomorrow)}) on their calendar:", [_event_line(item, m) for m, item in events][:10], "calendar")
            people = []
            for _, item in events:
                people += [p for p in item.get("people") or [] if "@" not in p] + ([item["place"].splitlines()[0]] if item.get("place") else [])
            described = []
            for name in dict.fromkeys(people):
                page = state.mine.store.find(clean(name, 80))
                if page is not None and self._page_allowed(page, withheld) and page.facts:
                    described.append(describe(page))
                    uses.update(categories_of(page))
            if described:
                parts.append("What you know about people and places in tomorrow's events:\n" + "\n\n".join(described[:4]))
        if "reminders" not in withheld:
            section(
                "Reminders due or overdue:",
                [f"{(item.get('title') or 'Reminder').strip()} (due {m.date()})" for m, item in life._due_reminders(now)][:8],
                "reminders",
            )
        if "contacts" not in withheld:
            section("Birthdays soon:", [card.title for card in life._birthday_cards(now)][:4], "contacts")
        if local:
            done = [f"“{task.title}” {task.status}" for task in state.tasks.all() if task.status in ("done", "failed") and now - task.updated_at < dt.timedelta(days=1)]
            section("Desk tasks from the last day:", done[:5])
            section("Waiting for their OK:", [f"{p.title}: {p.summary}"[:160] for p in state.proposals.all("waiting")][:5])
            chat = [f"{'them' if m.role == 'you' else 'a note from their schedule' if scheduled(m) else 'you'} ({_when(m.created_at, now)}): {m.text.strip()[:240]}" for m in state.messages[-40:] if m.text.strip()]
            section("The last of your chat, newest last:", chat)
        return "\n\n".join(parts), uses

    async def _ahead(self) -> str | None:
        now = clock.now()
        last = self.kept.get("ahead") or {}
        if last.get("made") and now - dt.datetime.fromisoformat(last["made"]) < dt.timedelta(seconds=self.ahead_every):
            return None
        body, uses = self._ahead_context(now)
        if not body:
            return None
        stamp = hashlib.sha256(f"{now.date()}\n{body}".encode()).hexdigest()[:16]
        if last.get("hash") == stamp:
            return None
        messages = [
            {
                "role": "system",
                "content": "You help June get ready for someone's day. Your notes are for June to use later, not for them to read. "
                "Use only what's below. Never make up a time, a name or a detail. " + self._you() + " " + RULE,
            },
            {
                "role": "user",
                "content": f"Now: {clock.weekday(now.date())}, {now:%B} {now.day}, {_hhmm(now)}.\n\n{body}\n\n"
                "Write up to 5 short notes, each under 25 words:\n"
                "- tomorrow: what's on tomorrow that they should know\n"
                "- prepare: something worth preparing or bringing, only if the items say so\n"
                "- loop: something still open: a thing they promised to do, or a reply they're waiting for, only if the chat or reminders clearly say so\n"
                'If nothing is worth a note, answer {"notes": []}. Answer with JSON only: {"notes": [{"kind": "tomorrow", "text": "..."}]}',
            },
        ]
        answer = await self._ask("ahead", messages, uses=uses)
        parsed = parse_json(answer)
        kept = list(last.get("notes") or []) if parsed is None else []
        for note in (parsed.get("notes") if parsed and isinstance(parsed.get("notes"), list) else [])[:5]:
            if not isinstance(note, dict):
                continue
            text, kind = clean(note.get("text"), 200), note.get("kind")
            made_up = any(clock_time not in body for clock_time in re.findall(r"\d{1,2}:\d{2}", text))
            if stays_personal(text):
                left_out()
                continue
            if kind in ("tomorrow", "prepare", "loop") and len(text) >= 8 and not looks_broken(text) and not made_up:
                kept.append({"kind": kind, "text": text})
        with self._kept_lock:
            self.kept["ahead"] = {"made": now.isoformat(), "hash": stamp, "notes": kept}
            self._save()
        return f"looked ahead: {plural(len(kept), 'note')}"

    def ahead_notes(self, now: dt.datetime | None = None) -> list[str]:
        """What the worker worked out ahead of time, for check-ins: today's notes, and from last
        night the ones about the day that is now."""
        last = self.kept.get("ahead") or {}
        try:
            made = dt.datetime.fromisoformat(last["made"]).astimezone(clock.now().tzinfo)
        except (KeyError, ValueError, TypeError):
            return []
        now = now or clock.now()
        notes = [n for n in last.get("notes") or [] if isinstance(n, dict) and n.get("text")]
        if made.date() == now.date():
            return [n["text"] for n in notes]
        if made.date() == now.date() - dt.timedelta(days=1):
            return [n["text"] for n in notes if n.get("kind") in ("tomorrow", "prepare")]
        return []

    # --- 5. Desk tasks the model let down ---

    async def _apps(self) -> str | None:
        """Offer an app when there is a use for one, not often. The first use looks at Money and asks no model;
        a use that does ask goes through ``_ask`` with the categories it draws on, so a cloud brain never gets them."""
        now = self.mono()
        if now - self._apps_looked < self.apps_every:
            return None
        self._apps_looked = now
        return await self.state.suggestions.look()

    def task_started(self, task_id: str, agent_id: str, title: str, prompt: str, *, trigger: str = "you", source: str = "") -> None:
        """A Desk task began (`State.start_task`). Its prompt is kept, for starting it again if the model fails, with
        what started it (``trigger``, ``source``): a scheduled run started again is still the schedule's, for grants
        and for the outside text its job carries."""
        self.interrupt()
        if not self.state.real:
            return
        with self._kept_lock:
            tasks = self.kept.setdefault("tasks", {})
            tasks[task_id] = {"agent": agent_id, "title": title[:200], "prompt": prompt[:4000]}
            if trigger and trigger != "you":
                tasks[task_id] |= {"trigger": trigger, "source": source}
            while len(tasks) > MOST_TASKS_KEPT:
                del tasks[next(iter(tasks))]
            self._save()

    def task_lost_model(self, task_id: str) -> None:
        """A Desk task stopped because the model couldn't be reached."""
        with self._kept_lock:
            if task_id in (self.kept.get("tasks") or {}):
                self.kept["tasks"][task_id]["down"] = True
                self._save()

    async def _tasks(self) -> str | None:
        state, now = self.state, clock.now()
        for task in state.tasks.all():
            kept = (self.kept.get("tasks") or {}).get(task.id)
            if not kept or not kept.get("down") or kept.get("retried") or task.status != "failed" or now - task.updated_at > RETRY_WITHIN:
                continue
            agent = next((a for a in state.agents() if a.id == kept["agent"] and a.ready), None)
            if agent is None:
                continue
            if not safe_to_repeat(state.tasks.get(task.id).events):
                continue  # it had got as far as changing, saving or asking something: starting over could do that twice
            await self._ask("probe", [{"role": "user", "content": "Answer with the word ready."}], max_tokens=60)  # is it back?
            with self._kept_lock:
                kept["retried"] = True
                self._save()
            again = state.start_task(kept["title"], agent, kept["prompt"], trigger=kept.get("trigger") or "you", source=kept.get("source") or "")
            with self._kept_lock:
                if again.id in self.kept.get("tasks", {}):
                    self.kept["tasks"][again.id]["retried"] = True  # once only
                self._save()
            return f"started “{kept['title']}” again, since the model was down"
        return None


EXTRACT_GUIDE = (
    """You keep a person's notes for them. You are given new items from their phone or accounts. Write down what the items say, nothing more.

- Use only what the items say. Never guess, and never add what you know from somewhere else.
- A fact is one short sentence that stands on its own, about one person, place or project. Leave dates out: the fact is dated already.
- "about" is a name that is written in the items, or one of the pages listed.
- Make a link only when one item names both pages.
- If there is nothing worth keeping, answer {"facts": [], "links": []}.
- """
    + WRITE_YOU
    + """
- """
    + RULE
    + """

Answer with JSON only, in this shape:
{"facts": [{"item": 1, "about": "name", "kind": "person or place or project", "fact": "the sentence"}], "links": [{"from": "name", "to": "name"}]}"""
)

"""Things June was asked to do later: a reminder at a time, or a Desk task at a time or on a repeat.

Nothing like this existed. Check-ins are June looking at your day by herself (``checkins.py``) and a Desk task
starts when it is made (``tasks.py``), so this adds the one missing piece, a list of what is due and a loop that
looks at it every second. It reuses what is there for the rest:

- a **reminder** comes as a chat message and a card on Today, like a check-in, and always arrives: it does not ask
  a model whether it is worth saying;
- a **task** starts as any Desk task does (``State.start_task``), with the same approvals: a step that needs your
  OK waits for it, whoever started the task.

The list is kept in ``<data_dir>/schedule.json`` so it survives a restart. A repeat is daily, on weekdays or
weekly, never more often. A time that passed while the server was off fires once when it is back (a reminder up to
a day late, a task up to two hours late) and is then set for its next time; older ones are dropped and said so.
Anything that fires says in the chat that it was scheduled, so nothing starts out of the blue. Those chat messages
have their own id prefix (``SCHEDULED``): later prompts show them as notes, not as June speaking freely.

Times are the clock on the wall of the Mac's own zone, worked out for each day (``at_wall``), so a daily 09:00 stays
09:00 across a change of summer time and a date typed in March for April gets April's offset.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import json
import logging
import re
import secrets
import time
from types import SimpleNamespace

from . import clock
from .brain import SCHEDULED
from .checkins import _write_private
from .errors import ApiError
from .models import Action, Card
from .proposals import DRAFT_CARD, draft_card
from .push import Note

log = logging.getLogger("june.schedule")

REPEATS = ("daily", "weekdays", "weekly")
MOST_ITEMS = 30
MOST_BY_JUNE = 20  # of those, what June makes: the rest is kept for the ones you make yourself
MOST_AHEAD = dt.timedelta(days=366)
SWEEP_EVERY = 30.0  # seconds between looks at the devices that wait: their time is kept to the minute, and the schedule looks every second
POLL = 1.0  # seconds between looks at what is due: a job starts at most this late (a time is kept to the minute)
LATE = {"reminder": dt.timedelta(days=1), "task": dt.timedelta(hours=2)}  # how late one may still fire
RETRY = dt.timedelta(minutes=5)  # a task that couldn't start (no model right now) is tried again after this
CARD_PREFIX = "card_reminder_"
TRIES = 3  # a task that can't start is tried this many times, RETRY apart, and then said
MOST_TEXT = 200
MOST_PROMPT = 4000

_RELATIVE = re.compile(r"^in\s+(\d+)\s*(minute|minutes|min|mins|hour|hours|h|day|days)$", re.IGNORECASE)
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLOCK = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", re.IGNORECASE)
_UNIT = {"m": "minutes", "h": "hours", "d": "days"}

HOW_TO_SAY_WHEN = "Say when as a date and time like 2026-12-03 09:00, a time like 09:00, or like in 30 minutes."


def at_wall(day: dt.date, wall: dt.time) -> dt.datetime:
    """``wall`` on ``day`` in the Mac's own zone, with the offset that day has (summer time or not)."""
    return dt.datetime.combine(day, wall.replace(second=0, microsecond=0, tzinfo=None)).astimezone()


def wall_of(moment: dt.datetime) -> dt.time:
    """The clock on the wall at ``moment``, in the Mac's own zone."""
    return moment.astimezone().time().replace(second=0, microsecond=0)


def parse_when(text: str, now: dt.datetime) -> dt.datetime | None:
    """A time from words a model can write, in the Mac's own zone. A time of day with no date is the next time
    it is that o'clock; a date with no time is nine in the morning. None when it isn't one of these."""
    said = " ".join(str(text or "").split())
    if not said:
        return None
    relative = _RELATIVE.match(said)
    if relative:
        unit = _UNIT[relative[2][0].lower()]
        return (now + dt.timedelta(**{unit: int(relative[1])})).replace(second=0, microsecond=0).astimezone()
    clock_time = _CLOCK.match(said)
    if clock_time:
        hour, minute, half = int(clock_time[1]), int(clock_time[2] or 0), (clock_time[3] or "").lower()
        if half:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if half == "pm" else 0)
        if hour > 23 or minute > 59:
            return None
        today = now.astimezone().date()
        moment = at_wall(today, dt.time(hour, minute))
        return moment if moment > now else at_wall(today + dt.timedelta(days=1), dt.time(hour, minute))
    try:
        if _DAY.match(said):  # a day alone (Python would read it as midnight)
            return at_wall(dt.date.fromisoformat(said), dt.time(9, 0))
        moment = dt.datetime.fromisoformat(said.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo:  # said with an offset: that moment, whatever the zone
        return moment.astimezone()
    return at_wall(moment.date(), moment.time())  # said as the clock on the wall: the offset of that day


def next_time(at: dt.datetime, repeat: str, after: dt.datetime, wall: dt.time | None = None) -> dt.datetime:
    """The first time of a repeat that is later than ``after``, on the same clock on the wall as ``at`` (or ``wall``),
    worked out day by day, so a change of summer time doesn't move it."""
    wall = wall or wall_of(at)
    moment = at
    while moment <= after:
        day = moment.astimezone().date() + dt.timedelta(days=7 if repeat == "weekly" else 1)
        if repeat == "weekdays":
            while day.weekday() >= 5:
                day += dt.timedelta(days=1)
        moment = at_wall(day, wall)
    return moment


@dataclasses.dataclass
class Item:
    id: str
    kind: str  # reminder | task
    title: str  # what the reminder says, or the task's title
    at: dt.datetime  # the next time it is due
    repeat: str = ""
    prompt: str = ""  # a task's instructions
    agent: str = ""  # a task's agent: local or claude
    where: str = "local"  # the model that wrote it: local or cloud
    model: str = ""
    made: dt.datetime | None = None
    tries: int = 0
    retry_at: dt.datetime | None = None  # a task that couldn't start waits for this; ``at`` (the schedule's own time) never moves for it
    by: str = "june"  # who made it: june, or you (a later screen in the app)
    wall: str = ""  # a repeat's clock on the wall, "09:00", kept so one shifted by summer time once doesn't stay shifted
    kept: list[str] = dataclasses.field(default_factory=list)  # what was kept home from the model that wrote it (Claude), as it was then
    paused: bool = False  # jobs.py: it isn't due while this is on
    budget: dict | None = None  # jobs.py: {"per_day": n, "total": n}, the most runs it may have
    touched: list[str] = dataclasses.field(default_factory=list)  # the privacy categories of what the turn read from memory before writing it

    def wall_time(self) -> dt.time | None:
        try:
            return dt.time.fromisoformat(self.wall) if self.wall else None
        except ValueError:
            return None

    def line(self) -> dict:
        data = dataclasses.asdict(self)
        for name in ("at", "made", "retry_at"):
            data[name] = getattr(self, name).isoformat() if getattr(self, name) else None
        return data

    @classmethod
    def read(cls, saved: dict) -> Item:
        """An item from the file. Raises ValueError, KeyError or TypeError for one that isn't whole."""
        if saved["kind"] not in ("reminder", "task"):
            raise ValueError("kind")
        when = lambda text: (lambda t: t if t.tzinfo else t.astimezone())(dt.datetime.fromisoformat(text)) if text else None  # noqa: E731
        return cls(
            id=str(saved["id"]), kind=saved["kind"], title=str(saved["title"]), at=when(saved["at"]),
            repeat=saved.get("repeat") if saved.get("repeat") in REPEATS else "", prompt=str(saved.get("prompt") or ""),
            agent=str(saved.get("agent") or ""), where="cloud" if saved.get("where") == "cloud" else "local",
            model=str(saved.get("model") or ""), made=when(saved.get("made")), tries=int(saved.get("tries") or 0),
            retry_at=when(saved.get("retry_at")), by="you" if saved.get("by") == "you" else "june", wall=str(saved.get("wall") or ""),
            kept=[str(k) for k in saved["kept"]] if isinstance(saved.get("kept"), list) else [],
            paused=bool(saved.get("paused")), budget=saved["budget"] if isinstance(saved.get("budget"), dict) else None,
            touched=[str(k) for k in saved["touched"]] if isinstance(saved.get("touched"), list) else [],
        )


def when_words(moment: dt.datetime, now: dt.datetime) -> str:
    """A time for the person to read: "today at 14:30", "tomorrow at 09:00", "Thu Dec 3 at 09:00"."""
    moment, today = moment.astimezone(), now.astimezone().date()
    day = moment.date()
    if day == today:
        name = "today"
    elif day == today + dt.timedelta(days=1):
        name = "tomorrow"
    else:
        name = f"{clock.weekday(day)[:3]} {moment:%b} {moment.day}"
    return f"{name} at {moment:%H:%M}"


class Schedule:
    def __init__(self, state) -> None:
        self.state = state
        self._path = state.settings.server.data_dir / "schedule.json"
        self._job: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._swept = float("-inf")  # when the devices that wait were last looked at (``time.monotonic``)
        self.items: list[Item] = []
        self.fired: list[dict] = []  # reminders shown today, so their cards come back after a restart
        if state.real:
            self._load()
            self._sync_cards()

    # --- starting and stopping ---

    def start(self) -> None:
        if self._job is None and self.state.real:
            self._job = asyncio.get_running_loop().create_task(self._loop(), name="june-schedule")

    async def stop(self) -> None:
        job, self._job = self._job, None
        if job is not None:
            job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await job

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # one bad look never ends the loop
                log.exception("Looking at what is scheduled failed")
            await asyncio.sleep(POLL)

    # --- kept on disk ---

    @staticmethod
    def _whole(entry) -> bool:
        """Whether a reminder shown today, as kept in the file, has everything its card needs."""
        try:
            return all(isinstance(entry[k], str) for k in ("id", "title", "at", "card")) and bool(dt.datetime.fromisoformat(entry["at"]))
        except (KeyError, TypeError, ValueError):
            return False

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        skipped = 0
        for entry in saved.get("items") if isinstance(saved.get("items"), list) else []:
            try:
                self.items.append(Item.read(entry))
            except (ValueError, KeyError, TypeError, AttributeError):
                skipped += 1
        for entry in saved.get("fired") if isinstance(saved.get("fired"), list) else []:
            if self._whole(entry):
                self.fired.append(entry)
            else:
                skipped += 1
        if skipped:
            log.warning("Left out %s entries of the schedule that couldn't be read", skipped)  # the rest still run

    def _save(self) -> None:
        if not self.state.real:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            _write_private(self._path, json.dumps({"items": [item.line() for item in self.items], "fired": self.fired}))
        except OSError as problem:
            log.warning("Couldn't keep what is scheduled: %s", problem.strerror)

    # --- what the tools do ---

    def add(self, item: Item) -> Item:
        now = clock.now()
        if item.by == "june" and sum(1 for i in self.items if i.by == "june") >= MOST_BY_JUNE:
            raise ApiError(409, "conflict", f"{MOST_BY_JUNE} things June scheduled are waiting already. Cancel one first.")
        if len(self.items) >= MOST_ITEMS:
            raise ApiError(409, "conflict", f"{MOST_ITEMS} things are scheduled already. Cancel one first.")
        if item.at > now + MOST_AHEAD:
            raise ApiError(422, "invalid_request", "That is more than a year away.")
        if item.repeat and not item.wall:
            item.wall = f"{wall_of(item.at):%H:%M}"
        item.made = now
        self.items.append(item)
        self._save()
        return item

    def cancel(self, item_id: str) -> Item | None:
        found = next((item for item in self.items if item.id == item_id.strip()), None)
        if found is not None:
            self.items.remove(found)
            self._save()
        return found

    @staticmethod
    def new_id() -> str:
        return "sch_" + secrets.token_hex(3)

    # --- the cards on Today ---

    def _card(self, entry: dict) -> Card:
        return Card(
            id=entry["card"], kind="reminder", tag="Reminder", pebble="clay", title=entry["title"][:120], body=None,
            actions=[Action(id=f"act_reminder_{entry['id']}", label="Reply", kind="link", target="june://chat")],
            sources=[], created_at=dt.datetime.fromisoformat(entry["at"]),
        )

    def _sync_cards(self, now: dt.datetime | None = None) -> None:
        """Today has the reminders that came today and the drafts June wrote today, and no other day's."""
        today = (now or clock.now()).astimezone().date()
        self.fired = [e for e in self.fired if self._whole(e) and dt.datetime.fromisoformat(e["at"]).astimezone().date() == today]
        cards = self.state.today.cards
        keep = {e["card"] for e in self.fired}
        for card_id in [c for c in cards if (c.startswith(CARD_PREFIX) and c not in keep) or self._old_draft_card(cards[c], today)]:
            self.state.today.remove(card_id)
        for entry in self.fired:
            if entry["card"] not in cards:
                self.state.today.put(self._card(entry))
        for draft in self.state.drafts.all():  # drafts are kept across a restart, and so is the way to them
            if draft.updated_at.astimezone().date() == today and draft_card(draft).id not in cards:
                self.state.today.put(self.state.drafts.card(draft))

    @staticmethod
    def _old_draft_card(card: Card, today: dt.date) -> bool:
        return card.id.startswith(DRAFT_CARD) and card.created_at.astimezone().date() != today

    # --- the loop's step ---

    @staticmethod
    def _due(item: Item, now: dt.datetime) -> bool:
        return item.at <= now and (item.retry_at is None or item.retry_at <= now) and not item.paused

    def _look_at_devices(self) -> None:
        """A device that waits (for its owner's OK, or for the right to approve) is removed when its time has run out, whether or
        not it calls: looked at every ``SWEEP_EVERY`` seconds. It never keeps the schedule from what is due: a state that has no
        such look (a test's stand-in) or whose look fails is skipped."""
        sweep = getattr(self.state, "sweep_devices", None)
        if sweep is None or time.monotonic() - self._swept < SWEEP_EVERY:
            return
        self._swept = time.monotonic()
        try:
            sweep()
        except Exception as problem:  # noqa: BLE001 - the look is a bonus to the schedule's own work
            log.warning("Looking at the devices that wait failed (%s)", type(problem).__name__)

    async def tick(self, now: dt.datetime | None = None) -> list[str]:
        """Do what is due. Returns the ids that fired (for tests and the log)."""
        async with self._lock:
            now = now or clock.now()
            self._sync_cards(now)
            self.state.phone.sweep(now)  # a phone task nobody picked up in 7 days fails
            self._look_at_devices()
            done: list[str] = []
            for item in sorted((i for i in self.items if self._due(i, now)), key=lambda i: i.at):
                if item not in self.items:  # cancelled while an earlier one was starting
                    continue
                try:
                    if await self._step(item, now):
                        done.append(item.id)
                except asyncio.CancelledError:
                    raise
                except Exception as problem:  # one that can't be done never keeps the others from theirs
                    log.warning("A scheduled %s failed (%s)", item.kind, type(problem).__name__)
                    if item in self.items:
                        self._failed(item, now)
            return done

    async def _step(self, item: Item, now: dt.datetime) -> bool:
        if now - item.at > LATE[item.kind]:
            self._missed(item, now)
            return False
        jobs = getattr(self.state, "jobs", None)  # jobs.py keeps each job's budget and its runs
        if jobs is not None and (why := jobs.over_budget(item, now)):
            jobs.ran(item, "skipped", why)
            self._after(item, now)
            return False
        if item.kind == "reminder":
            self._remind(item, now)
            self._after(item, now)
            if jobs is not None:
                jobs.ran(item, "done", "Said it")
            return True
        return await self._start(item, now)

    def _after(self, item: Item, now: dt.datetime) -> None:
        """It was done: a repeat is set for its next time, anything else goes. Saved at once."""
        item.tries, item.retry_at = 0, None
        if item.repeat:
            item.at = next_time(item.at, item.repeat, now, item.wall_time())
        elif item in self.items:
            self.items.remove(item)
        self._save()

    def _failed(self, item: Item, now: dt.datetime) -> None:
        """It couldn't be done now: tried again after a while, then said. The time it was set for stays as it was, so
        a repeat doesn't drift and the limit on how late it may be keeps counting from the right time."""
        if item.tries >= TRIES:
            self._say(item, f"couldn't start {item.title[:100]}. the model wasn't ready")
            if (jobs := getattr(self.state, "jobs", None)) is not None:
                jobs.ran(item, "failed", "The model wasn't ready")
            self._after(item, now)
            return
        item.tries += 1
        item.retry_at = now + RETRY
        self._save()

    def tightened(self, item: Item) -> bool:
        """Whether your privacy settings got stricter for a cloud model since Claude wrote this: its words may hold what is
        now kept home, so they stay home too."""
        return item.where == "cloud" and self.state._tightened(self.state.cloud_brain(), set(item.kept))

    def _say(self, item: Item, text: str) -> None:
        where = "local" if self.tightened(item) else item.where  # what Claude may no longer see doesn't join what Claude reads
        self.state._june_says(
            text, message_id=f"{SCHEDULED}{secrets.token_hex(4)}", brain=SimpleNamespace(where=where, model=item.model or "june"),
            outside=self.state.outside.job(item.id),  # set up after reading outside text: it carries that taint
        )

    def _missed(self, item: Item, now: dt.datetime) -> None:
        """It was due while the server was off, and too long ago to be worth saying now."""
        self._say(item, f"i missed this while i was off: {item.title[:100]} ({when_words(item.at, now)})")
        if (jobs := getattr(self.state, "jobs", None)) is not None:
            jobs.ran(item, "skipped", "June was off")
        log.info("A scheduled %s was too late to run", item.kind)
        self._after(item, now)

    async def _start(self, item: Item, now: dt.datetime) -> bool:
        if self.state.gate.paused:
            return False  # it waits, still due: it starts once June is resumed, or says it was missed if that is too late
        if self.tightened(item):  # a task Claude wrote under looser settings doesn't start under stricter ones
            self._say(item, f"stopped {item.title[:100]} because your privacy settings changed")
            self._after(item, now)
            return False
        agent = next((a for a in self.state.agents() if a.id == item.agent), None)
        if agent is None or not agent.ready:
            self._failed(item, now)  # no model right now (or the cloud was turned off)
            return False
        before = dataclasses.replace(item)
        self._after(item, now)  # set for its next time (or taken off) and saved BEFORE it starts: a stop in between can't start it twice
        try:
            task = self.state.start_task(item.title, agent, item.prompt, trigger="schedule", source=item.id)
            if (jobs := getattr(self.state, "jobs", None)) is not None:
                jobs.ran(item, "running", task_id=getattr(task, "id", None))
        except ApiError as problem:
            log.info("A scheduled task didn't start: %s", problem.message)
            self.items = [before if i.id == before.id else i for i in self.items]  # put back as it was
            if not any(i.id == before.id for i in self.items):
                self.items.append(before)
            self._failed(before, now)
            return False
        self._say(item, f"started a task you scheduled: {item.title[:100]}")
        return True

    def _remind(self, item: Item, now: dt.datetime) -> None:
        number = secrets.token_hex(4)
        self._say(item, f"reminder: {item.title}")
        entry = {"id": item.id, "title": item.title, "at": now.isoformat(), "card": f"{CARD_PREFIX}{number}"}
        self.fired.append(entry)
        self.state.today.put(self._card(entry))
        # And a push, when the app is closed: the words the owner (or June, for them) set, unless they may not leave home.
        self.state.notifier.notify(
            Note(kind="reminders", key=entry["card"], title=item.title, body="Reminder", card_id=entry["card"],
                 # Its words may come from what stays home (a fact from Messages, say, read in the turn that set it).
                 private=self.state.notifier.is_private(categories=("task", *item.touched), text=item.title),
                 categories=("task", *item.touched))
        )

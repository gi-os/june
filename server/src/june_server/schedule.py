"""Things June was asked to do later: a reminder at a time, or a Desk task at a time or on a repeat.

Nothing like this existed. Check-ins are June looking at your day by herself (``checkins.py``) and a Desk task
starts when it is made (``tasks.py``), so this adds the one missing piece, a list of what is due and a loop that
looks at it every half minute. It reuses what is there for the rest:

- a **reminder** comes as a chat message and a card on Today, like a check-in, and always arrives: it does not ask
  a model whether it is worth saying;
- a **task** starts as any Desk task does (``State.start_task``), with the same approvals: a step that needs your
  OK waits for it, whoever started the task.

The list is kept in ``<data_dir>/schedule.json`` so it survives a restart. A repeat is daily, on weekdays or
weekly, never more often. A time that passed while the server was off fires once when it is back (a reminder up to
a day late, a task up to two hours late) and is then set for its next time; older ones are dropped and said so.
Anything that fires says in the chat that it was scheduled, so nothing starts out of the blue.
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
from types import SimpleNamespace

from . import clock
from .checkins import _write_private
from .errors import ApiError
from .models import Action, Card

log = logging.getLogger("june.schedule")

REPEATS = ("daily", "weekdays", "weekly")
MOST_ITEMS = 30
MOST_AHEAD = dt.timedelta(days=366)
POLL = 30.0  # seconds between looks at what is due
LATE = {"reminder": dt.timedelta(days=1), "task": dt.timedelta(hours=2)}  # how late one may still fire
RETRY = dt.timedelta(minutes=5)  # a task that couldn't start (no model right now) is tried again after this
CARD_PREFIX = "card_reminder_"
DRAFT_CARD_PREFIX = "card_draft_"
MOST_TEXT = 200
MOST_PROMPT = 4000

_RELATIVE = re.compile(r"^in\s+(\d+)\s*(minute|minutes|min|mins|hour|hours|h|day|days)$", re.IGNORECASE)
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLOCK = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", re.IGNORECASE)
_UNIT = {"m": "minutes", "h": "hours", "d": "days"}

HOW_TO_SAY_WHEN = "Say when as a date and time like 2026-12-03 09:00, a time like 09:00, or like in 30 minutes."


def parse_when(text: str, now: dt.datetime) -> dt.datetime | None:
    """A time from words a model can write, in the server's timezone. A time of day with no date is the next
    time it is that o'clock; a date with no time is nine in the morning. None when it isn't one of these."""
    said = " ".join(str(text or "").split())
    if not said:
        return None
    relative = _RELATIVE.match(said)
    if relative:
        unit = _UNIT[relative[2][0].lower()]
        return (now + dt.timedelta(**{unit: int(relative[1])})).replace(second=0, microsecond=0)
    clock_time = _CLOCK.match(said)
    if clock_time:
        hour, minute, half = int(clock_time[1]), int(clock_time[2] or 0), (clock_time[3] or "").lower()
        if half:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if half == "pm" else 0)
        if hour > 23 or minute > 59:
            return None
        moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return moment if moment > now else moment + dt.timedelta(days=1)
    try:
        if _DAY.match(said):  # a day alone (Python would read it as midnight)
            moment = dt.datetime.combine(dt.date.fromisoformat(said), dt.time(9, 0))
        else:
            moment = dt.datetime.fromisoformat(said.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(now.tzinfo) if moment.tzinfo else moment.replace(tzinfo=now.tzinfo)


def next_time(at: dt.datetime, repeat: str, after: dt.datetime) -> dt.datetime:
    """The first time of a repeat that is later than ``after``, at the same hour as ``at`` (the clock on the wall, so
    a change of summer time doesn't move it)."""
    moment = at
    while moment <= after:
        day = moment.date() + dt.timedelta(days=7 if repeat == "weekly" else 1)
        if repeat == "weekdays":
            while day.weekday() >= 5:
                day += dt.timedelta(days=1)
        moment = dt.datetime.combine(day, at.time(), tzinfo=at.tzinfo)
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

    def line(self) -> dict:
        data = dataclasses.asdict(self)
        data["at"] = self.at.isoformat()
        data["made"] = self.made.isoformat() if self.made else None
        return data

    @classmethod
    def read(cls, saved: dict) -> Item:
        at = dt.datetime.fromisoformat(saved["at"])
        made = saved.get("made")
        return cls(
            id=str(saved["id"]), kind=saved["kind"], title=str(saved["title"]), at=at if at.tzinfo else at.astimezone(),
            repeat=saved.get("repeat") if saved.get("repeat") in REPEATS else "", prompt=str(saved.get("prompt") or ""),
            agent=str(saved.get("agent") or ""), where="cloud" if saved.get("where") == "cloud" else "local",
            model=str(saved.get("model") or ""), made=dt.datetime.fromisoformat(made) if made else None, tries=int(saved.get("tries") or 0),
        )


def when_words(moment: dt.datetime, now: dt.datetime) -> str:
    """A time for the person to read: "today at 14:30", "tomorrow at 09:00", "Thu Dec 3 at 09:00"."""
    day = moment.date()
    if day == now.date():
        name = "today"
    elif day == now.date() + dt.timedelta(days=1):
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

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for entry in saved.get("items", []) if isinstance(saved, dict) else []:
            try:
                self.items.append(Item.read(entry))
            except (ValueError, KeyError, TypeError):
                continue
        for entry in saved.get("fired", []) if isinstance(saved, dict) else []:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str) and isinstance(entry.get("title"), str):
                self.fired.append(entry)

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
        if len(self.items) >= MOST_ITEMS:
            raise ApiError(409, "conflict", f"{MOST_ITEMS} things are scheduled already. Cancel one first.")
        if item.at > now + MOST_AHEAD:
            raise ApiError(422, "invalid_request", "That is more than a year away.")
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
        """Today has the reminders that came today, and no other day's (and no old draft cards)."""
        today = (now or clock.now()).date()
        self.fired = [e for e in self.fired if dt.datetime.fromisoformat(e["at"]).astimezone().date() == today]
        cards = self.state.today.cards
        keep = {e["card"] for e in self.fired}
        for card_id in [c for c in cards if (c.startswith(CARD_PREFIX) and c not in keep) or self._old_draft_card(cards[c], today)]:
            self.state.today.remove(card_id)
        for entry in self.fired:
            if entry["card"] not in cards:
                self.state.today.put(self._card(entry))

    @staticmethod
    def _old_draft_card(card: Card, today: dt.date) -> bool:
        return card.id.startswith(DRAFT_CARD_PREFIX) and card.created_at.astimezone().date() != today

    # --- the loop's step ---

    async def tick(self, now: dt.datetime | None = None) -> list[str]:
        """Do what is due. Returns the ids that fired (for tests and the log)."""
        async with self._lock:
            now = now or clock.now()
            self._sync_cards(now)
            done: list[str] = []
            for item in sorted((i for i in self.items if i.at <= now), key=lambda i: i.at):
                if item not in self.items:  # cancelled while an earlier one was starting
                    continue
                if now - item.at > LATE[item.kind]:
                    self._missed(item, now)
                    continue
                if await self._fire(item, now):
                    done.append(item.id)
                    self._after(item, now)
                elif item.tries >= 3:
                    self._give_up(item, now)
                else:
                    item.tries += 1
                    item.at = now + RETRY
                    self._save()
            return done

    def _after(self, item: Item, now: dt.datetime) -> None:
        if item.repeat:
            item.at, item.tries = next_time(item.at, item.repeat, now), 0
        else:
            self.items.remove(item)
        self._save()

    def _say(self, item: Item, text: str) -> None:
        self.state._june_says(text, brain=SimpleNamespace(where=item.where, model=item.model or "june"))

    def _missed(self, item: Item, now: dt.datetime) -> None:
        """It was due while the server was off, and too long ago to be worth saying now."""
        self._say(item, f"i missed this while i was off: {item.title[:100]} ({when_words(item.at, now)})")
        log.info("A scheduled %s was too late to run", item.kind)
        self._after(item, now)

    def _give_up(self, item: Item, now: dt.datetime) -> None:
        self._say(item, f"couldn't start {item.title[:100]}. the model wasn't ready")
        self._after(item, now)

    async def _fire(self, item: Item, now: dt.datetime) -> bool:
        if item.kind == "reminder":
            self._remind(item, now)
            return True
        agent = next((a for a in self.state.agents() if a.id == item.agent), None)
        if agent is None or not agent.ready:
            return False  # no model right now (or the cloud was turned off): tried again soon, and then said
        try:
            self.state.start_task(item.title, agent, item.prompt)
        except ApiError as problem:
            log.info("A scheduled task didn't start: %s", problem.message)
            return False
        self._say(item, f"started a task you scheduled: {item.title[:100]}")
        return True

    def _remind(self, item: Item, now: dt.datetime) -> None:
        number = secrets.token_hex(4)
        self._say(item, f"reminder: {item.title}")
        entry = {"id": item.id, "title": item.title, "at": now.isoformat(), "card": f"{CARD_PREFIX}{number}"}
        self.fired.append(entry)
        self.state.today.put(self._card(entry))

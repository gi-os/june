"""June watches her brain: the model server at home (docs/self-repair.md, the model box cases).

The model box can drop off the network while this server stays up and healthy, so nothing outside looks wrong.
The watch knows, and says so:

- **Is it there?** Every ``EVERY`` seconds it asks the model server for its models (``GET /models``). That never
  loads a model and costs the box nothing, so it is safe to do while the box is down or busy.
- **How long does a first word take?** Each request June sends the box is timed to its first streamed piece
  (reasoning counts), with the model it asked for. Many model servers keep one model loaded at a time, so a request
  for the other one waits while it loads. A first word slower than ``SLOW_SWITCH`` right after another model is
  remembered as a slow switch; ``june doctor`` and ``june selftest`` name the fix (``switch_note``).
- **Telling you.** After ``TELL_AFTER`` with no answer from the box: one Today card and one chat line in June's
  name, written by the server, once. When it's back: one line, and the card goes. ``on_news`` is the hook for a
  push (see ``notify``). ``/status`` stays the one place that says what the box is (``probe.Probes``): each look
  goes to it (``saw_gpu``), so its ``since`` is the box's real last answer even with the app closed, and when it
  calls the box asleep, its fix is the one the card gives.
- **What was missed.** A message whose turn failed because the box was down is answered when it's back, oldest
  first, each marked late, at most ``MOST_LATE`` of them and none older than ``LATE_WINDOW``. Not one whose turn
  had already used a tool: answering it again could do the same thing twice (a second reminder, say).
- **No reply never looks like nothing.** A chat turn whose model request has no first piece after
  ``FIRST_WORD_WAIT`` gets a line saying why ("loading the model, about a minute"). After ``LOOK_AGAIN_AFTER``
  the watch looks whether the box is there at all, and if it isn't, the turn ends at once with a reason instead
  of waiting for the request to time out.

It never sends the box a request of its own to keep a model warm: with one model loaded at a time, that would
make the two models fight. It warms the chat model only when the box comes back, and when you open the chat
while the box last served the other model and nothing has used that one for a while (``chat_opened``).

What it knows is kept in ``<data_dir>/brain.json``: down since, told, the messages to answer, the slow switches
and recent first-word times. Message ids and model names only, never what a message says.

It also tells a policy file the gate can't read apart from a missing model (``look_at_policy``). Since the gate
(#140), such a file (a name the Sentinel doesn't know, bad JSON) makes June refuse everything, reading included,
while the server and the model are fine: up, answering, and unable to do anything. It has its own card and line.
A log she can't write stops her acting too (reading still works), and is told the same way (``look_at_log``): one card
and one line, and one more when it can be written again. ``look_at_gate`` looks at both at once, which a Desk task that
stopped for either calls so the owner doesn't wait for the next look.

The model box is watched on a home server with a model at home; the policy on any home server. With sample data
it does nothing and every method passes straight through.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import datetime as dt
import json
import logging
import os
import statistics
import tempfile
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import clock
from .brain import WATCHES, ModelError, SettingsChanged
from .models import Action, Card, Message, ToolLine
from .probe import look_at
from .threads import MAIN, late_answer_id

log = logging.getLogger("june.brain")

FILE = "brain.json"
CARD_ID = "card_brain_down"
POLICY_CARD = "card_policy_stuck"
POLICY_FILE = "sentinel.json"  # the Sentinel's own name for it
LOG_CARD = "card_log_stuck"
LOG_FILE = "audit.jsonl"
# What the server writes in the chat starts like a check-in's id: that's what the app takes in when it refreshes
# the chat without a full reload (AppStore.refreshChatCheckIns). Message ids are otherwise opaque.
SAID_PREFIX = "msg_checkin_brain_"  # and a late answer's, threads.LATE_PREFIX
EVERY = 60.0  # seconds between looks at the model server
FIRST_LOOK = 20.0  # seconds after the server starts
LOOK_SECONDS = 5.0  # how long one look waits for an answer
QUICK_LOOK_SECONDS = 3.0  # a look while you wait for a reply
TELL_AFTER = dt.timedelta(minutes=3)  # gone this long before you're told: a restart of the box is not news
FIRST_WORD_WAIT = 4.0  # a chat turn with no first piece from the model after this says why
LOOK_AGAIN_AFTER = 10.0  # and after this, looks whether the box is there at all
SLOW_SWITCH = 15.0  # a first word slower than this, right after another model, is a model swap
WARM_SECONDS = 180.0  # how long warming the chat model may take (loading a large model can take a minute)
OTHER_MODEL_IN_USE = dt.timedelta(minutes=2)  # the other model was used this recently: a call, say. Leave it loaded
WARM_GAP = dt.timedelta(minutes=5)  # at most one warm-up when the chat opens per this long
MOST_LATE = 3  # messages answered late when the box is back
MOST_TRIES = 3  # a missed message the model fails on this many times is left alone
LATE_WINDOW = dt.timedelta(hours=24)  # older than this, a missed message is left alone
KEPT_SAMPLES = 20  # first-word times kept per model
KEPT_SWITCHES = 20
NOTE_DAYS = 7  # how far back doctor and selftest look for slow switches

SWITCH_FIX = "keep both models loaded on the model server, or set fast_model to the same model as main_model in [machines.gpu]"


class NoBox(ModelError):
    """The model server stopped answering while a turn waited for it."""


@dataclass
class Asked:
    """One request June sent the model server."""

    model: str
    started: float  # time.monotonic()
    other: str | None  # the model the box answered with before, when it was another one
    streamed: bool
    first: float | None = None  # seconds to the first piece (the whole answer, for a request that isn't streamed)
    done: bool = False
    turn: object | None = None  # the chat turn that sent it (``watching``), if one did


# The chat turn a request to the model belongs to. Threads answer at the same time (contract 0.11), so a turn
# watches only its own requests: another thread's first word says nothing about this one's.
_turn: contextvars.ContextVar[object | None] = contextvars.ContextVar("june_chat_turn", default=None)


def said(moment: dt.datetime, now: dt.datetime | None = None) -> str:
    """A time the way you'd text it: "4:02 am", "4:02 am yesterday", "4:02 am Mon"."""
    local, now = moment.astimezone(), (now or clock.now()).astimezone()
    text = f"{local.hour % 12 or 12}:{local.minute:02d} {'am' if local.hour < 12 else 'pm'}"
    days = (now.date() - local.date()).days
    if days == 1:
        return f"{text} yesterday"
    if days > 1:
        return f"{text} {local:%a}"
    return text


def about(seconds: float) -> str:
    if seconds < 45:
        return f"about {max(5, round(seconds / 5) * 5)} s"
    if seconds < 90:
        return "about a minute"
    return f"about {round(seconds / 60)} min"


def _parse(value: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def read_file(data_dir: Path) -> dict:
    """What the watch kept, or ``{}``. Never raises: a file that doesn't read is the same as none."""
    try:
        saved = json.loads((Path(data_dir) / FILE).read_text())
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def slow_switches(saved: dict, now: dt.datetime | None = None, days: int = NOTE_DAYS) -> list[dict]:
    since = (now or clock.now()) - dt.timedelta(days=days)
    found = []
    for switch in saved.get("switches") or []:
        at = _parse(switch.get("at")) if isinstance(switch, dict) else None
        if at is not None and at >= since and isinstance(switch.get("seconds"), (int, float)):
            found.append(switch)
    return found


def switch_note(data_dir: Path, now: dt.datetime | None = None) -> str | None:
    """One line for ``june doctor`` and ``june selftest`` when the server saw slow model switches this week."""
    found = slow_switches(read_file(data_dir), now)
    if not found:
        return None
    worst = max(switch["seconds"] for switch in found)
    times = "once" if len(found) == 1 else f"{len(found)} times"
    return (
        f"the first answer after a switch of models took up to {worst:.0f} s ({times} in {NOTE_DAYS} days): "
        "the model server is unloading one model to load the other"
    )


def first_words(data_dir: Path) -> dict[str, float]:
    """The median seconds to a first word per model, from what the server saw."""
    samples = read_file(data_dir).get("first_words") or {}
    return {
        model: statistics.median(times)
        for model, times in samples.items()
        if isinstance(times, list) and times and all(isinstance(t, (int, float)) for t in times)
    }


class BrainWatch:
    def __init__(self, state, look: Callable = look_at) -> None:
        self.state = state
        gpu = state.settings.gpu
        self.url = "" if state.on_claude else (gpu.base_url or "").rstrip("/")  # one way to write the same box
        self.main = gpu.main_model
        self.real = bool(state.real)
        self.active = bool(self.real and self.url)  # the model box is watched; the policy is whenever real
        self.look = look
        self.on_news: Callable[[str, str, str | None], None] | None = None  # (key, title, body): a push, once #119 lands
        # /status (probe.Probes, set by app.py): each look goes to it, so it knows when the box really last answered,
        # and its fix line for the box ("asleep") is the one the card gives.
        self.status = None
        self.fix: str | None = None
        # Here, so a test can make them short.
        self.every, self.first_look = EVERY, FIRST_LOOK
        self.tell_after, self.first_word_wait, self.look_again_after = TELL_AFTER, FIRST_WORD_WAIT, LOOK_AGAIN_AFTER
        self.slow_switch = SLOW_SWITCH
        self.path = state.settings.server.data_dir / FILE
        self._lock = threading.Lock()  # requests are timed on the model's own threads
        self._recent: deque[Asked] = deque(maxlen=50)
        self.loaded: str | None = None  # the model the box last answered with
        self._used: dict[str, dt.datetime] = {}  # when each model last answered
        self._warmed: dt.datetime | None = None
        self._dirty = False
        self._job: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._recovering: asyncio.Task | None = None
        self._jobs: set[asyncio.Task] = set()
        self._tries: dict[str, int] = {}  # failed late answers, per missed message
        self._acted: dict[str, None] = {}  # chat turns that used a tool: never answered again
        saved = read_file(state.settings.server.data_dir) if self.real else {}
        # An outage counts only for the box watched now: after a switch to Claude, or to another model server,
        # the old card would come back and promise answers that nobody will send.
        same_box = self.active and str(saved.get("url") or "").rstrip("/") == self.url
        box = saved if same_box else {}
        self.down_since = _parse(box.get("down_since"))
        self.last_ok = _parse(box.get("last_ok"))
        self.told = bool(box.get("told")) and self.down_since is not None
        self.missed: list[str] = [i for i in box.get("missed") or [] if isinstance(i, str)]
        self._dirty = bool(saved) and not same_box and any(saved.get(key) for key in ("down_since", "told", "missed"))
        self.policy_problem: str | None = saved.get("policy_problem") if isinstance(saved.get("policy_problem"), str) else None
        self.log_problem: str | None = saved.get("log_problem") if isinstance(saved.get("log_problem"), str) else None
        self.switches: list[dict] = [s for s in saved.get("switches") or [] if isinstance(s, dict)][-KEPT_SWITCHES:]
        samples = saved.get("first_words") or {}
        self.samples: dict[str, list[float]] = {
            str(model): [float(t) for t in times if isinstance(t, (int, float))][-KEPT_SAMPLES:]
            for model, times in (samples.items() if isinstance(samples, dict) else [])
            if isinstance(times, list)
        }
        if self.active:
            WATCHES[self.url.rstrip("/")] = self  # model clients made from now on find it (a Desk agent's)
            for model in (state.local_brain, state.fast_brain):
                if model is not None and hasattr(model, "watch"):
                    model.watch = self

    # --- starting and stopping ---

    def start(self) -> None:
        if not self.real or self._job is not None:
            return
        self._loop = asyncio.get_running_loop()
        if self.told:
            self._show_card()  # a restart in the middle of an outage: the card comes back, nothing is said twice
        if self.policy_problem:
            self.state.today.put(self._policy_card(self.policy_problem))
        if self.log_problem:
            self.state.today.put(self._log_card(self.log_problem))
        self._job = self._loop.create_task(self._looking())

    async def stop(self) -> None:
        if self.active and WATCHES.get(self.url.rstrip("/")) is self:
            del WATCHES[self.url.rstrip("/")]  # a stopped server's watch times nothing more
        jobs = [job for job in (self._job, self._recovering, *self._jobs) if job is not None]
        self._job = self._recovering = None
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._save(only_if_changed=True)

    async def _looking(self) -> None:
        await asyncio.sleep(self.first_look)
        while True:
            try:
                if self.active:
                    await self.look_now()
                self.look_at_gate()
                self._save(only_if_changed=True)
            except Exception:
                log.exception("Couldn't look at the model server")
            await asyncio.sleep(self.every)

    # --- what the model tells it (called by brain.LocalModel, on its threads) ---

    def asked(self, model: str, streamed: bool) -> Asked:
        with self._lock:
            ask = Asked(model, time.monotonic(), self.loaded if self.loaded not in (None, model) else None, streamed, turn=_turn.get())
            self._recent.append(ask)
        return ask

    def answered(self, ask: Asked) -> None:
        """The first piece of an answer came (or the whole answer, for a request that isn't streamed)."""
        if ask.first is not None:
            return
        with self._lock:
            ask.first = time.monotonic() - ask.started
            self.loaded = ask.model
            now = clock.now()
            self._used[ask.model] = now
            self.last_ok = now
            if ask.streamed and ask.other is not None and ask.first >= self.slow_switch:
                self.switches = [*self.switches, {"at": now.isoformat(), "from": ask.other, "to": ask.model, "seconds": round(ask.first, 1)}][-KEPT_SWITCHES:]
                log.warning("The model server took %.0f s to answer with %s after %s: it swapped models", ask.first, ask.model, ask.other)
            elif ask.streamed and ask.other is None:
                self.samples[ask.model] = [*self.samples.get(ask.model, []), round(ask.first, 2)][-KEPT_SAMPLES:]
            self._dirty = True

    def ended(self, ask: Asked) -> None:
        ask.done = True

    # --- is the box there ---

    def watches(self, brain) -> bool:
        return self.active and brain is not None and brain is self.state.local_brain

    async def look_now(self, quick: bool = False) -> bool:
        """Look at the model server now. True when it answers. A change is acted on: told, or back."""
        fix = self.fix
        seen = await asyncio.to_thread(self._look, quick)
        now = clock.now()
        if seen.state != "down":  # "loading" and "needs key" are a box that answers
            self.last_ok = now
            if (self.down_since is not None or self.missed) and (self._recovering is None or self._recovering.done()):
                self._recovering = asyncio.get_running_loop().create_task(self._recover())
            return True
        if self.down_since is None:
            self.down_since = now
            self._save()
            log.warning("The model server at %s doesn't answer", self.url)
        elif not self.told and now - self.down_since >= self.tell_after:
            self._tell_down()
        elif self.told and self.fix != fix:
            self._show_card()  # status has a fix for it now (the box went quiet long enough to look asleep)
        return False

    def _look(self, quick: bool):
        seen = self.look(self.url, QUICK_LOOK_SECONDS if quick else LOOK_SECONDS)
        if self.status is not None and not quick:  # a quick look's short wait proves less: status doesn't take it
            self.fix = self.status.saw_gpu(seen).fix
        return seen

    def _gone_since(self) -> dt.datetime:
        return self.last_ok if self.last_ok is not None and (self.down_since is None or self.last_ok <= self.down_since) else self.down_since or clock.now()

    # --- telling you ---

    def _card(self) -> Card:
        return Card(
            id=CARD_ID,
            kind="home_lab",
            tag="Home lab",
            pebble="clay",
            title="June can't think right now",
            body=f"The model box hasn't answered since {said(self._gone_since())}. {self.fix + ' ' if self.fix else ''}What you send now gets an answer when it's back.",
            actions=[Action(id="act_brain_chat", label="Open chat", kind="link", target="june://chat")],
            sources=[],
            created_at=self.down_since or clock.now(),
        )

    def _show_card(self) -> None:
        self.state.today.put(self._card())

    def _say(self, text: str, prefix: str = SAID_PREFIX, thread: str = MAIN) -> Message:
        """A line in the chat in June's name, written by the server: no model wrote it, so ``model`` is empty."""
        message = Message(
            id=f"{prefix}{uuid4().hex}", role="june", text=text, created_at=clock.now(), where="local",
            memory=[], tools=[], skills=[], model="",
        )
        self.state.keep(message, thread)
        return message

    def notify(self, key: str, title: str, body: str | None) -> None:
        """Hand the news to a push, when there is one. #119's ``Notifier`` wires it as a ``needs_you`` note:
        ``state.brain_watch.on_news = lambda key, title, body: state.notifier.notify(Note(kind="needs_you",
        key=f"brain:{key}", title=title, body=body, link="june://chat", card_id=CARD_ID))``."""
        if self.on_news is not None:
            try:
                self.on_news(key, title, body)
            except Exception:
                log.exception("Couldn't hand on the news about the model server")

    def _tell_down(self) -> None:
        self.told = True
        self._save()
        since = said(self._gone_since())
        self._show_card()
        self._say(f"i can't think right now: the model box hasn't answered since {since}. i'll answer what you send once it's back")
        self.notify("down", "June can't think right now", f"The model box hasn't answered since {since}." + (f" {self.fix}" if self.fix else ""))
        log.warning("Told you the model server is down")

    # --- the policy file ---

    def _policy_card(self, why: str) -> Card:
        return Card(
            id=POLICY_CARD,
            kind="home_lab",
            tag="Home lab",
            pebble="clay",
            title="June can't act right now",
            body=f"Her policy file ({POLICY_FILE}) isn't valid: {why}. She can still talk, but does nothing, reading included, until it's fixed.",
            actions=[],
            sources=[],
            created_at=clock.now(),
        )

    def look_at_policy(self) -> None:
        """The gate's policy file, as the gate reads it. One it can't read stops June, reading included: say so
        once, apart from the model box, and once more when it reads again."""
        gate = getattr(self.state, "gate", None)
        try:
            problem = gate.sentinel.summary().get("policy_problem") if gate is not None else None
        except Exception:
            log.exception("Couldn't look at the policy file")
            return
        why = str(problem)[:160] if problem else None
        if why and not self.policy_problem:
            self.policy_problem = why
            self._save()
            self.state.today.put(self._policy_card(why))
            self._say(f"i can talk, but i can't do anything right now, not even read: my policy file isn't valid ({why}). i'll pick it up as soon as it's fixed")
            self.notify("policy", "June can't act right now", f"Her policy file ({POLICY_FILE}) isn't valid.")
            log.warning("Told you the policy file stops June: %s", why)
        elif not why and self.policy_problem:
            self.policy_problem = None
            self._save()
            self.state.today.remove(POLICY_CARD)
            self._say("my policy file reads again, so i can do things again")

    # --- the log ---

    def _log_card(self, why: str) -> Card:
        return Card(
            id=LOG_CARD,
            kind="home_lab",
            tag="Home lab",
            pebble="clay",
            title="June can't act right now",
            body=f"Her log ({LOG_FILE}) can't be written: {why}. She can still talk and look things up, but does nothing else until it's fixed.",
            actions=[],
            sources=[],
            created_at=clock.now(),
        )

    def look_at_log(self) -> None:
        """The gate's log, as the gate sees it. A log she can't write stops June acting (reading still works): say so
        once, apart from the model box and the policy file, and once more when it can be written again."""
        gate = getattr(self.state, "gate", None)
        try:
            problem = gate.sentinel.log_problem() if gate is not None else ""
        except Exception:
            log.exception("Couldn't look at the log")
            return
        why = str(problem)[:160] if problem else None
        if why and not self.log_problem:
            self.log_problem = why
            self._save()
            self.state.today.put(self._log_card(why))
            self._say(f"I can talk, but I can't act right now because I can't write my log ({why}). I'll pick it up as soon as it's fixed.")
            self.notify("log", "June can't act right now", "Her log can't be written.")
            log.warning("Told you the log stops June: %s", why)
        elif not why and self.log_problem:
            self.log_problem = None
            self._save()
            self.state.today.remove(LOG_CARD)
            self._say("I can write my log again, so I can act again.")

    def look_at_gate(self) -> None:
        """Both things that can stop June on their own, her policy file and her log: look at them now, not at the next look."""
        if not self.real:
            return
        try:
            self.look_at_policy()
            self.look_at_log()
        except Exception:
            log.exception("Couldn't tell you what stops June")

    def _down_words(self) -> str:
        """What the app is told when a message can't be answered because the box is down."""
        return f"The model box hasn't answered since {said(self._gone_since())}. June will answer this when it's back."

    # --- a chat turn ---

    def _miss(self, message: Message | None) -> None:
        if message is not None and message.id not in self.missed:
            self.missed.append(message.id)
            self._save()

    async def before_turn(self, asked: Message | None, brain) -> str | None:
        """Why a chat turn can't run now, or None to go ahead. Only after you've been told the box is gone: until
        then a turn tries, and ``watching`` ends it quickly if the box doesn't answer."""
        if not self.watches(brain) or not self.told:
            return None
        if await self.look_now(quick=True):
            return None
        self._miss(asked)
        return self._down_words()

    async def failed_turn(self, asked: Message | None, brain, problem: Exception) -> str:
        """What the app is told when the model failed a turn. If the box is gone, the message is answered later,
        unless the turn had used a tool: then it isn't, since that could do the same thing twice."""
        acted = asked is not None and asked.id in self._acted
        if asked is not None:
            self._acted.pop(asked.id, None)
        if isinstance(problem, SettingsChanged):
            return str(problem)  # not the box: nothing to answer later
        if self.watches(brain) and (isinstance(problem, NoBox) or not await self.look_now(quick=True)):
            if acted:
                return f"The model box stopped answering in the middle of this, at {said(clock.now())}. Some of it may be done: ask again when it's back."
            self._miss(asked)
            return self._down_words()
        return self.state.model_down(brain, problem)

    def _latest(self, since: float, turn: object) -> Asked | None:
        with self._lock:
            return next((ask for ask in reversed(self._recent) if ask.started >= since and ask.turn is turn), None)

    def why_waiting(self, ask: Asked) -> str:
        if ask.other is not None:
            took = [s["seconds"] for s in self.switches if s.get("to") == ask.model]
            return f"loading the model, {about(took[-1])}" if took else "loading the model, this can take a minute"
        return "waiting for the model box"

    async def watching(self, items: AsyncIterator, brain, asked: Message | None = None) -> AsyncIterator:
        """The turn's items as they come. While the model hasn't started answering, a line after
        ``first_word_wait`` says why, and after ``look_again_after`` a box that doesn't answer ends the turn
        (``NoBox``). The turn runs in a task of its own, so nothing in it is cut off by these waits."""
        if not self.watches(brain):
            async for item in items:
                yield item
            return
        queue: asyncio.Queue = asyncio.Queue()
        end = object()

        async def pump() -> None:
            try:
                async for item in items:
                    queue.put_nowait(item)
            except Exception as problem:
                queue.put_nowait(problem)
            finally:
                queue.put_nowait(end)

        began, mine = time.monotonic(), object()
        context = contextvars.copy_context()
        context.run(_turn.set, mine)  # the requests the turn sends are its own (``asked``)
        job = asyncio.get_running_loop().create_task(pump(), context=context)
        waiting, told, looked = True, False, False
        try:
            while True:
                try:
                    item = await (asyncio.wait_for(queue.get(), 0.25) if waiting else queue.get())
                except TimeoutError:
                    ask = self._latest(began, mine)
                    if ask is None:
                        continue  # not at the model yet (memory, skills)
                    if ask.first is not None:
                        waiting = False  # it's answering: thinking out loud or writing. Nothing to say
                        continue
                    waited = time.monotonic() - ask.started
                    if not told and waited >= self.first_word_wait:
                        told = True
                        yield "tool", ToolLine(summary=self.why_waiting(ask))
                    if not looked and waited >= self.look_again_after:
                        looked = True
                        if not await self.look_now(quick=True):
                            job.cancel()
                            await asyncio.gather(job, return_exceptions=True)
                            raise NoBox("the model box doesn't answer")
                    continue
                if item is end:
                    return
                if isinstance(item, Exception):
                    raise item
                if asked is not None and item[0] in ("tool", "proposal"):
                    self._acted[asked.id] = None  # for failed_turn
                    while len(self._acted) > 100:
                        self._acted.pop(next(iter(self._acted)))
                yield item
        finally:
            if not job.done():
                job.cancel()

    def chat_opened(self) -> None:
        """You opened the chat. If the box last served the other model and nothing has used it for a while (no
        call going on), load the chat model now, so your first message doesn't wait for it. Called from the
        route's thread."""
        if self._loop is None or self.down_since is not None or self.loaded in (None, self.main):
            return
        now = clock.now()
        other_used = self._used.get(self.loaded)
        if other_used is not None and now - other_used < OTHER_MODEL_IN_USE:
            return
        if self._warmed is not None and now - self._warmed < WARM_GAP:
            return
        with self._lock:
            if any(ask.first is None and not ask.done for ask in self._recent):
                return  # the box is busy: a warm-up would only wait behind it
        self._warmed = now
        self._loop.call_soon_threadsafe(self._later, self._warm())

    async def _warm(self) -> bool:
        brain = self.state.local_brain
        if brain is None:
            return False
        try:
            await asyncio.wait_for(brain.call([{"role": "user", "content": "hi"}], max_tokens=1), WARM_SECONDS)
        except (ModelError, TimeoutError) as problem:
            log.info("Couldn't warm the chat model: %s", problem)
            return False
        return True

    def _later(self, work) -> None:
        job = asyncio.get_running_loop().create_task(work)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    # --- back ---

    async def _recover(self) -> None:
        """The box answers again: load the chat model, say so if you were told it was gone, then answer what was
        missed. If the chat model doesn't load, the box isn't really back: the next look tries again."""
        if self.down_since is not None:
            if not await self._warm():
                return
            was, told = self.down_since, self.told
            self.down_since, self.told = None, False
            due, left = self._due()
            self._save()
            self.state.today.remove(CARD_ID)
            log.warning("The model server answers again (it was gone since %s)", was.isoformat())
            if told:
                line = f"the model box is back. it was gone from {said(was)} to {said(clock.now())}"
                if due:
                    line += f". answering the {len(due)} message{'' if len(due) == 1 else 's'} i missed" if not left else (
                        f". i missed {len(due) + left} messages: answering the last {len(due)}, ask again for the rest"
                    )
                self._say(line)
                self.notify("back", "June is back", f"The model box answers again.{' She is answering what she missed.' if due else ''}")
        else:
            due, _ = self._due()
            self._save()
        await self._answer(due)

    def _due(self) -> tuple[list[Message], int]:
        """The missed messages to answer now (the last ``MOST_LATE``, none too old), and how many are left out.
        The ones left out are forgotten."""
        now = clock.now()
        everywhere = [*self.state.messages, *(m for kept in self.state.chat.messages.values() for m in kept)]  # main and side threads
        yours = {m.id: m for m in everywhere if m.role == "you"}
        found = [yours[i] for i in self.missed if i in yours and now - yours[i].created_at <= LATE_WINDOW]
        due = found[-MOST_LATE:]
        left = len(self.missed) - len(due)
        self.missed = [m.id for m in due]
        return due, left

    def _late_prompt(self, message: Message) -> str:
        return (
            f"(They sent this at {said(message.created_at)} and got no answer: the model box was down. Answer it now. "
            "If it asks you to do something, check it still makes sense first. If the chat since then already "
            f"covers it, say so in a line.)\n\n{message.text}"
        )

    @staticmethod
    def _quoted(message: Message) -> str:
        text = message.text.strip().replace("\n", " ")
        return text if len(text) <= 60 else text[:59].rstrip() + "…"

    def _give_up(self, message: Message, acted: bool) -> None:
        """A missed message that won't be answered after all: say so, so nobody waits for it."""
        self.missed = [i for i in self.missed if i != message.id]
        self._save()
        quoted = f' ("{self._quoted(message)}")' if self._quoted(message) else ""
        done = " some of it may be done." if acted else ""
        self._say(f"i couldn't finish answering your {said(message.created_at)} message{quoted}.{done} ask again if you still need it", thread=message.thread or MAIN)

    async def _answer(self, due: list[Message]) -> None:
        """Each missed message is answered in its thread's turn, after the turn running there (threads.py): a
        message you send meanwhile waits behind it, and a steer note reaches it."""
        brain = self.state.local_brain
        for message in due:
            if brain is None or self.state.today.closing or self.state.chat.closing:
                return
            stopped: list[bool] = []

            async def turn(notes, message=message) -> None:
                if not await self._answer_late(message, brain, notes):
                    stopped.append(True)

            await self.state.chat.run(message.thread or MAIN, turn)
            if stopped:
                return  # the rest stay on the list for the next look

    async def _answer_late(self, message: Message, brain, notes) -> bool:
        """One missed message answered. False when the model failed it again."""
        reply, acted = None, False
        thread = message.thread or MAIN  # answered where it was asked
        try:
            async for kind, value in self.state.think(self._late_prompt(message), brain, thread=thread, notes=notes, their_message=message.text):
                if kind == "done":
                    reply = value
                elif kind in ("tool", "proposal"):
                    acted = True
        except ModelError as problem:
            log.warning("Couldn't answer a missed message: %s", problem)
            self._tries[message.id] = tries = self._tries.get(message.id, 0) + 1
            if acted or tries >= MOST_TRIES:  # after a tool, trying again could do it twice
                self._give_up(message, acted)
            return False
        if reply is not None:
            quoted = self._quoted(message)
            header = f'late reply to your {said(message.created_at)} message: "{quoted}"' if quoted else f"late reply to your {said(message.created_at)} message"
            # Named after your message, so following its reply gives this answer (threads.Chat.follow).
            self.state.keep(reply.model_copy(update={"id": late_answer_id(message.id), "text": f"{header}\n\n{reply.text}"}), thread)
        self.missed = [i for i in self.missed if i != message.id]
        self._save()
        return True

    # --- what's kept ---

    def report(self) -> dict:
        with self._lock:
            return {
                "url": self.url or None,  # the outage below is this box's
                "down_since": self.down_since.isoformat() if self.down_since else None,
                "last_ok": self.last_ok.isoformat() if self.last_ok else None,
                "told": self.told,
                "missed": list(self.missed),
                "policy_problem": self.policy_problem,
                "log_problem": self.log_problem,
                "loaded": self.loaded,
                "switches": list(self.switches),
                "first_words": {model: list(times) for model, times in self.samples.items()},
            }

    def _save(self, only_if_changed: bool = False) -> None:
        if not self.real or (only_if_changed and not self._dirty):
            return
        text = json.dumps(self.report(), indent=1)
        with self._lock:
            self._dirty = False
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False, prefix=".brain-") as scratch:
                    scratch.write(text)
                os.chmod(scratch.name, 0o600)
                os.replace(scratch.name, self.path)
            except OSError as problem:
                log.warning("Couldn't keep what the brain watch knows: %s", problem)
                with contextlib.suppress(OSError, UnboundLocalError):
                    os.unlink(scratch.name)

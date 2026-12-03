"""Daily token budgets for chat, Desk tasks and calls, when June's brain is a cloud model.

Background work already has one (``[worker] cloud_daily_tokens``). A server that runs on Claude spends money
whenever someone talks to June, so what she answers in chat, in tasks and on calls is capped too, per local day:
``[budgets] chat_daily_tokens``, ``tasks_daily_tokens`` and ``calls_daily_tokens`` (0 turns one off).

How it works:

- ``State.think`` (chat), ``State._work_on`` (tasks) and ``State.call_words`` (calls) are marked with
  ``@metered("chat")`` and so on: for as long as they run, ``PURPOSE`` says what the model's tokens are for.
- ``ClaudeBrain`` asks ``Budgets.check`` before each call and tells ``Budgets.spend`` what the call used. Work that
  isn't marked (the background worker, which counts its own) isn't counted here.
- A budget that is used up refuses the next call with ``BudgetSpent``, whose words say which budget and when it
  resets (local midnight). It is a ``ModelError``, so chat, tasks and calls already show it as they show any model
  problem.
- On a model at home nothing is counted and nothing is refused: the server only attaches a meter to Claude when it
  runs on Claude.

Tokens are what Claude says a call used: what went in, what was added to its cache, and what came out. Reading
from the cache isn't counted (it costs a tenth as much, and a tool loop reads the same start again and again).
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import functools
import inspect
import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path

from . import clock
from .brain import ModelError
from .config import BudgetSettings
from .home import write_private

log = logging.getLogger("june.budgets")

FILE = "budgets.json"
PURPOSES = ("chat", "tasks", "calls")
LABELS = {"chat": "chat", "tasks": "task", "calls": "call"}
KEYS = {"chat": "chat_daily_tokens", "tasks": "tasks_daily_tokens", "calls": "calls_daily_tokens"}

# What the model's tokens are for right now, set by ``metered``. None: not counted here.
PURPOSE: contextvars.ContextVar[str | None] = contextvars.ContextVar("june_budget_purpose", default=None)


class BudgetSpent(ModelError):
    """Today's budget for this is used up. The message says when it starts again."""


def until(moment: dt.datetime) -> str:
    """How long from now until ``moment``, in plain words."""
    minutes = max(1, round((moment - clock.now()).total_seconds() / 60))
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return f"{hours} h {minutes} min"
    return f"{hours} h" if hours else f"{minutes} min"


class Budgets:
    def __init__(self, path: Path | None, settings: BudgetSettings) -> None:
        self.path = path
        self.settings = settings
        self._lock = threading.Lock()
        self._day = ""
        self._used: dict[str, int] = {}
        self._load()

    def limit(self, purpose: str) -> int:
        """The most tokens for ``purpose`` in a day; 0 means no limit."""
        return int(getattr(self.settings, KEYS[purpose]))

    def _today(self) -> str:
        return clock.today().isoformat()

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._day = str(raw["date"])
            self._used = {name: int(raw["used"].get(name, 0)) for name in PURPOSES}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Unreadable: count from nothing, rather than refuse everything for a day.
            log.warning("%s can't be read. Today's count starts again from 0.", FILE)

    def _roll(self) -> None:
        today = self._today()
        if self._day != today:
            self._day, self._used = today, {}

    def used(self, purpose: str) -> int:
        with self._lock:
            self._roll()
            return self._used.get(purpose, 0)

    def resets_at(self) -> dt.datetime:
        """When the day's count starts again: the next local midnight."""
        return clock.at(clock.today() + dt.timedelta(days=1), "00:00")

    def check(self, purpose: str | None) -> None:
        """Raise ``BudgetSpent`` when ``purpose``'s budget for today is used up."""
        if purpose not in PURPOSES:
            return
        limit = self.limit(purpose)
        if limit and self.used(purpose) >= limit:
            reset = self.resets_at()
            raise BudgetSpent(
                f"June has used today's {LABELS[purpose]} budget on Claude ({limit:,} tokens). It starts again at midnight, "
                f"in {until(reset)}. You can raise {KEYS[purpose]} under [budgets] in the config."
            )

    def spend(self, purpose: str | None, tokens: int) -> None:
        """Count what a call used."""
        if purpose not in PURPOSES or tokens <= 0:
            return
        with self._lock:
            self._roll()
            self._used[purpose] = self._used.get(purpose, 0) + int(tokens)
            if self.path is not None:
                try:
                    write_private(self.path, json.dumps({"date": self._day, "used": self._used}))
                except OSError as problem:
                    log.warning("Couldn't keep today's token count: %s", problem.strerror)

    def snapshot(self) -> dict[str, tuple[int, int]]:
        """For each purpose: (tokens used today, the limit; 0 for none)."""
        return {name: (self.used(name), self.limit(name)) for name in PURPOSES}

    @classmethod
    def read(cls, data_dir: Path, settings: BudgetSettings) -> Budgets:
        """What was counted, for ``june doctor`` (it changes nothing)."""
        return cls(Path(data_dir) / FILE, settings)


def tokens_in(usage) -> int:
    """What a Claude call used, from its ``usage``: what went in, what was cached, what came out (cache reads aren't counted)."""
    if usage is None:
        return 0
    total = 0
    for name in ("input_tokens", "cache_creation_input_tokens", "output_tokens"):
        value = getattr(usage, name, 0)
        total += value if isinstance(value, int) and not isinstance(value, bool) else 0
    return total


def metered(purpose: str) -> Callable:
    """For a method of ``State`` that answers a person (a coroutine or an async generator): the model's tokens
    in it count against ``purpose``'s budget."""

    def wrap(method):
        if inspect.isasyncgenfunction(method):

            @functools.wraps(method)
            async def generating(*args, **kwargs):
                token = PURPOSE.set(purpose)
                try:
                    async with contextlib.aclosing(method(*args, **kwargs)) as items:  # closed in here, with the mark still set
                        async for item in items:
                            yield item
                finally:
                    _reset(token)

            return generating

        @functools.wraps(method)
        async def running(*args, **kwargs):
            token = PURPOSE.set(purpose)
            try:
                return await method(*args, **kwargs)
            finally:
                _reset(token)

        return running

    return wrap


def _reset(token) -> None:
    try:
        PURPOSE.reset(token)
    except ValueError:  # closed from another context (an app that went away): nothing left to put back
        pass

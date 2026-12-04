"""Outlook: the rule for the order things land in (``june_server.outlook.service``), tested by generating the orders.

Two sign-ins (the second as another person, or as the same one signing in again), the owner's disconnect, an Undo
from What June Did for the sign-in saved when it is pressed, Microsoft's answer to each code and the owner's OK are put
in the orders the app allows (a sign-in is started before its callback comes back, and before Microsoft answers it),
with Keys off and with Keys on. With Keys on, the moment the disconnect's clear reaches Keys is a step of its own too,
since that request can be overtaken by a later sign-in. A seeded sample of the orders runs (they are thousands). After
each order, what is left must obey the rule:

- **Consistent.** Core has a saved account exactly when tokens are held for it (in Core's file with Keys off, in Keys
  with Keys on), and they are for the same tenant and user.
- **A disconnect wins.** If the owner's disconnect came after both sign-ins started, nothing is saved anywhere and
  nobody is asked for an OK after it.
- **An OK stays with its account.** A saved account is approved only if the owner approved that very account (its
  tenant and ``sub``) from the card asked about it, and an OK goes to the sign-in its card named or to nothing.
- **An Undo is for its sign-in.** It removes the sign-in it was pressed for, or nothing: never one that came after.
"""

from __future__ import annotations

import asyncio
import json
import random
import threading

import pytest

from fake_microsoft import OTHER_USER, USER, FakeConnection, FakeMicrosoft, subject
from june_keys.client import KeysClient
from june_server.errors import ApiError
from june_server.outlook import Outlook
from test_outlook_keys import settings_for
from test_outlook_signin import outlook_settings
from test_real_server import real_settings  # noqa: F401 (fixture)
from test_zones import bw, short, start_keys  # noqa: F401 (fixtures)

STEPS = ("C1", "K1", "C2", "K2", "D", "R1", "R2", "A", "U")
# C: a sign-in starts and the owner signs in on Microsoft's page (1 as one person, 2 as another). K: its callback comes
# back to the server. D: the owner disconnects. R: Microsoft answers that sign-in's code (held until then, or the end).
# A: the owner approves the account the card is about, if a card is waiting. U: the owner presses Undo in What June Did
# for the sign-in saved at that moment. X (Keys on): the disconnect's clear reaches Keys (held until then, or the end).


def allowed(order) -> bool:
    at = order.index
    return (
        at("C1") < at("K1") and at("C2") < at("K2") and at("C1") < at("C2") and at("C1") < at("R1") and at("C2") < at("R2")
        and ("X" not in order or at("D") < at("X"))
    )


def sample(steps: tuple[str, ...], count: int, seed: int) -> list[tuple[str, ...]]:
    """``count`` different allowed orders of ``steps``, drawn with a fixed seed (the orders are too many to run all)."""
    draw, found = random.Random(seed), {}
    while len(found) < count:
        order = tuple(draw.sample(steps, len(steps)))
        if allowed(order):
            found[order] = None
    return list(found)


SAMPLE_OFF = sample(STEPS, 900, 391)
SAMPLE_ON = sample((*STEPS, "X"), 220, 391)


class HeldClears:
    """Keys' client with the disconnect's clear held until step X: the request is under way, and lands late."""

    def __init__(self, inner: KeysClient, gate: threading.Event) -> None:
        self.inner, self.gate = inner, gate

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def outlook_clear(self, *args, **kwargs):
        self.gate.wait(20)
        return self.inner.outlook_clear(*args, **kwargs)


class Case:
    """One order, played against one Outlook. Every step that can wait (a Connect, a callback, the OK, a disconnect) is a
    task, so a later step can come while an earlier one is still waiting: for Microsoft, for Keys, or for the
    lifecycle lock. The order of the steps is the order they reach the server."""

    def __init__(self, outlook: Outlook, ms: FakeMicrosoft, threads: bool, second: str = OTHER_USER) -> None:
        self.outlook, self.ms, self.threads, self.second = outlook, ms, threads, second
        event = threading.Event if threads else asyncio.Event
        self.holds = {"1": event(), "2": event()}  # Microsoft's answer to each sign-in's code waits for its R step
        self.started: dict[str, asyncio.Task] = {}
        self.backs: dict[str, dict | None] = {}
        self.tasks: list[asyncio.Task] = []
        self.asks: list[tuple[str, str, int]] = []  # (the user waiting, its sign-in, the generation) for each OK asked for
        self.approved: set[str] = set()  # the users the owner approved, each from the card asked about it
        self.undone: list[tuple[str, str | None]] = []  # (the sign-in an Undo was pressed for, the one it removed)
        self.cleared = threading.Event()  # step X: the disconnect's clear reaches Keys
        if outlook.keys is not None:
            outlook.keys = HeldClears(outlook.keys, self.cleared)
        outlook.ask_to_connect = self.ask

    def ask(self, outlook: Outlook) -> None:
        saved = outlook.vault.load()
        self.asks.append((saved.user, saved.sign_in, outlook.generation))

    async def _start(self, number: str, device: str, user: str) -> None:
        started = await self.outlook.connect(device)
        if started.next == "done":  # an approved account that still works: there is nothing to sign in to
            self.backs[number] = None
            return
        self.ms.user = user
        back = self.ms.sign_in(started.url)
        self.ms.code_holds[back["code"]] = self.holds[number]
        self.backs[number] = back

    async def _come_back(self, number: str, device: str) -> None:
        await self.started[number]
        back = self.backs.get(number)
        if back is not None:
            await self.outlook.take_code(back["state"], back["code"], None, device)

    async def _approve(self, user: str, sign_in: str, generation: int) -> None:
        if self.outlook.generation != generation:  # as the card checks: the sign-in it was about is gone
            return
        await self.outlook.approve(sign_in)  # and the OK names it (rule 1)
        self.approved.add(user)

    async def _undo(self, sign_in: str) -> None:
        self.undone.append((sign_in, await self.outlook.sign_out(sign_in)))

    async def step(self, name: str) -> None:
        number = name[1:]
        if name in ("C1", "C2"):
            device, user = ("dev-a", USER) if number == "1" else ("dev-b", self.second)
            self.started[number] = asyncio.create_task(self._start(number, device, user))
            self.tasks.append(self.started[number])
        elif name in ("K1", "K2"):
            self.tasks.append(asyncio.create_task(self._come_back(number, "dev-a" if number == "1" else "dev-b")))
        elif name == "D":
            self.tasks.append(asyncio.create_task(self.outlook.disconnect(False)))
        elif name in ("R1", "R2"):
            self.holds[number].set()
        elif name == "A":
            if self.asks and self.outlook.status == "connecting" and self.asks[-1][1] == self.outlook.generation:
                self.tasks.append(asyncio.create_task(self._approve(*self.asks[-1])))
        elif name == "U":
            if (saved := self.outlook.vault.load()) is not None:
                self.tasks.append(asyncio.create_task(self._undo(saved.sign_in)))
        elif name == "X":
            self.cleared.set()

    async def settle(self) -> None:
        for _ in range(8 if not self.threads else 3):
            await asyncio.sleep(0 if not self.threads else 0.004)

    async def run(self, order) -> None:
        for name in order:
            await self.step(name)
            await self.settle()
        for hold in self.holds.values():
            hold.set()
        self.cleared.set()
        done = await asyncio.gather(*self.tasks, return_exceptions=True)
        for result in done:  # nothing may go wrong but what the server answers a late or replaced request with
            assert result is None or isinstance(result, (bool, ApiError, RuntimeError)), result


def check(case: Case, order, held: dict | None) -> None:
    """``held``: what Keys holds (Keys on), or None (Keys off)."""
    saved = case.outlook.vault.load()
    where = f"order {' '.join(order)}"
    if held is not None:
        assert (saved is None) == (not held), where
        if saved is not None:
            assert (held["tenant"], held["user"]) == (saved.tenant, saved.user), where
            assert saved.refresh_token == "" and saved.access_token == "", where
    elif saved is not None:
        assert saved.refresh_token in case.ms.issued, where
    if order.index("D") > order.index("C2"):  # the owner's disconnect came after both sign-ins started
        assert saved is None and not held and case.outlook.status == "off", where
        assert not case.asks or case.asks[-1][1] != case.outlook.generation, where  # no card left that could still connect
    if saved is not None and saved.approved:
        assert saved.user in case.approved, where
    for pressed, removed in case.undone:
        assert removed in (None, pressed), where  # an Undo removes its own sign-in or nothing
    if saved is not None:
        assert saved.user in (subject(USER), subject(OTHER_USER)), where


def test_every_order_obeys_the_rule_with_keys_off(real_settings, tmp_path):
    for number, order in enumerate(SAMPLE_OFF):
        ms = FakeMicrosoft()
        outlook = Outlook(outlook_settings(real_settings), tmp_path / f"case{number}", transport=ms.transport)
        case = Case(outlook, ms, threads=False, second=OTHER_USER if number % 2 else USER)
        asyncio.run(case.run(order))
        check(case, order, None)


def test_every_order_obeys_the_rule_with_keys_on(real_settings, start_keys, tmp_path):
    keys = start_keys()
    settings = settings_for(real_settings, keys)
    path = keys.keys.cfg.secrets / "outlook.json"
    for number, order in enumerate(SAMPLE_ON):
        ms = FakeMicrosoft()
        keys.keys.outlook_upstream = lambda host, ms=ms: FakeConnection(ms, host)
        keys.keys.outlook.path.unlink(missing_ok=True)  # nothing left from the case before
        keys.keys.outlook.floor_path.unlink(missing_ok=True)
        outlook = Outlook(settings, tmp_path / f"case{number}", keys=KeysClient(keys.keys.cfg.socket, timeout=20))
        case = Case(outlook, ms, threads=True, second=OTHER_USER if number % 2 else USER)
        asyncio.run(case.run(order))
        check(case, order, json.loads(path.read_text()) if path.exists() else {})


def test_the_samples_reach_the_orders_that_went_wrong_before():
    assert len(set(SAMPLE_OFF)) == 900 and len(set(SAMPLE_ON)) == 220
    at = lambda o, step: o.index(step)  # noqa: E731
    # A disconnect whose clear reaches Keys only after the next sign-in's answer was taken in.
    assert sum(at(o, "D") < at(o, "C2") < at(o, "K2") < at(o, "X") and at(o, "R2") < at(o, "X") for o in SAMPLE_ON) >= 5
    # An Undo pressed for the first sign-in while the second is coming back (half of these sign the same person in again).
    assert sum(at(o, "K1") < at(o, "R1") < at(o, "U") and at(o, "C2") < at(o, "U") < at(o, "R2") for o in SAMPLE_OFF) >= 8
    # The OK given while another sign-in's callback waits.
    assert sum(at(o, "K1") < at(o, "R1") < at(o, "K2") < at(o, "A") < at(o, "R2") for o in SAMPLE_OFF) >= 8

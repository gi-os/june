"""Outlook: the rule for the order things land in (``june_server.outlook.service``), tested by generating the orders.

Two sign-ins (as two different people), the owner's disconnect, a late answer from Microsoft and the owner's OK are
put in every order the app allows (a sign-in is started before its callback comes back), with Keys off and with Keys
on. Microsoft's answer to each code is held until its release step, or the end. After each order, what is left must
obey the rule:

- **Consistent.** Core has a saved account exactly when tokens are held for it (in Core's file with Keys off, in Keys
  with Keys on), and they are for the same tenant and user.
- **A disconnect wins.** If the owner's disconnect came after both sign-ins started, nothing is saved anywhere and
  nobody is asked for an OK after it.
- **An OK stays with its account.** A saved account is approved only if the owner approved that very account (its
  tenant and ``sub``) while it was the one waiting.
"""

from __future__ import annotations

import asyncio
import itertools
import json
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

STEPS = ("C1", "K1", "C2", "K2", "D", "R1", "A")
# C: a sign-in starts and the owner signs in on Microsoft's page (1 as one person, 2 as another). K: its callback comes
# back to the server. D: the owner disconnects. R1: Microsoft answers the first code (the second is answered at the end,
# or late). A: the owner approves the account the card is about, if a card is waiting.
ORDERS = [
    order for order in itertools.permutations(STEPS)
    if order.index("C1") < order.index("K1") and order.index("C2") < order.index("K2") and order.index("C1") < order.index("C2")
]


class Case:
    def __init__(self, outlook: Outlook, ms: FakeMicrosoft, threads: bool) -> None:
        self.outlook, self.ms, self.threads = outlook, ms, threads
        self.backs: dict[str, dict] = {}
        self.holds: dict[str, object] = {}
        self.tasks: list[asyncio.Task] = []
        self.asks: list[tuple[str, int]] = []  # (the user waiting, the generation) for each OK asked for
        self.approved: set[str] = set()  # the users the owner approved, each while it was the one waiting
        self.disconnected = False
        self.asks_after_disconnect = 0
        outlook.ask_to_connect = self.ask

    def ask(self, outlook: Outlook) -> None:
        self.asks.append((outlook.vault.load().user, outlook.generation))
        if self.disconnected:
            self.asks_after_disconnect += 1

    async def step(self, name: str) -> None:
        if name in ("C1", "C2"):
            device, self.ms.user = ("dev-a", USER) if name == "C1" else ("dev-b", OTHER_USER)
            started = await self.outlook.connect(device)
            if started.next == "done":  # an approved account that still works: there is nothing to sign in to
                self.backs[name[1]] = None
                return
            back = self.ms.sign_in(started.url)
            self.backs[name[1]] = back
            hold = threading.Event() if self.threads else asyncio.Event()
            self.holds[name[1]] = self.ms.code_holds[back["code"]] = hold
            self.disconnected = False  # a sign-in after the disconnect may be saved and asked about
        elif name in ("K1", "K2"):
            back, device = self.backs[name[1]], "dev-a" if name == "K1" else "dev-b"
            if back is None:
                return
            self.tasks.append(asyncio.create_task(self.outlook.take_code(back["state"], back["code"], None, device)))
        elif name == "D":
            self.disconnected = True
            self.tasks.append(asyncio.create_task(self.outlook.disconnect(False)))
        elif name == "R1":
            if "1" in self.holds:
                self.holds["1"].set()
        elif name == "A":
            if self.asks and self.outlook.status == "connecting" and self.asks[-1][1] == self.outlook.generation:  # as the card checks
                user = self.outlook.vault.load().user
                await self.outlook.approve()
                self.approved.add(user)

    async def settle(self) -> None:
        for _ in range(8 if not self.threads else 3):
            await asyncio.sleep(0 if not self.threads else 0.004)

    async def run(self, order) -> None:
        for name in order:
            await self.step(name)
            await self.settle()
        for hold in self.holds.values():
            hold.set()
        done = await asyncio.gather(*self.tasks, return_exceptions=True)
        for result in done:
            assert result is None or isinstance(result, (bool, ApiError)), result  # nothing else may go wrong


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
        assert case.asks_after_disconnect == 0, where
    if saved is not None and saved.approved:
        assert saved.user in case.approved, where
    if saved is not None:
        assert saved.user in (subject(USER), subject(OTHER_USER)), where


def test_every_order_obeys_the_rule_with_keys_off(real_settings, tmp_path):
    for number, order in enumerate(ORDERS):
        ms = FakeMicrosoft()
        outlook = Outlook(outlook_settings(real_settings), tmp_path / f"case{number}", transport=ms.transport)
        case = Case(outlook, ms, threads=False)
        asyncio.run(case.run(order))
        check(case, order, None)


def test_every_order_obeys_the_rule_with_keys_on(real_settings, start_keys, tmp_path):
    keys = start_keys()
    settings = settings_for(real_settings, keys)
    path = keys.keys.cfg.secrets / "outlook.json"
    for number, order in enumerate(ORDERS[:: max(1, len(ORDERS) // 120)]):  # a spread of the orders: Keys is a real socket
        ms = FakeMicrosoft()
        keys.keys.upstream = lambda host, ms=ms: FakeConnection(ms, host)
        keys.client.outlook_clear()
        outlook = Outlook(settings, tmp_path / f"case{number}", keys=KeysClient(keys.keys.cfg.socket, timeout=20))
        case = Case(outlook, ms, threads=True)
        asyncio.run(case.run(order))
        check(case, order, json.loads(path.read_text()) if path.exists() else {})


def test_there_are_enough_orders():
    assert len(ORDERS) > 500 and all(len(set(order)) == len(STEPS) for order in ORDERS)

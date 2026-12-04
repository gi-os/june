"""The server's clock can be moved from a test, as the unit tests move it with ``monkeypatch``."""

from __future__ import annotations

import datetime as dt

import contract
from helpers import ok


def test_the_servers_clock_moves_when_the_test_moves_it(make_server):
    server = make_server(movable_clock=True)
    phone = server.pair("iPhone")
    first = dt.date.fromisoformat(ok(phone.get("/today"), contract.TODAY)["date"])

    server.move_clock(days=3)
    moved = dt.date.fromisoformat(ok(phone.get("/today"), contract.TODAY)["date"])
    assert moved - first in (dt.timedelta(days=3), dt.timedelta(days=2))  # the second, if the real day turned over in between

    server.move_clock()  # back to real time
    assert dt.date.fromisoformat(ok(phone.get("/today"), contract.TODAY)["date"]) in (first, first + dt.timedelta(days=1))

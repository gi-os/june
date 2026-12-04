"""A device that asked to approve and nobody answered is removed when its request runs out (issue 593).

A device that is in (its owner approved it, or it was paired before a device signed) can later send keys. While another
device signs it then asks that device for the right to approve things, and until that is answered it can't approve. When the
request ran out with no answer the device used to stay paired, with no card and nothing asking again. Now it is removed as
when its owner says no: its token says why, what it held open ends, and What June Did says so. The clock is moved, as the
break-it tester did.

(A *new* device waits as a whole, for one hour, and opens nothing: ``test_device_waits.py``.)"""

from __future__ import annotations

import datetime as dt
import errno
import threading

import pytest
from fastapi.testclient import TestClient

import contract
from helpers import fails, ok, until
from june_server import clock, signing, streams
from june_server.app import create_app
from june_server.devices import Devices
from june_server.saving import NotSaved
from phone import Phone
from test_real_server import real_settings  # noqa: F401 (fixture)
from test_signed_approvals import Device, finished, pair, request_for, server, switch_on  # noqa: F401 (the fixture)

pytestmark = pytest.mark.timeout(60, method="thread")  # an open stream that is not ended would hang the run

REMOVED = "A device named 'iPad' wasn't approved within a day and was removed"


@pytest.fixture(autouse=True)
def quick_ticks(monkeypatch):
    monkeypatch.setattr(streams, "TOKEN_CHECK", 0.2)


def later(monkeypatch, hours):
    """The server's clock, this many hours on from now."""
    start = clock.now()
    monkeypatch.setattr(clock, "now", lambda: start + dt.timedelta(hours=hours))


def titles(device):
    """What June Did says about devices removed for not being approved (the sample server's feed has other items too)."""
    found = [item["title"] for item in ok(device.get("/v1/activity"), contract.ACTIVITY_PAGE)["items"]]
    return [title for title in found if title.startswith("A device") and "approved" in title]


def names(device):
    return [item["name"] for item in ok(device.get("/v1/devices"), [contract.DEVICE])]


def asking(server, name="iPad"):
    """A phone that signs, and a device that is in and has just sent keys, so it asks that phone for the right to approve."""
    phone = pair(server, "iPhone", Phone())
    other = pair(server, name)
    switch_on(server, other)
    other.phone = Phone()
    asked = ok(other.put("/v1/devices/keys", other.phone.keys()), contract.DEVICE)["proposal_id"]
    assert other.get("/v1/today").status_code == 200  # in: it only can't approve yet
    assert server.app.state.devices.record(other.token)["waiting_since"]  # its day runs from now, not from when it paired
    return phone, other, asked


class Open:
    """Today's stream, opened by a device in another thread, with what it got."""

    def __init__(self, client, token):
        self.lines, self.ended = [], threading.Event()
        threading.Thread(target=self._run, args=(client, token), daemon=True).start()

    def _run(self, client, token):
        try:
            with client.stream("GET", "/v1/today/stream", headers={"Authorization": f"Bearer {token}"}) as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    self.lines.append(line)
        except Exception:  # noqa: BLE001 - the stream ends when the device is removed
            pass
        finally:
            self.ended.set()


def test_a_device_nobody_lets_approve_is_removed_when_its_request_runs_out(server, monkeypatch):
    phone, ipad, asked = asking(server)
    assert ipad.get("/v1/pair").json()["state"] == "approved"
    stream = Open(server, ipad.token)
    until(lambda: stream.lines)  # open, and it has had its first batch
    later(monkeypatch, 25)  # nobody answered in a day

    refused = fails(ipad.get("/v1/proposals"), 403, "not_approved")
    assert refused["error"]["message"] == signing.NOT_APPROVED == "This device wasn't approved. Pair again."
    assert stream.ended.wait(10)  # what it had open ended
    assert names(phone) == ["iPhone"]
    assert phone.proposal(asked)["status"] == "expired"
    assert titles(phone) == [REMOVED]
    entry = next(item for item in ok(phone.get("/v1/activity"), contract.ACTIVITY_PAGE)["items"] if item["title"] == REMOVED)
    assert "undo" not in entry  # nothing to undo
    # It says so again when it comes back, a token that was never paired gets the old words, and its own status says what happened.
    assert fails(ipad.get("/v1/proposals"), 403, "not_approved")["error"]["message"] == signing.NOT_APPROVED
    assert ok(ipad.get("/v1/pair"), contract.PAIR_STATUS)["state"] == "expired"
    stranger = Device(server, {"device_id": "dev_none", "token": "never-paired"})
    assert fails(stranger.get("/v1/proposals"), 401, "unauthorized")["error"]["message"] == "Missing or unknown device token"


def test_it_is_removed_when_nobody_calls_too(server, monkeypatch):
    """A device that never uses its token again is not left paired: the schedule's look (and the start) sweep them."""
    phone, _ipad, _asked = asking(server)
    later(monkeypatch, 25)
    june = server.app.state.june
    june.sweep_devices()
    assert names(phone) == ["iPhone"] and titles(phone) == [REMOVED]
    june.sweep_devices()
    assert titles(phone) == [REMOVED]  # said once


def test_a_read_or_tool_device_that_is_in_is_never_taken_for_one_waiting_to_be_let_in(server, monkeypatch):
    """Only an app device is let in by one that signs. A read token or a tool's token, once approved, has no request and
    keeps working."""
    phone = pair(server, "iPhone", Phone())
    reader = pair(server, "Widget", scope="read")
    tools = pair(server, "Coding tool", scope="mcp")
    switch_on(server, reader)
    switch_on(server, tools)
    june = server.app.state.june
    later(monkeypatch, 40)
    june.sweep_devices()
    assert names(phone) == ["iPhone", "Widget", "Coding tool"] and titles(phone) == []
    assert reader.get("/v1/today").status_code == 200  # a read token still reads
    assert server.app.state.devices.knows(tools.token)


def test_a_request_answered_in_time_keeps_the_device(server, monkeypatch):
    phone, ipad, asked = asking(server)
    june = server.app.state.june
    later(monkeypatch, 23)
    june.sweep_devices()
    assert names(phone) == ["iPhone", "iPad"] and titles(phone) == []  # not yet: it still has an hour
    assert ok(phone.approve(asked), contract.PROPOSAL)["status"] == "approved"
    assert finished(phone, asked)["status"] == "done"
    later(monkeypatch, 40)
    june.sweep_devices()
    assert names(phone) == ["iPhone", "iPad"] and titles(phone) == []  # let in, so it is not waiting for anything
    assert ipad.get("/v1/proposals").status_code == 200  # and its token works


def test_a_restart_ends_the_request_and_the_device_that_waited_on_it_goes_too(real_settings):
    """June restarting ends every waiting request (proposals.py), so nothing could ever let the device in."""
    local = ("127.0.0.1", 50000)
    with TestClient(create_app(real_settings), client=local) as first:
        phone = pair(first, "iPhone", Phone())
        ipad = pair(first, "iPad", Phone())
        assert names(phone) == ["iPhone", "iPad"]
    with TestClient(create_app(real_settings), client=local) as second:
        again = Device(second, phone.paired, phone.phone)
        assert names(again) == ["iPhone"]
        assert titles(again) == ["A device named 'iPad' was removed because June restarted before it was approved"]
        stale = Device(second, ipad.paired, ipad.phone)
        assert fails(stale.get("/v1/today"), 403, "not_approved")["error"]["message"] == signing.NOT_APPROVED
        assert ok(stale.get("/v1/pair"), contract.PAIR_STATUS)["state"] == "expired"


def test_the_schedule_goes_on_when_the_look_at_the_devices_is_missing_or_fails(tmp_path):
    """The look is part of the schedule's tick, which also starts what is due: a state that has no such look (a test's stand-in), or
    one whose look fails, never keeps the schedule from its work, and a look is not repeated straight away."""
    import asyncio
    from types import SimpleNamespace

    from june_server import schedule as module

    state = SimpleNamespace(settings=SimpleNamespace(server=SimpleNamespace(data_dir=tmp_path)), real=False, phone=SimpleNamespace(sweep=lambda now: None))
    schedule = module.Schedule(state)
    schedule._sync_cards = lambda now=None: None
    looked = []

    def failing():
        looked.append(1)
        raise OSError("the disk is gone")

    async def ticks():
        await schedule.tick()  # no look on this state: nothing is raised
        state.sweep_devices = failing
        await schedule.tick()  # the look fails, and the tick goes on
        await schedule.tick()  # and it is not tried again for SWEEP_EVERY seconds

    asyncio.run(ticks())
    assert looked == [1]


def full_disk(path, text, mode=0o600):
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_let_in_that_could_not_be_written_leaves_the_device_exactly_as_it_was(tmp_path, monkeypatch):
    """Approving is written first and not done if it can't be: the device keeps the request it waits on and the day it began
    with, every field as it was, so a later look still finds it and its request (a lost ``waiting_on`` points it at nothing)."""
    registry = Devices(tmp_path / "data", fixed_code="123456")
    phone, ipad = Phone(), Phone()
    registry.pair("123456", "iPhone", "", keys=phone.keys())  # the first that signs: it is in
    registry.pair("123456", "iPad", "", keys=ipad.keys())  # the next one waits
    waiting = next(item for item in registry.records() if item["device_name"] == "iPad")
    registry.wait_on(waiting["id"], "prop_dev_ipad")

    def raw():
        return {digest: dict(record) for digest, record in registry._devices.items() if record["id"] == waiting["id"]}

    before = raw()
    monkeypatch.setattr("june_server.saving.put", full_disk)  # nothing can be written
    with pytest.raises(NotSaved):
        registry.let_in(waiting["id"], ipad.keys())
    assert raw() == before and next(iter(before.values()))["waiting_on"] == "prop_dev_ipad"
    monkeypatch.undo()
    assert registry.let_in(waiting["id"], ipad.keys()) is True  # and once it can be written, it goes through

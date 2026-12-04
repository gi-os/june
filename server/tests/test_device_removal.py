"""Removing a device ends everything it holds: its open streams, its grants, its sign-ins and what it approved but
that had not started. Every way of removing one, and every streaming route."""

import asyncio
import datetime as dt
import json
import threading

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import PAIR_CODE
from helpers import until
from june_server import clock, saving, streams
from june_server.devices import Devices, RemovalNotSaved
from june_server.models import Card
from june_server.proposals import REMOVED
from june_server.web import access as web
from test_browser import browsing  # noqa: F401 - the fixture: a fake browser behind the live view

# A stream that stays open would hang the run at teardown: the whole process is ended instead, with the stacks.
pytestmark = pytest.mark.timeout(40, method="thread")

NO_TOKEN = {"Authorization": ""}  # leaves the owner's token out, so a request stands on its cookie alone


@pytest.fixture(autouse=True)
def quick_ticks(monkeypatch):
    monkeypatch.setattr(streams, "TOKEN_CHECK", 0.2)


def pair(owner, name="Second phone", **extra):
    client = owner
    made = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": name, **extra}, headers=NO_TOKEN)
    assert made.status_code == 200, made.text
    device_id = next(d["id"] for d in client.get("/v1/devices").json() if d["name"] == name)
    return made.json()["token"], device_id


def grant_until():
    return clock.now() + dt.timedelta(days=5)


# --- the three ways a device is removed ---

def by_id(client, device_id, token):
    assert client.delete(f"/v1/devices/{device_id}").status_code == 204


def forgetting(client, device_id, token):
    assert client.delete("/v1/pair", headers={"Authorization": f"Bearer {token}"}).status_code == 204


def from_the_terminal(client, device_id, token):
    """`june devices revoke <id>` while the server runs: another process changes the file."""
    removed = Devices(client.app.state.settings.server.data_dir).revoke_id(device_id)
    assert removed is not None


REMOVALS = [by_id, forgetting, from_the_terminal]


# --- each streaming route, opened by a second device ---

class Open:
    """A stream or a socket opened in another thread, with what it delivered."""

    def __init__(self, work):
        self.got, self.ended, self.failed = [], threading.Event(), None
        self.thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self.thread.start()

    def _run(self, work):
        try:
            work(self.got)
        except (WebSocketDisconnect, OSError):
            pass
        except Exception as problem:  # noqa: BLE001
            self.failed = problem
        finally:
            self.ended.set()


def read_stream(client, method, path, token, **kw):
    def work(got):
        with client.stream(method, path, headers={"Authorization": f"Bearer {token}"}, **kw) as response:
            assert response.status_code == 200
            for line in response.iter_lines():
                got.append(line)
    return Open(work)


def read_socket(client, path, token):
    def work(got):
        with client.websocket_connect(path, headers={"Authorization": f"Bearer {token}"}) as socket:
            while True:
                got.append(socket.receive_json())
    return Open(work)


def a_task(client):
    return client.post("/v1/tasks", json={"title": "Look at the garden", "agent_id": "local", "prompt": "look"}).json()["id"]


ROUTES = {
    "/v1/today/stream": lambda client, token: read_stream(client, "GET", "/v1/today/stream", token),
    "/v1/tasks/{task_id}/events": lambda client, token: read_stream(client, "GET", f"/v1/tasks/{a_task(client)}/events", token),
    "/v1/chat/messages": lambda client, token: read_stream(client, "POST", "/v1/chat/messages", token, json={"text": "hello"}),
    "/v1/chat/messages/{message_id}/reply": lambda client, token: read_stream(
        client, "GET", f"/v1/chat/messages/{client.get('/v1/chat/messages').json()[-1]['id']}/reply", token),
    "/v1/call": lambda client, token: read_socket(client, "/v1/call", token),
    "/v1/browser/live": lambda client, token: read_socket(client, "/v1/browser/live", token),
}


def streaming_routes(app) -> set[str]:
    """Every route that stays open: an event stream (it answers with a StreamingResponse) or a socket. The paths are
    without the /v1 prefix, however the router was included."""
    from fastapi.responses import StreamingResponse

    found = set()

    def walk(routes):
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes)
            elif isinstance(route, APIWebSocketRoute):
                found.add(route.path.removeprefix("/v1"))
            elif isinstance(route, APIRoute) and isinstance(route.response_class, type) and issubclass(route.response_class, StreamingResponse):
                found.add(route.path.removeprefix("/v1"))

    walk(app.routes)
    return found


def test_every_streaming_route_is_in_this_list(client):
    """A route added later that stays open has to be added to ROUTES, and so to the tests below."""
    assert streaming_routes(client.app) == {path.removeprefix("/v1") for path in ROUTES}


@pytest.mark.parametrize("remove", REMOVALS)
@pytest.mark.parametrize("path", list(ROUTES))
def test_removing_a_device_ends_each_stream_it_has_open(browsing, path, remove, monkeypatch):  # noqa: F811
    client, june, fake = browsing

    async def never_ends(self, start, closing):  # a reply that is still being written
        while True:
            await asyncio.sleep(0.05)
            yield None

    class Live:
        events: list = []
        follow = never_ends

    monkeypatch.setattr("june_server.threads.Reply.follow", never_ends)
    monkeypatch.setattr("june_server.threads.Chat.follow", lambda self, message_id: (Live(), []))
    token, device_id = pair(client)
    opened = ROUTES[path](client, token)
    until(lambda: opened.got or opened.ended.is_set())
    assert not opened.ended.is_set() and opened.failed is None
    streams_open = client.app.state.streams.count(device_id)
    assert streams_open == 1
    remove(client, device_id, token)
    before = len(opened.got)
    june.today.put(Card(id="card_after", kind="other", tag="Test", pebble="clay", title="After", sources=[], actions=[], created_at=clock.now()))
    assert opened.ended.wait(5), "the stream stayed open after its device was removed"
    assert opened.failed is None
    assert not any("card_after" in str(item) for item in opened.got[before:])  # nothing came after the removal
    assert client.app.state.streams.count(device_id) == 0


def test_a_streaming_route_that_misses_the_hook_still_ends_on_the_next_tick(client, monkeypatch):
    """The second line: the token is looked at again on every tick, so a missed removal still ends the stream."""
    token, device_id = pair(client)
    client.app.state.devices.on_removed = None  # the first line misses it
    opened = read_stream(client, "GET", "/v1/today/stream", token)
    until(lambda: opened.got)
    assert client.delete(f"/v1/devices/{device_id}").status_code == 204
    assert opened.ended.wait(5)


def test_a_browser_stream_ends_when_its_device_is_removed(client):
    from june_server.web.sessions import Sessions  # noqa: F401

    app = client.app
    registry = app.state.devices
    registry.pair(PAIR_CODE, "Work laptop", client="web")
    device_id = next(d["id"] for d in client.get("/v1/devices").json() if d["name"] == "Work laptop")
    cookie = app.state.web_sessions.start(device_id)
    headers = {"Authorization": "", "Cookie": f"{web.COOKIE}={cookie}"}

    def work(got):
        with client.stream("GET", "/v1/today/stream", headers=headers) as response:
            assert response.status_code == 200, response.read()
            for line in response.iter_lines():
                got.append(line)

    opened = Open(work)
    until(lambda: opened.got or opened.ended.is_set())
    assert not opened.ended.is_set() and opened.failed is None
    assert client.delete(f"/v1/devices/{device_id}").status_code == 204
    assert opened.ended.wait(5)
    assert app.state.web_sessions.device_of(cookie) is None  # and its sign-in is over


# --- its grants ---

def make_grant(client, device_id, mode="until"):
    more = {"until": grant_until()} if mode == "until" else {"task_id": "task_0001"}
    return client.app.state.june.grants.add(
        kind="browser.type", target="shop.example", mode=mode, origin="https://shop.example",
        approved_by={"device_id": device_id, "signed_with": "tap"}, **more,
    )


@pytest.mark.parametrize("mode", ["until", "task"])
@pytest.mark.parametrize("remove", REMOVALS)
def test_a_grant_the_device_signed_ends_when_the_device_is_removed(client, remove, mode):
    token, device_id = pair(client)
    grant = make_grant(client, device_id, mode)
    other = make_grant(client, next(d["id"] for d in client.get("/v1/devices").json() if d["this_device"]), mode)
    grants = client.app.state.june.grants
    assert grants.get(grant.id).active
    remove(client, device_id, token)
    standing = {g.id for g in grants.active()}  # looking at them is what ends one whose device went from outside
    assert grant.id not in standing and other.id in standing
    entry = next(item for item in client.get("/v1/activity").json()["items"] if item["title"] == "Removed Second phone")
    assert entry["detail"] == "1 standing OK it gave has ended."  # the owner is told why something will ask again


def test_a_grant_of_a_device_removed_while_the_server_was_off_ends_at_the_next_start(settings, tmp_path):
    from june_server.app import create_app
    from test_proposals_durable import real_settings

    real = real_settings(settings, tmp_path)
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as first:
        token = first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"}).json()["token"]
        first.headers["Authorization"] = f"Bearer {token}"
        _, device_id = pair(first)
        grant = make_grant(first, device_id)
        keep = make_grant(first, next(d["id"] for d in first.get("/v1/devices").json() if d["this_device"]))
        # Made in a way that never had a device: decided by how it was made, not by a missing id.
        terminal = first.app.state.june.grants.add(made_by="terminal", kind="browser.type", target="shop.example", mode="until", until=grant_until(), origin="https://shop.example")
        job = first.app.state.june.grants.add(made_by="job", kind="browser.type", target="shop.example", mode="until", until=grant_until(), origin="https://shop.example", trigger="schedule", source="job_a")
        # A device's grant that names no device (a version that did not record it, or any gap): it ends and asks again.
        unnamed = first.app.state.june.grants.add(kind="browser.type", target="shop.example", mode="until", until=grant_until(), origin="https://shop.example")
        legacy = first.app.state.june.grants.add(kind="browser.type", target="other.example", mode="until", until=grant_until(), origin="https://other.example", approved_by="dev_old")
        legacy.made_by = ""  # an older file has no such field
        assert terminal.device_id is None and job.device_id is None and unnamed.device_id is None
    Devices(settings.server.data_dir).revoke_id(device_id)  # server off: only the file changes
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as second:
        second.headers["Authorization"] = f"Bearer {token}"
        grants = second.app.state.june.grants
        assert not grants.get(grant.id).active and grants.get(keep.id).active
        assert grants.get(terminal.id).active and grants.get(job.id).active  # made from the terminal or by a job: no device to lose
        assert not grants.get(unnamed.id).active and not grants.get(legacy.id).active  # a device's, with no device behind it: ends
        titles = [item["title"] for item in second.get("/v1/activity").json()["items"]]
        assert titles.count("Removed a device removed earlier") == 3  # one for each device that is gone, and one for grants that named none


# --- what it approved and that had not started ---

def test_an_approval_from_a_removed_device_that_has_not_started_does_not_run(client):
    from june_server.models import Proposal, ProposalDetail

    token, device_id = pair(client)
    june = client.app.state.june
    ran = []

    async def action():
        ran.append(1)
        return True, "Done"

    june.proposals.add(Proposal(
        id="prop_late", kind="other", title="Do a thing", summary="A thing", details=[ProposalDetail(id="a", label="A", value="b", editable=False)],
        revision=1, can_undo=False, status="waiting",
    ), action=action)
    revision = client.get("/v1/proposals/prop_late").json()["revision"]
    # The phone approves, then is removed before the action starts: the approval is held back for that moment.
    june.proposals.device_here = lambda who: client.app.state.devices.digest_of(who) is not None
    client.app.state.devices.revoke_id(device_id)
    june.proposals.get("prop_late").approved_by = None
    approver_device = device_id

    async def approve_as_removed():
        proposal = june.proposals.get("prop_late")
        proposal.status = "approved"
        from june_server.models import ApprovedBy
        proposal.approved_by = ApprovedBy(device_id=approver_device, name="Second phone", signed_with="none", at=clock.now())
        await june.proposals._do(proposal)

    client.portal.call(approve_as_removed)
    seen = client.get("/v1/proposals/prop_late").json()
    assert seen["status"] == "failed" and seen["result"] == REMOVED and ran == []


# --- a removal that cannot be written ---

def full_disk(monkeypatch, devices=None):
    """The disk is full. With ``devices`` the write itself fails, under the saver, as it does in life (and the saver's own
    error, ``NotSaved``, is what reaches the registry). Without, the registry's own save fails (the command line)."""
    import errno

    def refuse(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    if devices is None:
        monkeypatch.setattr(saving, "put", refuse)  # every saver's plain write, in this process
        return
    monkeypatch.setattr(devices.saver, "_writer", refuse)
    monkeypatch.setattr(devices.saver, "_free", lambda folder: 0)


@pytest.mark.parametrize("how", ["by_id", "forgetting"])
def test_a_removal_that_cannot_be_saved_is_a_503_and_the_phone_stays_gone(client, monkeypatch, how):
    token, device_id = pair(client)
    opened = read_stream(client, "GET", "/v1/today/stream", token)
    until(lambda: opened.got)
    grant = make_grant(client, device_id)
    full_disk(monkeypatch, client.app.state.devices)
    if how == "by_id":
        answer = client.delete(f"/v1/devices/{device_id}")
    else:
        answer = client.delete("/v1/pair", headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 503 and answer.json()["error"]["code"] == "unavailable"
    message = answer.json()["error"]["message"]
    assert "couldn't save that because the disk is full" in message and "a restart would undo it" in message and "June saves it" in message
    assert "remove the device again" not in message  # June saves it herself once there is room: removing it again would only find it gone
    # In memory it is gone: the token is refused, what it held has ended.
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert opened.ended.wait(5)
    assert not client.app.state.june.grants.get(grant.id).active
    monkeypatch.undo()
    # And it does not come back while the server runs, even when something else is saved later.
    pair(client, "Third phone")
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert device_id not in {d["id"] for d in Devices(client.app.state.settings.server.data_dir).listing()}


@pytest.mark.parametrize("how", ["by_id", "forgetting"])
def test_on_a_full_disk_a_removed_phone_is_not_paired_again_by_the_next_device_change(client, monkeypatch, how):
    """The saver's ``NotSaved`` is what a full disk raises. The removal is kept in memory all the same, and nothing that
    reads the file back, or writes it for another device, brings the phone back: not while the server runs, not after."""
    devices = client.app.state.devices
    token, device_id = pair(client, "Doomed phone")
    other_token, other_id = pair(client, "Other phone")
    full_disk(monkeypatch, devices)
    if how == "by_id":
        answer = client.delete(f"/v1/devices/{device_id}")
    else:
        answer = client.delete("/v1/pair", headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 503
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    # A change to another device while the disk is still full (it is noticed that the file changed, or not) brings nothing back.
    devices._reload(force=True)
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {other_token}"}).status_code == 200
    # The disk has room again; the next device change is written with the removed one left out.
    monkeypatch.undo()
    pair(client, "Third phone")
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    names = {d["name"] for d in client.get("/v1/devices").json()}
    assert "Doomed phone" not in names and {"Other phone", "Third phone"} <= names
    # And after a restart: the file does not have it.
    after_restart = {d["id"] for d in Devices(client.app.state.settings.server.data_dir).listing()}
    assert device_id not in after_restart and other_id in after_restart


@pytest.mark.parametrize("change", ["a second removal", "a pairing", "a last-seen write"])
@pytest.mark.parametrize("how", ["by_id", "forgetting"])
def test_a_removal_the_disk_could_not_take_stays_through_every_later_change(client, how, change, monkeypatch):
    """Full disk, no reserve. The first phone is removed (a 503 says the removal is not written), then something else changes
    the devices file, then the space returns and the saver writes what waited, then the server restarts. At every step the
    phone is gone: its token is refused, its stream and its grant have ended, and no copy the saver holds or writes lists it."""
    devices = client.app.state.devices
    token, device_id = pair(client, "Doomed phone")
    other_token, other_id = pair(client, "Other phone")
    third_token, third_id = pair(client, "Third phone")
    opened = read_stream(client, "GET", "/v1/today/stream", token)
    until(lambda: opened.got)
    grant = make_grant(client, device_id)
    refused = lambda: client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401  # noqa: E731
    path = devices._path
    with monkeypatch.context() as disk:
        full_disk(disk, devices)
        if how == "by_id":  # a 503 from the route: the removal is in memory but not written
            assert client.delete(f"/v1/devices/{device_id}").status_code == 503
        else:
            assert client.delete("/v1/pair", headers={"Authorization": f"Bearer {token}"}).status_code == 503
        assert refused() and opened.ended.wait(5)
        assert not client.app.state.june.grants.get(grant.id).active
        if change == "a second removal":
            assert client.delete(f"/v1/devices/{third_id}").status_code == 503
            assert client.get("/v1/status", headers={"Authorization": f"Bearer {third_token}"}).status_code == 401
        elif change == "a pairing":
            made = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Fourth phone"}, headers=NO_TOKEN)
            assert made.status_code == 503
        else:
            disk.setattr("june_server.devices.LAST_SEEN_EVERY", 0)
            assert client.get("/v1/status", headers={"Authorization": f"Bearer {other_token}"}).status_code == 200
        assert refused()
        devices._reload(force=True)
        devices.listing()
        assert refused() and device_id not in {d["id"] for d in client.get("/v1/devices").json()}
        waiting = devices.saver.pending.get(path)
        assert waiting is None or device_id not in waiting[0]  # what waits to be written never lists it
    # The space is back: the next write works and writes what is in memory, and the saver's waiting copy goes with it.
    pair(client, "Fifth phone")
    assert refused() and not devices.saver.pending.get(path)
    on_disk = json.loads(path.read_text())
    assert len(on_disk) == len(devices._devices) and all(record["id"] != device_id for record in on_disk.values())
    restarted = {d["id"] for d in Devices(client.app.state.settings.server.data_dir).listing()}
    assert device_id not in restarted and other_id in restarted


def test_a_removal_from_the_terminal_that_the_disk_could_not_take_leaves_the_phone_paired_until_it_can(client, monkeypatch):
    """The terminal is another process: when it cannot write, nothing was removed, and it says so. The server still has the
    phone, and removes it when the terminal runs again with room."""
    token, device_id = pair(client, "Doomed phone")
    opened = read_stream(client, "GET", "/v1/today/stream", token)
    until(lambda: opened.got)
    terminal = Devices(client.app.state.settings.server.data_dir)
    with monkeypatch.context() as disk:
        full_disk(disk, terminal)
        with pytest.raises(RemovalNotSaved):
            terminal.revoke_id(device_id)
        assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 200  # still paired, here too
        assert not opened.ended.is_set()
    again = Devices(client.app.state.settings.server.data_dir)  # a new run of the command, with room
    assert again.revoke_id(device_id) is not None
    assert opened.ended.wait(5)
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_a_removal_from_the_terminal_that_the_disk_could_not_take_says_in_the_log_that_the_phone_is_still_paired(client, monkeypatch):
    """The terminal cannot keep trying: its removal that could not be saved is not one, and its line in the gate's log says so
    (the server's says "not saved yet", because it saves it itself)."""
    token, device_id = pair(client, "Doomed phone")
    terminal = Devices(client.app.state.settings.server.data_dir)
    noted: list[tuple] = []
    terminal.note = lambda *what: noted.append(what)
    with monkeypatch.context() as disk:
        full_disk(disk, terminal)
        with pytest.raises(RemovalNotSaved):
            terminal.revoke_id(device_id, by="terminal", once=True)
    assert len(noted) == 1 and noted[0][2].endswith(", could not be saved, so it is still paired") and "not saved yet" not in noted[0][2]
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 200


@pytest.mark.parametrize("how", ["by_id", "forgetting"])
def test_the_savers_retry_does_not_put_back_a_phone_the_terminal_removed_meanwhile(client, how, monkeypatch):
    """A write of devices.json fails on a full disk, then another phone is removed from the terminal, then there is room and
    the saver retries. What waits is the unsaved removal, not an older copy of the file: both phones are gone from the file
    and from memory, and after a restart."""
    devices = client.app.state.devices
    token, device_id = pair(client, "Doomed phone")
    other_token, other_id = pair(client, "Other phone")
    keep_token, keep_id = pair(client, "Kept phone")
    path = devices._path
    with monkeypatch.context() as disk:
        full_disk(disk, devices)
        if how == "by_id":
            assert client.delete(f"/v1/devices/{device_id}").status_code == 503
        else:
            assert client.delete("/v1/pair", headers={"Authorization": f"Bearer {token}"}).status_code == 503
        assert path in devices.saver.pending  # something waits to be written
        made = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Late phone"}, headers=NO_TOKEN)
        assert made.status_code == 503  # a pairing that fails too must leave what waits as it was
        assert path in devices.saver.pending and path in devices.saver.again
        from_the_terminal(client, other_id, other_token)  # a process with room removes another phone, from the file
    assert devices.saver.retry() == 0  # room is back: the saver hands the write to the registry, which builds it from the file now
    ids = lambda: {d["id"] for d in client.get("/v1/devices").json()}  # noqa: E731
    on_disk = {record["id"] for record in json.loads(path.read_text()).values()}
    for gone in (device_id, other_id):
        assert gone not in on_disk and gone not in ids()
    assert keep_id in on_disk and keep_id in ids()
    for gone_token in (token, other_token):
        assert client.get("/v1/status", headers={"Authorization": f"Bearer {gone_token}"}).status_code == 401
    assert client.get("/v1/status", headers={"Authorization": f"Bearer {keep_token}"}).status_code == 200
    restarted = {d["id"] for d in Devices(client.app.state.settings.server.data_dir).listing()}
    assert device_id not in restarted and other_id not in restarted and keep_id in restarted


def test_the_command_line_says_so_and_leaves_the_phone_paired(tmp_path, monkeypatch):
    from test_devices_command import command, setup_folder

    config, registry = setup_folder(tmp_path)
    phone = next(item for item in registry.listing() if item["device_name"] == "Sam's iPhone")
    full_disk(monkeypatch)
    code, out = command(config, "revoke", phone["id"])
    assert code == 1 and "could not be saved" in out and "nothing was removed" in out and "still paired" in out
    assert "Traceback" not in out and "Removed" not in out
    monkeypatch.undo()
    assert phone["id"] in {item["id"] for item in Devices(tmp_path / "data").listing()}


# --- a call in flight ---

CALL_ENDS_WITHIN = 2.0  # seconds after the removal: the check runs every 0.2 s here (10 s in production) and the removal itself ends it at once


@pytest.mark.parametrize("remove", REMOVALS)
def test_a_call_in_flight_ends_when_its_device_is_removed(client, remove, monkeypatch):
    """June is speaking when the phone is removed: the socket closes, the answer is cancelled and nothing more is sent."""
    import time

    cancelled = []

    async def speaking(pause):
        try:
            while True:
                await asyncio.sleep(0.02)
                yield "word "
        except asyncio.CancelledError:
            cancelled.append(1)
            raise

    monkeypatch.setattr("june_server.routes.call._sample_words", speaking)
    sends = []  # (when the send began, whether it went out)
    real_send = streams.send_text

    async def spy(connection, text, **kwargs):
        began_at = time.monotonic()
        went = await real_send(connection, text, **kwargs)
        sends.append((began_at, went))
        return went

    monkeypatch.setattr("june_server.routes.call.send_text", spy)
    token, device_id = pair(client)
    with client.websocket_connect("/v1/call", headers={"Authorization": f"Bearer {token}"}) as socket:
        assert socket.receive_json() == {"type": "state", "state": "listening"}
        socket.send_json({"type": "say", "id": "t1", "text": "tell me something long"})
        while socket.receive_json()["type"] != "words":
            pass  # she is speaking now
        began = time.monotonic()
        remove(client, device_id, token)
        removed_at = time.monotonic()
        with pytest.raises(WebSocketDisconnect):
            while True:
                socket.receive_json()
        took = time.monotonic() - began
    assert took < CALL_ENDS_WITHIN
    # Words already on their way when the removal came may arrive; none was sent once it had: every send that began after the
    # removal was refused (a time-free check: the words that were already queued for the phone before it are not counted).
    assert not [when for when, went in sends if went and when > removed_at]
    until(lambda: cancelled)  # and the answer was cancelled, not left to run


@pytest.mark.parametrize("remove", REMOVALS)
@pytest.mark.parametrize("frame", [{"type": "say", "id": "t1", "text": "tell me something"}, {"type": "image", "id": "img_1"}])
def test_a_removed_devices_frame_on_an_open_call_is_not_acted_on(client, remove, frame, monkeypatch):
    """What comes in is checked as what goes out is. The close from ``watch`` is taken away here, so only the check on each
    received frame stands: the socket closes, no message is kept, no model is asked, no card is made."""
    acted = []

    async def no_watch(*args, **kwargs):
        return asyncio.create_task(asyncio.sleep(3600))  # nothing ends the call but the check on what the phone sends

    async def speaking(pause):
        acted.append("answer")
        yield "word "

    async def looked(send, socket, image_id, real):
        acted.append("image")

    monkeypatch.setattr("june_server.routes.call.watch", no_watch)
    monkeypatch.setattr("june_server.routes.call._sample_words", speaking)
    monkeypatch.setattr("june_server.routes.call._image", looked)
    kept = client.app.state.june.messages[:]
    asked = []
    original = type(client.app.state.june).add_your_message
    monkeypatch.setattr(type(client.app.state.june), "add_your_message", lambda self, *a, **k: asked.append(a) or original(self, *a, **k))
    token, device_id = pair(client)
    with client.websocket_connect("/v1/call", headers={"Authorization": f"Bearer {token}"}) as socket:
        assert socket.receive_json() == {"type": "state", "state": "listening"}
        remove(client, device_id, token)
        socket.send_json(frame)
        after = []
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                after.append(socket.receive_json())
    assert closed.value.code == 1008
    assert after == [] and acted == [] and asked == []  # nothing sent back, nothing started, nothing kept
    assert client.app.state.june.messages == kept


@pytest.mark.parametrize("remove", REMOVALS)
def test_a_removed_devices_input_on_an_open_live_view_is_not_acted_on(browsing, remove, monkeypatch):
    """The same for the live view: with the close from ``watch`` and the check between frames taken away, only the check on
    each received frame stands. The tap is not given to the browser and the socket closes."""
    client, june, fake = browsing

    async def no_watch(*args, **kwargs):
        return asyncio.create_task(asyncio.sleep(3600))

    monkeypatch.setattr("june_server.routes.browser.watch", no_watch)
    monkeypatch.setattr("june_server.routes.browser.TOKEN_CHECK", 3600.0)
    token, device_id = pair(client)
    with client.websocket_connect("/v1/browser/live", headers={"Authorization": f"Bearer {token}"}) as socket:
        socket.receive_json()
        socket.receive_json()
        remove(client, device_id, token)
        socket.send_json({"type": "tap", "x": 3, "y": 4})
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                socket.receive_json()
    assert closed.value.code == 1008
    assert ("tap", 3.0, 4.0) not in fake.inputs


# --- every stream sends through the one helper, and a removed device is sent nothing ---

SSE_ROUTES = ["/v1/today/stream", "/v1/tasks/{task_id}/events", "/v1/chat/messages", "/v1/chat/messages/{message_id}/reply"]


def test_every_streaming_route_sends_through_the_helper():
    """A stream sends content only through ``streams.guarded`` (event streams) or ``streams.send_text`` (sockets), and each
    socket also holds ``watch``. A route that sends in any other way fails here."""
    import inspect

    from june_server.routes import browser, call, chat, desk, today

    source = lambda module: inspect.getsource(module)  # noqa: E731
    for module in (today, desk, chat):
        assert "guarded(" in source(module), module.__name__
        assert "StreamingResponse(" not in source(module)  # the response is built by sse.response, around guarded()
    for module in (call, browser):
        text = source(module)
        assert "send_text(" in text and "watch(" in text, module.__name__
        assert ".send_text(" not in text.replace("await send_text(", "")  # no send of its own beside the helper


@pytest.mark.parametrize("remove", REMOVALS)
@pytest.mark.parametrize("path", SSE_ROUTES)
def test_a_removed_device_is_sent_no_new_item(client, path, remove, monkeypatch):
    """Items keep coming; the device is removed; at most the one item already on its way arrives, then the stream ends."""
    import json as jsonlib
    import time

    sent = []

    async def ticking(self, *args, **kwargs):
        while True:
            await asyncio.sleep(0.02)
            sent.append(1)
            yield ("delta" if path.startswith("/v1/chat") else "step", {"text": f"n{len(sent)}", "summary": f"n{len(sent)}"})

    class Live:
        events: list = []
        follow = ticking

    monkeypatch.setattr("june_server.threads.Reply.follow", ticking)
    monkeypatch.setattr("june_server.threads.Chat.follow", lambda self, message_id: (Live(), []))
    monkeypatch.setattr("june_server.tasks.TaskStore.follow", ticking)
    monkeypatch.setattr("june_server.today.TodayCards.follow", ticking)
    token, device_id = pair(client)
    opened = ROUTES[path](client, token)
    until(lambda: len(sent) >= 3 and opened.got)
    remove(client, device_id, token)
    sent_at_removal = len(sent)
    began = time.monotonic()
    assert opened.ended.wait(CALL_ENDS_WITHIN)
    assert time.monotonic() - began < CALL_ENDS_WITHIN
    numbers = [int(jsonlib.loads(line[6:]).get("text", "n0")[1:] or 0) for line in opened.got if line.startswith("data: ") and '"n' in line]
    assert numbers and max(numbers) <= sent_at_removal + 1  # items did arrive, and nothing newer than the one already on its way

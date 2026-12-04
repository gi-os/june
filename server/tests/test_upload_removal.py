"""A phone removed while it uploads: the server stops taking bytes and keeps nothing of what came (an image, a part of a
recording, a whole recording). One test for each route, each way of removing a device, and each moment: before the first
piece, in the middle, and as the last piece arrives."""

from __future__ import annotations

import asyncio
import json

import pytest

from conftest import PAIR_CODE
from june_server.devices import Devices
from test_meetings_record import PART, audio, home  # noqa: F401 (fixture)

PIECES = 4
MOMENTS = {"first": 0, "middle": 2, "last": PIECES}  # the piece before which the phone is removed (PIECES: after the last one)


def png(size: int = 4000) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * (size // 256 + 1)


def by_id(app, device_id, token):
    app.state.devices.revoke_id(device_id)


def forgetting(app, device_id, token):
    app.state.devices.revoke(token)


def terminal(app, device_id, token):
    Devices(app.state.settings.server.data_dir).revoke_id(device_id)  # another process changes the file


REMOVALS = [by_id, forgetting, terminal]


def second_phone(client):
    made = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Second phone"}, headers={"Authorization": ""})
    assert made.status_code == 200, made.text
    device_id = next(d["id"] for d in client.get("/v1/devices").json() if d["name"] == "Second phone")
    return made.json()["token"], device_id


def files(client) -> set[str]:
    root = client.app.state.settings.server.data_dir
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not p.name.endswith((".log", ".jsonl"))}


def kept(before: set[str], client) -> set[str]:
    """What a dropped upload could leave: a scratch file, a part, a recording, an image."""
    new = files(client) - before
    return {name for name in new if name.endswith(".tmp") or "parts-" in name or "audio.mp4" in name or "recording-" in name or name.startswith("uploads/")}


def send(client, method, path, token, data, content_type, *, remove, moment):
    """Send ``data`` in pieces over the real app, removing the phone before piece ``moment``. Returns (status, body)."""
    app = client.app
    cut = max(1, len(data) // PIECES)
    pieces = [data[start : start + cut] for start in range(0, len(data), cut)][:PIECES]

    async def drive():
        order = list(pieces)
        sent: list[dict] = []
        removed = False

        async def receive():
            nonlocal removed
            if not order:
                if not removed and moment == PIECES:
                    removed = True
                    remove()
                return {"type": "http.request", "body": b"", "more_body": False}
            index = PIECES - len(order)
            if not removed and index == moment:
                removed = True
                remove()
            return {"type": "http.request", "body": order.pop(0), "more_body": True}

        async def respond(message):
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": path, "raw_path": path.encode(),
            "query_string": b"", "scheme": "http", "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 50000), "app": app,
            "headers": [(b"authorization", f"Bearer {token}".encode()), (b"content-type", content_type.encode())],
        }
        await app(scope, receive, respond)
        status = next((m["status"] for m in sent if m["type"] == "http.response.start"), None)
        text = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        return status, text

    return client.portal.call(drive)


@pytest.mark.parametrize("moment", list(MOMENTS))
@pytest.mark.parametrize("removal", REMOVALS)
def test_an_image_from_a_removed_phone_is_not_taken(home, removal, moment):  # noqa: F811
    client = home.client
    token, device_id = second_phone(client)
    before = files(client)
    status, _ = send(client, "POST", "/v1/uploads", token, png(), "image/png", remove=lambda: removal(client.app, device_id, token), moment=MOMENTS[moment])
    assert status == 401
    assert kept(before, client) == set()
    assert not [name for name in files(client) - before if name.startswith("uploads/")]


@pytest.mark.parametrize("moment", list(MOMENTS))
@pytest.mark.parametrize("removal", REMOVALS)
def test_a_part_from_a_removed_phone_is_not_kept_and_the_upload_is_taken_back(home, removal, moment):  # noqa: F811
    client = home.client
    token, device_id = second_phone(client)
    meeting = home.new()["id"]
    upload = home.start(meeting)
    before = files(client)
    status, _ = send(client, "PUT", f"/v1/meetings/{meeting}/uploads/{upload}/parts/1", token, bytes(PART), "application/octet-stream",
                     remove=lambda: removal(client.app, device_id, token), moment=MOMENTS[moment])
    assert status == 401
    assert kept(before, client) == set()
    assert client.get(f"/v1/meetings/{meeting}/uploads/{upload}").status_code == 404  # the owner's listing shows no upload
    assert home.get(meeting)["recording"] == "none"  # the meeting has not moved on


@pytest.mark.parametrize("moment", list(MOMENTS))
@pytest.mark.parametrize("removal", REMOVALS)
def test_a_recording_from_a_removed_phone_is_not_kept_and_not_transcribed(home, removal, moment):  # noqa: F811
    client = home.client
    token, device_id = second_phone(client)
    meeting = home.new()["id"]
    before = files(client)
    status, _ = send(client, "POST", f"/v1/meetings/{meeting}/recording", token, audio(3000), "audio/mp4",
                     remove=lambda: removal(client.app, device_id, token), moment=MOMENTS[moment])
    assert status == 401
    assert kept(before, client) == set()
    assert home.get(meeting)["recording"] == "none"  # not transcribing, not anything
    assert home.meetings.transcriber.calls == []
    titles = [item["title"] for item in client.get("/v1/activity").json()["items"]]
    assert titles.count("An upload from a removed device was dropped") == 1


def test_a_phone_that_hangs_up_in_the_middle_leaves_nothing_and_no_trace(home, caplog):  # noqa: F811
    from starlette.requests import ClientDisconnect

    client = home.client
    token, device_id = second_phone(client)
    meeting = home.new()["id"]
    before = files(client)

    async def drive():
        sent = []
        calls = [0]

        async def receive():
            calls[0] += 1
            if calls[0] == 1:
                return {"type": "http.request", "body": audio(3000)[:1000], "more_body": True}
            return {"type": "http.disconnect"}

        async def respond(message):
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": f"/v1/meetings/{meeting}/recording",
            "raw_path": b"", "query_string": b"", "scheme": "http", "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 50000),
            "app": client.app, "headers": [(b"authorization", f"Bearer {token}".encode()), (b"content-type", b"audio/mp4")],
        }
        await client.app(scope, receive, respond)

    with caplog.at_level("ERROR"):
        client.portal.call(drive)
    assert kept(before, client) == set()
    assert home.get(meeting)["recording"] == "none"
    assert not [record for record in caplog.records if "ASGI" in record.getMessage() or "ClientDisconnect" in record.getMessage()]

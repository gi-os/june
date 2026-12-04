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


# --- a recording that arrived in full before the phone was removed ---


def sent_and_removed(home, removal):
    """A recording the second phone sent in full (the model is still reading it) and then the phone is removed."""
    client = home.client
    token, device_id = second_phone(client)
    home.meetings.transcriber.delay = 30  # still being transcribed
    meeting = home.new()["id"]
    answer = client.post(f"/v1/meetings/{meeting}/recording", content=audio(3000), headers={"Content-Type": "audio/mp4", "Authorization": f"Bearer {token}"})
    assert answer.status_code == 202
    removal(client.app, device_id, token)
    client.get("/v1/status")  # a request from the owner: the server looks at its devices (a removal from the terminal is seen here)
    return meeting


def held_card(client, meeting):
    cards = [card for card in client.get("/v1/today").json()["cards"] if card["title"].startswith("A recording from")]
    return next((card for card in cards if card["actions"] and card["actions"][0]["target"] == meeting), None)


@pytest.mark.parametrize("removal", REMOVALS)
def test_a_recording_that_arrived_in_full_is_held_not_transcribed_and_the_owner_is_asked(home, removal):  # noqa: F811
    meeting = sent_and_removed(home, removal)
    card = held_card(home.client, meeting)
    assert card is not None
    assert card["title"] == "A recording from 'Second phone', which you removed, wasn't transcribed"
    assert [(action["label"], action["kind"]) for action in card["actions"]] == [("Transcribe", "server"), ("Delete", "server")]
    assert home.get(meeting)["progress"]["stage"] == "failed"  # not being transcribed
    assert any("audio.mp4" in name for name in files(home.client))  # the audio is kept, for the owner to decide


def test_transcribe_on_a_held_recording_goes_on_as_before(home):  # noqa: F811
    meeting = sent_and_removed(home, by_id)
    home.meetings.transcriber.delay = 0
    card = held_card(home.client, meeting)
    done = home.client.post(f"/v1/cards/{card['id']}/actions/{card['actions'][0]['id']}")
    assert done.status_code == 200
    assert home.finished(meeting)["recording"] == "done"
    assert held_card(home.client, meeting) is None


def test_delete_on_a_held_recording_removes_the_audio_and_the_card(home):  # noqa: F811
    meeting = sent_and_removed(home, by_id)
    card = held_card(home.client, meeting)
    done = home.client.post(f"/v1/cards/{card['id']}/actions/{card['actions'][1]['id']}")
    assert done.status_code == 200
    assert held_card(home.client, meeting) is None
    assert not any("audio.mp4" in name for name in files(home.client))
    assert home.get(meeting)["recording"] == "none"
    titles = [item["title"] for item in home.client.get("/v1/activity").json()["items"]]
    assert titles.count("Deleted a recording from a removed device") == 1  # one line in What June Did


def test_a_held_recording_is_not_opened_or_sent_anywhere_before_the_owner_chooses(home, monkeypatch):  # noqa: F811
    """After the phone is removed and before Transcribe: the audio is not read, not given to the transcriber, not measured for
    anything but its size."""
    from pathlib import Path

    meeting = sent_and_removed(home, by_id)
    opened = []
    for name in ("open", "read_bytes", "read_text"):
        original = getattr(Path, name)

        def spy(self, *args, _original=original, _name=name, **kwargs):
            if self.name == "audio.mp4":
                opened.append(_name)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, spy)
    calls_before = len(home.meetings.transcriber.calls)
    assert held_card(home.client, meeting) is not None  # Today is read
    home.get(meeting)  # and the meeting
    home.client.get("/v1/meetings")
    assert opened == []  # the file was not opened by anything
    assert len(home.meetings.transcriber.calls) == calls_before  # nothing was sent to be transcribed after the removal


def test_a_hold_stands_even_when_the_cancel_never_arrives(home, monkeypatch):  # noqa: F811
    """The hold rests on what ``_process`` checks, not on a cancel sent from another thread. The cancel is taken away and a
    transcriber that returns after the hold was set is let go: no transcript, no notes, the audio is still there, the card is up."""
    from june_server.meetings import Meetings
    from june_server.transcribe import FakeTranscriber

    class Gated(FakeTranscriber):
        async def transcribe(self, audio, content_type, on_progress=None):
            self.started.set()
            await self.release.wait()
            return await super().transcribe(audio, content_type, on_progress)

    client = home.client
    gate = Gated(home.meetings.transcriber.segments)
    gate.started, gate.release = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
    home.meetings.transcriber = gate
    monkeypatch.setattr(Meetings, "_cancel_on_its_loop", staticmethod(lambda job: None))  # the cancel never arrives
    token, device_id = second_phone(client)
    meeting = home.new()["id"]
    answer = client.post(f"/v1/meetings/{meeting}/recording", content=audio(3000), headers={"Content-Type": "audio/mp4", "Authorization": f"Bearer {token}"})
    assert answer.status_code == 202
    from helpers import until

    until(lambda: gate.started.is_set())  # the model is reading it
    by_id(client.app, device_id, token)
    until(lambda: held_card(client, meeting) is not None)
    assert home.meetings._records[meeting].job is None  # the hold took it from the record
    client.portal.call(gate.release.set)  # the transcriber returns after the hold was set
    for _ in range(10):  # and the loop gets time to go on with it
        client.portal.call(asyncio.sleep, 0.05)
    record = home.meetings._records[meeting]
    assert record.pending is None and not record.transcript and not record.meeting.notes  # nothing was kept of it
    assert any("audio.mp4" in name for name in files(client))  # the audio is left
    assert held_card(client, meeting) is not None  # and the card is up


# --- a recording held after its sound is gone, and one that had already failed ---


def sent_by_second_phone(home, token, data=3000):
    meeting = home.new()["id"]
    answer = home.client.post(f"/v1/meetings/{meeting}/recording", content=audio(data), headers={"Content-Type": "audio/mp4", "Authorization": f"Bearer {token}"})
    assert answer.status_code == 202
    return meeting


def act(client, card, label):
    action = next(a for a in card["actions"] if a["label"] == label)
    return client.post(f"/v1/cards/{card['id']}/actions/{action['id']}")


@pytest.fixture
def writing_blocked(home, monkeypatch):
    """The words are saved (and the sound is gone) and the model is still writing the notes."""
    gate = {}

    async def complete(messages, **options):
        if str(messages[0].get("content", "")).startswith(("You write notes", "Join these notes")):
            gate["started"].set()
            await gate["release"].wait()
        return await original(messages, **options)

    original = home.brain.complete
    gate["started"], gate["release"] = home.client.portal.call(asyncio.Event), home.client.portal.call(asyncio.Event)
    monkeypatch.setattr(home.brain, "complete", complete)
    return gate


def test_a_recording_removed_while_its_notes_are_written_is_held_with_its_words(home, writing_blocked):  # noqa: F811
    from helpers import until

    client = home.client
    token, device_id = second_phone(client)
    meeting = sent_by_second_phone(home, token)
    until(lambda: writing_blocked["started"].is_set())  # the words are saved, the sound is gone, the notes are being written
    assert not any("audio.mp4" in name for name in files(client))
    by_id(client.app, device_id, token)
    card = until(lambda: held_card(client, meeting))  # held, though there is no audio left to count
    assert card["title"] == "A recording from 'Second phone', which you removed, wasn't transcribed"
    client.portal.call(writing_blocked["release"].set)
    for _ in range(10):
        client.portal.call(asyncio.sleep, 0.05)
    record = home.meetings._records[meeting]
    assert record.pending is not None and not record.meeting.notes  # no notes were written for a held recording
    assert home.get(meeting)["progress"]["stage"] == "failed"
    assert client.get(f"/v1/meetings/{meeting}/transcript").status_code == 404  # its words are not shown ...
    assert "Welcome" not in (home.meetings.read_for_model(meeting, {"tainted": False}) or "")  # ... nor read by the model at home
    done = act(client, card, "Transcribe")
    assert done.status_code == 200
    assert home.finished(meeting)["recording"] == "done"  # the notes come from the words that were kept
    assert held_card(client, meeting) is None
    assert len(client.get(f"/v1/meetings/{meeting}/transcript").json()["segments"]) == 4  # and now they are there


def test_delete_on_a_held_recording_with_words_drops_the_words_too(home, writing_blocked):  # noqa: F811
    from helpers import until

    client = home.client
    token, device_id = second_phone(client)
    meeting = sent_by_second_phone(home, token)
    until(lambda: writing_blocked["started"].is_set())
    by_id(client.app, device_id, token)
    card = until(lambda: held_card(client, meeting))
    assert act(client, card, "Delete").status_code == 200
    record = home.meetings._records[meeting]
    assert record.pending is None and not record.transcript and not record.meeting.notes
    assert held_card(client, meeting) is None and home.get(meeting)["recording"] == "none"
    assert client.get(f"/v1/meetings/{meeting}/transcript").status_code == 404  # its words were never shown
    client.portal.call(writing_blocked["release"].set)  # the model answers late: nothing comes back
    for _ in range(10):
        client.portal.call(asyncio.sleep, 0.05)
    assert home.meetings._records[meeting].pending is None and not home.meetings._records[meeting].meeting.notes


@pytest.mark.parametrize("removal", REMOVALS)
def test_a_recording_that_failed_and_waits_for_its_retry_is_held_when_its_phone_is_removed(home, removal):  # noqa: F811
    from helpers import until
    from june_server.transcribe import TranscribeError

    client = home.client
    home.meetings.transcriber.error = TranscribeError("The transcriber did not answer")
    token, device_id = second_phone(client)
    meeting = sent_by_second_phone(home, token)
    home.finished(meeting, "failed")
    assert any("audio.mp4" in name for name in files(client))  # kept for the retry
    removal(client.app, device_id, token)
    client.get("/v1/status")
    card = until(lambda: held_card(client, meeting))
    assert [a["label"] for a in card["actions"]] == ["Transcribe", "Delete"]
    asked = len(home.meetings.transcriber.calls)
    assert client.post(f"/v1/meetings/{meeting}/recording/retry").status_code == 409  # Retry does not read a held recording
    assert len(home.meetings.transcriber.calls) == asked
    home.meetings.transcriber.error = None
    assert act(client, card, "Transcribe").status_code == 200
    assert home.finished(meeting)["recording"] == "done"


def test_a_recording_that_failed_stays_open_to_retry_when_another_phone_is_removed(home):  # noqa: F811
    from june_server.transcribe import TranscribeError

    client = home.client
    home.meetings.transcriber.error = TranscribeError("The transcriber did not answer")
    token, device_id = second_phone(client)
    meeting = home.new()["id"]
    owner_token = client.headers["Authorization"].removeprefix("Bearer ")
    answer = client.post(f"/v1/meetings/{meeting}/recording", content=audio(3000), headers={"Content-Type": "audio/mp4", "Authorization": f"Bearer {owner_token}"})
    assert answer.status_code == 202
    home.finished(meeting, "failed")
    by_id(client.app, device_id, token)  # a different phone goes
    client.get("/v1/status")
    assert held_card(client, meeting) is None
    home.meetings.transcriber.error = None
    assert client.post(f"/v1/meetings/{meeting}/recording/retry").status_code == 202
    assert home.finished(meeting)["recording"] == "done"


def test_a_transcribe_that_cannot_start_leaves_the_recording_held(home):  # noqa: F811
    from june_server.errors import ApiError
    from june_server.transcribe import TranscribeError

    client = home.client
    home.meetings.transcriber.error = TranscribeError("The transcriber did not answer")
    token, device_id = second_phone(client)
    meeting = sent_by_second_phone(home, token)
    home.finished(meeting, "failed")
    by_id(client.app, device_id, token)
    client.get("/v1/status")
    record = home.meetings._records[meeting]
    assert record.held
    record.job = None
    home.meetings._audio(record).unlink()  # the sound is gone and there are no words: the retry refuses
    with pytest.raises(ApiError):
        home.meetings.transcribe_held(meeting)
    assert record.held == "Second phone"  # still held, not let go by the refused try


# --- a removal the hold did not see: the work asks whether its sender is still there ---


def test_a_phone_removed_while_its_parts_are_joined_is_held_not_transcribed(home, monkeypatch):  # noqa: F811
    """The removal lands after the upload is finished and before the work starts, when ``hold_for_device`` finds no job."""
    from june_server.meetings import Meetings

    client = home.client
    token, device_id = second_phone(client)
    begin = Meetings._begin

    def removed_first(self, record, **more):
        by_id(client.app, device_id, token)
        return begin(self, record, **more)

    monkeypatch.setattr(Meetings, "_begin", removed_first)
    meeting = sent_by_second_phone(home, token)
    monkeypatch.setattr(Meetings, "_begin", begin)
    for _ in range(10):
        client.portal.call(asyncio.sleep, 0.05)
    card = held_card(client, meeting)
    assert card is not None and card["title"] == "A recording from 'Second phone', which you removed, wasn't transcribed"
    assert home.meetings.transcriber.calls == []  # never read
    assert home.get(meeting)["progress"]["stage"] == "failed" and not home.meetings._records[meeting].meeting.notes
    assert any("audio.mp4" in name for name in files(client))
    home.meetings.transcriber.delay = 0
    assert act(client, card, "Transcribe").status_code == 200  # the owner's choice goes ahead though the phone is gone
    assert home.finished(meeting)["recording"] == "done"


def test_a_removal_seen_late_holds_before_the_notes_are_written(home, monkeypatch):  # noqa: F811
    """The server was off when the phone was removed (``hold_for_device`` never ran): the work, picked up again, asks."""
    from helpers import until
    from june_server.meetings import Meetings
    from june_server.transcribe import FakeTranscriber

    class Gated(FakeTranscriber):
        async def transcribe(self, audio, content_type, on_progress=None):
            self.started.set()
            await self.release.wait()
            return await super().transcribe(audio, content_type, on_progress)

    client = home.client
    gate = Gated(home.meetings.transcriber.segments)
    gate.started, gate.release = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
    home.meetings.transcriber = gate
    monkeypatch.setattr(Meetings, "hold_for_device", lambda self, device_id, name: [])  # the removal was not seen as it happened
    token, device_id = second_phone(client)
    meeting = sent_by_second_phone(home, token)
    until(lambda: gate.started.is_set())
    by_id(client.app, device_id, token)
    client.portal.call(gate.release.set)
    card = until(lambda: held_card(client, meeting))
    record = home.meetings._records[meeting]
    assert card is not None and not record.meeting.notes and record.held == "Second phone"
    assert any("audio.mp4" in name for name in files(client))  # the sound was not forgotten
    assert client.get(f"/v1/meetings/{meeting}/transcript").status_code == 404  # and the words are not shown


def test_a_removal_seen_only_after_the_notes_are_written_holds_them_back(home, monkeypatch, writing_blocked):  # noqa: F811
    """Nothing reaches the server while the model writes (the terminal removed the phone), so the hook never fires: the work asks
    again when the model answers, and the notes are not kept."""
    from helpers import until
    from june_server.meetings import Meetings

    client = home.client
    monkeypatch.setattr(Meetings, "hold_for_device", lambda self, device_id, name: [])
    token, device_id = second_phone(client)
    meeting = sent_by_second_phone(home, token)
    until(lambda: writing_blocked["started"].is_set())
    by_id(client.app, device_id, token)
    client.portal.call(writing_blocked["release"].set)
    card = until(lambda: held_card(client, meeting))
    record = home.meetings._records[meeting]
    assert card is not None and not record.meeting.notes and record.held == "Second phone"
    assert record.pending is not None  # the words stay for the owner, hidden
    assert client.get(f"/v1/meetings/{meeting}/transcript").status_code == 404


def test_a_removal_seen_only_after_the_words_come_back_holds_them_back(home, monkeypatch):  # noqa: F811
    from helpers import until
    from june_server.meetings import Meetings
    from june_server.transcribe import FakeTranscriber

    class Gated(FakeTranscriber):
        async def transcribe(self, audio, content_type, on_progress=None):
            self.started.set()
            await self.release.wait()
            return await super().transcribe(audio, content_type, on_progress)

    client = home.client
    gate = Gated(home.meetings.transcriber.segments)
    gate.started, gate.release = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
    home.meetings.transcriber = gate
    monkeypatch.setattr(Meetings, "hold_for_device", lambda self, device_id, name: [])
    token, device_id = second_phone(client)
    meeting = sent_by_second_phone(home, token)
    until(lambda: gate.started.is_set())
    by_id(client.app, device_id, token)
    client.portal.call(gate.release.set)
    until(lambda: held_card(client, meeting))
    record = home.meetings._records[meeting]
    assert record.pending is None and not record.transcript  # nothing of it was kept: the sound stays for the owner
    assert any("audio.mp4" in name for name in files(client))

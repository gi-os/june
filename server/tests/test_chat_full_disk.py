"""A chat message on a full disk (#833): a 503 in the saver's own words, never a bare 500 and never a traceback.

A message that can't be written is not kept anywhere (not in the history, not answered, not queued), like any change
that gives something and could not be saved (saving.py). A disk that takes only part of the line is cut back, so the log
never holds half a line for the next message to be glued to. The disk here is a stand-in that says "no space left", and
one real file size limit in another process.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

import june_server
from helpers import until
from june_server import clock, saving
from june_server.models import Message
from june_server.saving import NotSaved, append_line
from test_real_server import frozen, real, real_settings  # noqa: F401 (fixtures)
from test_threads import Events, events_of, history, june, queue, send, tool  # noqa: F401 (june is a fixture)

FULL = "June couldn't save that because the disk is full, so nothing changed. Free some space on the server's disk and try again."
NO_SPACE = (errno.ENOSPC, "No space left on device")


class Disk:
    """A stand-in for the disk under a log. With ``room`` set it takes that many more bytes, then takes only part of a line (a
    short write) and then says there is no space left, as a full disk does. With ``room`` None it writes as usual."""

    def __init__(self) -> None:
        self.room: int | None = None

    def __call__(self, descriptor, data):
        if self.room is None:
            return os.write(descriptor, data)
        take = min(len(data), self.room)
        if take == 0:
            raise OSError(*NO_SPACE)
        written = os.write(descriptor, bytes(data[:take]))
        self.room -= written
        return written


@pytest.fixture
def disk(monkeypatch):
    stand_in = Disk()
    monkeypatch.setattr(saving, "_write_bytes", stand_in)
    return stand_in


def refusing(*words: bytes):
    """A disk that refuses a line that holds any of these words, and takes the rest."""

    def write(descriptor, data):
        if any(word in bytes(data) for word in words):
            raise OSError(*NO_SPACE)
        return os.write(descriptor, data)

    return write


def state_of(client):
    return client.app.state.june


def chat_log(client) -> Path:
    return state_of(client).settings.server.data_dir / "chat.jsonl"


# --- a line is written whole or not at all -----------------------------------------------------------------------


def test_a_line_the_disk_takes_only_part_of_is_cut_back_so_the_log_never_holds_half_a_line(tmp_path, disk):
    log = tmp_path / "chat.jsonl"
    append_line(log, '{"id": "one"}\n')
    before = log.read_bytes()
    disk.room = 7  # room for part of the next line, then none
    with pytest.raises(NotSaved) as refused:
        append_line(log, '{"id": "two"}\n')
    assert (refused.value.status, refused.value.code, refused.value.kept) == (503, "unavailable", False)
    assert refused.value.message == FULL and str(tmp_path) not in refused.value.message  # in words, and never with the path
    assert log.read_bytes() == before  # no fragment is left
    disk.room = None
    append_line(log, '{"id": "three"}\n')
    assert [json.loads(line)["id"] for line in log.read_text().splitlines()] == ["one", "three"]


def test_a_log_that_cannot_be_opened_is_not_saved_in_words_too(tmp_path, monkeypatch):
    def full(*_):
        raise OSError(*NO_SPACE)

    monkeypatch.setattr(saving.os, "open", full)
    with pytest.raises(NotSaved) as refused:
        append_line(tmp_path / "chat.jsonl", "{}\n")
    assert refused.value.message == FULL


def test_a_real_size_limit_cuts_the_half_line_back_too(tmp_path):
    """The kernel's own short write, in another process so that the limit is not the test run's: the first line fits, the second
    crosses the limit (the disk took part of it), and the file is as it was after the first."""
    script = textwrap.dedent(
        """
        import resource, sys
        from pathlib import Path
        from june_server.saving import NotSaved, append_line

        log = Path(sys.argv[1])
        append_line(log, '{"id": "one"}\\n')
        whole = log.read_bytes()
        resource.setrlimit(resource.RLIMIT_FSIZE, (len(whole) + 10, resource.RLIM_INFINITY))
        try:
            append_line(log, '{"id": "two", "text": "' + "x" * 200 + '"}\\n')
        except NotSaved as problem:
            print("refused", problem.status, problem.kept)
        print("as it was", log.read_bytes() == whole)
        """
    )
    source = Path(june_server.__file__).resolve().parent.parent
    ran = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "chat.jsonl")], capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": str(source)},
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.splitlines() == ["refused 503 False", "as it was True"]


# --- a message of the owner's -------------------------------------------------------------------------------------


def test_a_chat_message_on_a_full_disk_is_a_503_in_words_and_nothing_is_kept(june, disk, caplog):
    june.brain.then("a first answer").then("an answer")
    assert send(june, "hello")[-1][0] == "done"
    held, shown = chat_log(june).read_bytes(), history(june)
    disk.room = 0
    with caplog.at_level(logging.DEBUG):
        refused = june.post("/v1/chat/messages", json={"text": "are you there?"})
    assert refused.status_code == 503
    assert refused.json() == {"error": {"code": "unavailable", "message": FULL}}
    assert chat_log(june).read_bytes() == held  # not written, and not half written
    assert history(june) == shown and len(state_of(june).messages) == len(shown)  # not in the history either
    assert queue(june) == {"thread": "main", "working": False, "items": []}  # not started, not waiting
    assert june.brain.asked() == ["hello"]  # no model was asked
    assert "Traceback" not in caplog.text and not [record for record in caplog.records if record.exc_info]
    disk.room = None  # room is back: the same message goes through, so nothing was left stuck
    again = send(june, "are you there?")
    assert again[-1][0] == "done" and again[-1][1]["text"] == "an answer"
    assert [m["text"] for m in history(june)[-2:]] == ["are you there?", "an answer"]


def test_the_half_line_a_full_disk_took_never_costs_the_next_message(june, disk):
    june.brain.then("one").then("two")
    send(june, "first")
    disk.room = 30  # part of the next line fits
    assert june.post("/v1/chat/messages", json={"text": "second"}).status_code == 503
    disk.room = None
    send(june, "third")
    lines = [json.loads(line) for line in chat_log(june).read_text().splitlines()]  # every line is whole
    assert [line["text"] for line in lines] == ["first", "one", "third", "two"]


def test_an_answer_the_disk_cannot_take_ends_the_stream_with_the_reason_not_a_general_failure(june, monkeypatch, caplog):
    june.brain.then("an answer nobody can keep")
    monkeypatch.setattr(saving, "_write_bytes", refusing(b'"role":"june"'))  # her message is the one it refuses
    with caplog.at_level(logging.DEBUG):
        events = send(june, "hello")
    assert events[-1] == ("error", {"code": "unavailable", "message": FULL})
    assert "Something went wrong" not in json.dumps(events)
    assert "Traceback" not in caplog.text and not [record for record in caplog.records if record.exc_info]
    assert [m["role"] for m in history(june)] == ["you"]  # kept nowhere: the history shows what the disk holds


def test_a_waiting_message_the_disk_cannot_take_at_its_turn_ends_with_the_reason_and_the_next_one_goes_on(june, monkeypatch):
    go = threading.Event()
    june.brain.then("first answer", hold=go).then("third answer")
    with contextlib.ExitStack() as streams:
        first = streams.enter_context(june.stream("POST", "/v1/chat/messages", json={"text": "first"}))
        until(june.brain.holding.is_set)
        second = Events(streams.enter_context(june.stream("POST", "/v1/chat/messages", json={"text": "second"})))
        third = Events(streams.enter_context(june.stream("POST", "/v1/chat/messages", json={"text": "third"})))
        assert second.next()[0] == "queued" and third.next()[0] == "queued"
        monkeypatch.setattr(saving, "_write_bytes", refusing(b'"text":"second"'))  # the disk fills up before its turn
        go.set()
        assert events_of(first)[-1][1]["text"] == "first answer"
        assert second.rest() == [("error", {"code": "unavailable", "message": FULL})]
        assert third.rest()[-1][1]["text"] == "third answer"  # the lane went on
    assert [(m["role"], m["text"]) for m in history(june)] == [
        ("you", "first"), ("june", "first answer"), ("you", "third"), ("june", "third answer"),
    ]
    assert june.brain.asked() == ["first", "third"] and queue(june)["items"] == []


def test_a_message_in_a_side_thread_on_a_full_disk_is_a_503_and_the_thread_is_as_it_was(june, disk):
    june.brain.then("main answer")
    send(june, "hello")
    asked = history(june)[0]
    thread = june.post("/v1/chat/threads", json={"from": {"kind": "message", "id": asked["id"]}}).json()["id"]
    before = history(june, thread)
    disk.room = 0
    refused = june.post("/v1/chat/messages", json={"text": "about that", "thread": thread})
    assert refused.status_code == 503 and refused.json()["error"] == {"code": "unavailable", "message": FULL}
    assert history(june, thread) == before and queue(june, thread)["working"] is False
    june.brain.then("thread answer")
    disk.room = None
    done = send(june, "about that", thread=thread)
    assert done[-1][1]["text"] == "thread answer"


def test_a_note_the_disk_cannot_take_does_not_stop_the_thread_and_is_not_half_kept(june, monkeypatch):
    go = threading.Event()
    june.brain.then(tool("what_i_can_do"), hold=go)  # the round after the tool is never asked: the note stops it
    with contextlib.ExitStack() as streams:
        first = streams.enter_context(june.stream("POST", "/v1/chat/messages", json={"text": "start"}))
        until(june.brain.holding.is_set)
        assert june.post("/v1/chat/steer", json={"text": "and one more thing"}).status_code == 200
        monkeypatch.setattr(saving, "_write_bytes", refusing(b"and one more thing"))
        go.set()
        events = events_of(first)  # the note is read before the next round, and the disk can't take it
    assert events[-1] == ("error", {"code": "unavailable", "message": FULL})
    until(lambda: queue(june)["working"] is False)  # the note became a message of its own (``_leftover``), refused the same way
    assert [m["text"] for m in history(june)] == ["start"] and queue(june)["items"] == []
    monkeypatch.setattr(saving, "_write_bytes", os.write)  # room is back: the thread was not left stuck
    june.brain.then("fine")
    assert send(june, "again")[-1][1]["text"] == "fine"


# --- June's own lines ------------------------------------------------------------------------------------------


def test_a_line_of_junes_own_the_disk_cannot_take_is_not_kept_either_and_raises_the_same_words(june, disk):
    state = state_of(june)
    shown = len(state.messages)
    disk.room = 0
    line = Message(id="msg_say_test", role="june", text="A line", created_at=clock.now(), where="local", memory=[], tools=[], skills=[], model="")
    with pytest.raises(NotSaved) as refused:
        state.keep(line)
    assert refused.value.message == FULL and len(state.messages) == shown


def test_the_news_about_a_full_disk_does_not_fail_when_its_own_line_cannot_be_kept(june, disk, caplog):
    state = state_of(june)
    disk.room = 0
    with caplog.at_level(logging.DEBUG):
        state._disk_news("full", "The server's disk is full, so June can't save what you change.")  # the card goes up, the chat line can't
    assert "card_disk_full" in state.today.cards
    assert not [record for record in caplog.records if record.exc_info]

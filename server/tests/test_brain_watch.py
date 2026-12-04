"""The brain watch: the model box gone, back, slow after a switch of models, and what was missed (brain_watch.py)."""

import dataclasses
import datetime as dt
import functools
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import contract
from helpers import live
from june_server import brain_watch, home, probe, selftest
from june_server.brain import LocalModel
from june_server.brain_watch import CARD_ID, BrainWatch, said
from june_server.config import BrainSettings, CheckinSettings, GpuSettings, WorkerSettings
from june_server.sentinel import LOG_GONE
from june_server.doctor import Doctor
from test_chat import send
from test_gate import FakeRun, tool_call
from test_real_server import real_settings, start  # noqa: F401 (fixture)

MAIN, FAST = "main-model", "fast-model"


class Box:
    """A model server that keeps one model loaded at a time, like the one at home.

    ``down`` drops every connection. A request for a model other than the loaded one waits ``swap`` seconds before
    its first piece. ``hold`` keeps every answer from starting until it is set (``held`` picks which, by the last line
    of what you said). Each reply says ``re: `` and the last line of the last thing you said, so a test can tell which
    message was answered."""

    def __init__(self) -> None:
        self.down = False
        self.drop_after: int | None = None  # take this many requests, then go away
        self.replies: list = []  # a reply to send instead of "re: …": text, or {"tool_calls": [...]}
        self.loaded = MAIN
        self.swap = 0.0
        self.hold = threading.Event()
        self.hold.set()
        self.held = lambda said: True
        self.calls: list[dict] = []
        box = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 (the name http.server wants)
                if box.down:
                    self.close_connection = True
                    return
                self._send({"data": [{"id": MAIN}, {"id": FAST}]})

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if box.drop_after is not None and len(box.calls) >= box.drop_after:
                    box.down = True
                if box.down:
                    self.close_connection = True
                    return
                box.calls.append(body)
                said = next((m["content"] for m in reversed(body["messages"]) if m["role"] == "user"), "")
                last = (said.strip().splitlines() or [""])[-1] if isinstance(said, str) else ""
                if box.held(last):
                    box.hold.wait(30)
                if body["model"] != box.loaded:
                    time.sleep(box.swap)
                    box.loaded = body["model"]
                reply = "re: " + last if isinstance(said, str) else "ok"
                if box.replies and body.get("tools"):
                    reply = box.replies.pop(0)
                if not body.get("stream"):
                    self._send({"choices": [{"message": {"role": "assistant", "content": reply}}]})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                deltas = [{"reasoning_content": "short."}]
                if isinstance(reply, str):
                    deltas.append({"content": reply})
                else:
                    deltas += [{"tool_calls": [{"index": i, **call}]} for i, call in enumerate(reply["tool_calls"])]
                for delta in deltas:
                    self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n')

            def _send(self, payload: dict) -> None:
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            block_on_close = False

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.hold.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def box():
    found = Box()
    yield found
    found.close()


@pytest.fixture
def june(real_settings, box):  # noqa: F811
    """A home server on the box, with nothing else using the model (no check-ins, no background work)."""
    settings = dataclasses.replace(
        real_settings,
        gpu=GpuSettings(base_url=box.url, main_model=MAIN, fast_model=FAST),
        checkins=CheckinSettings(enabled=False),
        worker=WorkerSettings(enabled=False),
    )
    client = start(settings)
    state = client.app.state.june
    watch: BrainWatch = state.brain_watch
    watch.first_look = 3600  # the test looks when it wants to
    watch.tell_after = dt.timedelta(0)
    yield SimpleNamespace(client=client, state=state, watch=watch, data=settings.server.data_dir, settings=settings)
    client.__exit__(None, None, None)


def look(june) -> bool:
    return june.client.portal.call(june.watch.look_now)


def chat(june) -> list[dict]:
    return june.client.get("/v1/chat/messages", params={"limit": 200}).json()


def lines(june, start: str) -> list[str]:
    return [m["text"] for m in chat(june) if m["role"] == "june" and m["text"].startswith(start)]


def until(check, seconds: float = 15.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError("waited too long")


def in_thread(june, thread: str, start: str) -> list[str]:
    inside = june.client.get("/v1/chat/messages", params={"thread": thread}).json()
    return [m["text"] for m in inside if m["role"] == "june" and m["text"].startswith(start)]


def side_thread(june, text: str) -> str:
    """A side thread from a message of yours in main."""
    send(june.client, text=text)
    asked = next(m for m in chat(june) if m["text"] == text)
    return june.client.post("/v1/chat/threads", json={"from": {"kind": "message", "id": asked["id"]}}).json()["id"]


def reply_to(june, message_id: str) -> list[tuple[str, dict]]:
    with june.client.stream("GET", f"/v1/chat/messages/{message_id}/reply") as response:
        return list(live(response, contract.CHAT_EVENTS))


def gone_for_a_while(june, box) -> None:
    box.down = True
    assert look(june) is False  # first seen gone
    assert look(june) is False  # and still gone: you're told


# --- gone and back ------------------------------------------------------------------------------------------------


def test_a_box_that_is_gone_is_told_once_on_today_and_in_chat(june, box):
    gone_for_a_while(june, box)
    look(june)
    look(june)
    told = lines(june, "i can't think right now: the model box hasn't answered since ")
    assert len(told) == 1 and told[0].endswith("i'll answer what you send once it's back")
    card = next(c for c in june.client.get("/v1/today").json()["cards"] if c["id"] == CARD_ID)
    assert card["title"] == "June can't think right now" and card["body"].startswith("The model box hasn't answered since ")
    assert chat(june)[-1]["model"] == ""  # the server wrote it, no model
    assert chat(june)[-1]["id"].startswith("msg_checkin_")  # what the app takes in when it refreshes the chat


def test_status_and_the_watch_tell_one_story_about_the_box(june, box, monkeypatch):
    """/status says what the box is (#173); the watch's looks feed it and its card gives status's fix."""
    monkeypatch.setattr(probe, "QUIET_BEFORE_ASLEEP", 0.0)  # asleep as soon as it goes quiet, not after 2 minutes
    asleep = lambda url, timeout=0: probe.Seen("down", quiet=True)  # noqa: E731 (nothing came back: an asleep box)
    assert look(june) is True  # the app hasn't asked for status yet: the watch's look is what status knows
    answered = june.client.app.state.probes._answered["gpu"]
    june.watch.look = asleep
    monkeypatch.setattr(probe, "look_at", asleep)
    look(june)
    look(june)  # told
    gpu = next(m for m in june.client.get("/v1/status").json()["machines"] if m["role"] == "gpu")
    assert gpu["online"] is False and gpu["asleep"] is True and gpu["since"] == answered.isoformat()
    card = next(c for c in june.client.get("/v1/today").json()["cards"] if c["id"] == CARD_ID)
    assert gpu["fix"] == probe.FIX["gpu"] and gpu["fix"] in card["body"]
    june.watch.look = brain_watch.look_at  # back, and awake (the real look, as brain_watch imported it)
    monkeypatch.setattr(probe, "look_at", brain_watch.look_at)
    assert look(june) is True
    until(lambda: not any(c["id"] == CARD_ID for c in june.client.get("/v1/today").json()["cards"]))
    gpu = next(m for m in june.client.get("/v1/status").json()["machines"] if m["role"] == "gpu")
    assert gpu["online"] is True and not gpu.get("asleep") and june.watch.fix is None


def test_a_message_while_it_is_gone_is_told_why_at_once_and_answered_late_when_it_is_back(june, box):
    gone_for_a_while(june, box)
    began = time.monotonic()
    events = send(june.client, text="is the printer on?")
    assert time.monotonic() - began < 10  # not the two minutes a request to a missing box waits
    assert events[-1][0] == "error" and events[-1][1]["code"] == "unavailable"
    assert events[-1][1]["message"].startswith("The model box hasn't answered since ")
    assert events[-1][1]["message"].endswith("June will answer this when it's back.")

    box.down = False
    assert look(june) is True
    late = until(lambda: lines(june, "late reply to your "))
    assert all(m["id"].startswith("msg_checkin_") for m in chat(june) if m["role"] == "june")
    # The time in the header is the message's own. Wording "now" again here can land in the next minute (or the next day).
    asked = dt.datetime.fromisoformat(next(m["created_at"] for m in chat(june) if m["role"] == "you" and m["text"] == "is the printer on?"))
    header = f'late reply to your {said(asked, asked)} message: "is the printer on?"'
    assert late in ([f"{header}\n\nre: is the printer on?"], [f'{header.replace(" message:", " yesterday message:")}\n\nre: is the printer on?'])
    back = lines(june, "the model box is back. it was gone from ")
    assert len(back) == 1 and back[0].endswith("answering the 1 message i missed")
    assert CARD_ID not in [c["id"] for c in june.client.get("/v1/today").json()["cards"]]
    assert box.calls[0]["max_tokens"] == 1 and box.calls[0]["model"] == MAIN  # the chat model is warmed first

    look(june)
    time.sleep(0.3)
    assert len(lines(june, "late reply to your ")) == 1 and june.watch.missed == []  # answered once


def test_a_message_in_a_side_thread_while_it_is_gone_is_answered_late_in_that_thread(june, box):
    thread = side_thread(june, "the printer again")
    gone_for_a_while(june, box)
    events = send(june.client, text="is it on now?", thread=thread)
    assert events[-1][0] == "error" and events[-1][1]["message"].endswith("June will answer this when it's back.")

    box.down = False
    assert look(june) is True
    late = until(lambda: in_thread(june, thread, "late reply to your "))
    assert len(late) == 1 and "is it on now?" in late[0]
    assert lines(june, "late reply to your ") == []  # answered where it was asked, not in main
    assert june.watch.missed == []

    # Its reply is the late answer now, not the error it ended with; after a restart too.
    asked = next(m["id"] for m in june.client.get("/v1/chat/messages", params={"thread": thread}).json() if m["text"] == "is it on now?")
    assert [(name, data["text"]) for name, data in reply_to(june, asked)] == [("done", late[0])]
    june.client.portal.call(june.state.chat.replies.clear)
    june.client.portal.call(june.state.chat.answered.clear)
    assert [(name, data["text"]) for name, data in reply_to(june, asked)] == [("done", late[0])]


def test_a_late_answer_takes_its_turn_in_the_thread(june, box):
    gone_for_a_while(june, box)
    send(june.client, text="is the printer on?")
    box.down = False
    box.held = lambda said: said == "is the printer on?"  # the warm-up goes through; the late answer waits
    box.hold.clear()
    look(june)
    until(lambda: june.state.chat.lane("main").working)

    # While June answers it late, a message waits its turn and a note reaches her, as with any reply.
    noted = june.client.post("/v1/chat/steer", json={"text": "the one upstairs"})
    assert noted.status_code == 200, noted.text
    with june.client.stream("POST", "/v1/chat/messages", json={"text": "and the scanner?"}) as response:
        assert next(live(response, contract.CHAT_EVENTS))[0] == "queued"
    box.hold.set()
    until(lambda: lines(june, "re: and the scanner?"))
    texts = [m["text"] for m in chat(june)]
    late = next(i for i, text in enumerate(texts) if text.startswith("late reply to your "))
    assert texts.index("and the scanner?") > late and "the one upstairs" in texts


def test_a_late_answer_given_up_in_a_side_thread_says_so_there(june, box):
    thread = side_thread(june, "my notes")
    gone_for_a_while(june, box)
    send(june.client, text="tidy them", thread=thread)
    # Back, but the late answer asks for a tool and the box goes away again before the next step.
    box.down = False
    box.replies = [{"tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]}]
    box.drop_after = len(box.calls) + 2  # the warm-up, then the late answer's first step
    look(june)
    gave_up = until(lambda: in_thread(june, thread, "i couldn't finish answering your "))
    assert gave_up[0].endswith('message ("tidy them"). some of it may be done. ask again if you still need it')
    assert lines(june, "i couldn't finish answering your ") == [] and june.watch.missed == []


def test_a_long_outage_answers_only_the_last_few_oldest_first(june, box, monkeypatch):
    monkeypatch.setattr(brain_watch, "MOST_LATE", 3)
    gone_for_a_while(june, box)
    for n in range(1, 6):
        assert send(june.client, text=f"question {n}")[-1][0] == "error"
    box.down = False
    look(june)
    until(lambda: len(lines(june, "late reply to your ")) == 3)
    time.sleep(0.3)
    late = lines(june, "late reply to your ")
    assert [text.rsplit("re: ", 1)[1] for text in late] == ["question 3", "question 4", "question 5"]
    assert lines(june, "the model box is back")[0].endswith("i missed 5 messages: answering the last 3, ask again for the rest")
    kept = (june.data / "brain.json").read_text()
    assert "question" not in kept and json.loads(kept)["missed"] == []  # ids only, never what you wrote


def test_a_short_blip_tells_nobody(june, box):
    june.watch.tell_after = dt.timedelta(minutes=3)
    box.down = True
    assert look(june) is False
    box.down = False
    assert look(june) is True
    time.sleep(0.3)
    assert lines(june, "i can't think") == [] and lines(june, "the model box is back") == []
    assert CARD_ID not in [c["id"] for c in june.client.get("/v1/today").json()["cards"]]


def test_a_restart_in_an_outage_brings_the_card_back_and_says_nothing_twice(real_settings, box):  # noqa: F811
    data = real_settings.server.data_dir
    data.mkdir(parents=True, exist_ok=True)
    gone = (dt.datetime.now().astimezone() - dt.timedelta(hours=2)).replace(microsecond=0)
    (data / "brain.json").write_text(json.dumps({"url": box.url + "/", "down_since": gone.isoformat(), "told": True, "missed": []}))
    box.down = True  # the same box, written with a slash at the end
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=box.url, main_model=MAIN, fast_model=FAST), checkins=CheckinSettings(enabled=False), worker=WorkerSettings(enabled=False))
    client = start(settings)
    try:
        assert CARD_ID in [c["id"] for c in client.get("/v1/today").json()["cards"]]
        assert not [m for m in client.get("/v1/chat/messages").json() if m["text"].startswith("i can't think")]
        assert client.app.state.june.brain_watch.told
    finally:
        client.__exit__(None, None, None)


@pytest.mark.parametrize("now_on", ["claude", "another box"])
def test_an_outage_of_a_box_june_no_longer_uses_is_forgotten(real_settings, box, now_on):  # noqa: F811
    data = real_settings.server.data_dir
    data.mkdir(parents=True, exist_ok=True)
    gone = (dt.datetime.now().astimezone() - dt.timedelta(hours=2)).replace(microsecond=0)
    (data / "brain.json").write_text(json.dumps({"url": box.url, "down_since": gone.isoformat(), "told": True, "missed": ["msg_x"]}))
    changed = (
        dict(brain=BrainSettings(provider="claude"))
        if now_on == "claude"
        else dict(gpu=GpuSettings(base_url="http://127.0.0.1:9/v1", main_model=MAIN))
    )
    client = start(dataclasses.replace(real_settings, checkins=CheckinSettings(enabled=False), worker=WorkerSettings(enabled=False), **changed))
    try:
        watch = client.app.state.june.brain_watch
        assert CARD_ID not in [c["id"] for c in client.get("/v1/today").json()["cards"]]
        assert (watch.told, watch.down_since, watch.missed) == (False, None, [])
    finally:
        client.__exit__(None, None, None)
    assert json.loads((data / "brain.json").read_text())["told"] is False  # and the file says so


def test_a_box_that_goes_away_while_you_wait_ends_the_turn_with_a_reason(june, box):
    june.watch.first_word_wait, june.watch.look_again_after = 0.2, 0.6
    box.hold.clear()  # the request is taken, and no answer starts
    # The box goes away once it has the request, so the turn waits on a box that isn't there any more.
    threading.Thread(target=lambda: until(lambda: box.calls) and setattr(box, "down", True), daemon=True).start()
    began = time.monotonic()
    events = send(june.client, text="hello?")
    assert time.monotonic() - began < 10
    assert ("tool", {"summary": "waiting for the model box"}) in events
    assert events[-1][0] == "error" and events[-1][1]["message"].endswith("June will answer this when it's back.")
    assert len(june.watch.missed) == 1
    box.hold.set()  # let the request that was cut off end while the server still runs
    time.sleep(0.5)


def test_a_reply_in_another_thread_never_hides_a_box_that_went_away(june, box):
    thread = side_thread(june, "the printer again")
    june.watch.first_word_wait, june.watch.look_again_after = 0.2, 3.0
    box.held = lambda said: said == "hello?"
    box.hold.clear()  # main's request is taken, and no answer starts
    asked = len(box.calls)
    ended: dict = {}

    def in_main() -> None:
        began = time.monotonic()
        ended["events"] = send(june.client, text="hello?")
        ended["took"] = time.monotonic() - began

    waiting = threading.Thread(target=in_main, daemon=True)
    waiting.start()
    until(lambda: len(box.calls) > asked)
    # The side thread answers meanwhile. Its first word says nothing about main's request.
    assert send(june.client, text="a quick one", thread=thread)[-1][0] == "done"
    box.down = True
    waiting.join(15)
    assert not waiting.is_alive() and ended["took"] < 10
    assert ended["events"][-1][0] == "error" and ended["events"][-1][1]["message"].endswith("June will answer this when it's back.")
    box.hold.set()  # let the request that was cut off end while the server still runs
    time.sleep(0.5)


def test_a_turn_that_used_a_tool_before_the_box_went_away_is_not_answered_again(june, box):
    # The first request asks for a tool; the box is gone before the second.
    box.replies = [{"tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]}]
    box.drop_after = 1
    events = send(june.client, text="tidy my notes")
    assert [name for name, _ in events][:1] == ["tool"]
    assert events[-1][0] == "error" and events[-1][1]["message"].startswith("The model box stopped answering in the middle of this, at ")
    assert events[-1][1]["message"].endswith("Some of it may be done: ask again when it's back.")
    assert june.watch.missed == []  # answering it again could do it twice


def test_a_late_answer_cut_off_after_a_tool_says_so_and_is_not_tried_again(june, box):
    gone_for_a_while(june, box)
    send(june.client, text="tidy my notes")
    assert len(june.watch.missed) == 1
    # Back, but the late answer asks for a tool and the box goes away again before the next step.
    box.down = False
    box.replies = [{"tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]}]
    box.drop_after = 2  # the warm-up, then the late answer's first step
    look(june)
    gave_up = until(lambda: lines(june, "i couldn't finish answering your "))
    assert gave_up[0].endswith('message ("tidy my notes"). some of it may be done. ask again if you still need it')
    assert june.watch.missed == [] and lines(june, "late reply to your ") == []


def test_every_client_for_the_box_is_timed(june, box):
    assert june.state.local_brain.watch is june.watch and june.state.fast_brain.watch is june.watch
    assert LocalModel(box.url, FAST).watch is june.watch  # a Desk agent's, made later
    assert LocalModel("http://127.0.0.1:9/v1", FAST).watch is None


# --- a policy file that stops June ------------------------------------------------------------------------------------


def test_a_policy_file_that_stops_june_is_told_apart_from_the_model_box(june, box):
    (june.data / "sentinel.json").write_text(json.dumps({"verdicts": {"mail.sendd": "allow"}}))
    june.client.portal.call(june.watch.look_at_policy)
    june.client.portal.call(june.watch.look_at_policy)
    told = lines(june, "i can talk, but i can't do anything right now, not even read: my policy file isn't valid (")
    assert len(told) == 1 and "'mail.sendd' is not a kind of action June knows" in told[0]
    cards = [c["id"] for c in june.client.get("/v1/today").json()["cards"]]
    assert brain_watch.POLICY_CARD in cards and CARD_ID not in cards  # the model is fine
    assert lines(june, "i can't think") == []
    assert json.loads((june.data / "brain.json").read_text())["policy_problem"].startswith("verdicts: ")

    (june.data / "sentinel.json").write_text(json.dumps({"verdicts": {"mail.send": "ask"}}))
    june.client.portal.call(june.watch.look_at_policy)
    assert lines(june, "my policy file reads again") == ["my policy file reads again, so i can do things again"]
    assert brain_watch.POLICY_CARD not in [c["id"] for c in june.client.get("/v1/today").json()["cards"]]


# --- June stops herself, and the owner is told why (#467) --------------------------------------------------------------


class ScriptedBrain:
    """A model that must not be asked: a task June stopped herself never gets to its first round."""

    where, model = "local", "test-model"

    def __init__(self, act: bool = True) -> None:
        self.calls, self.act = 0, act

    async def call(self, messages, tools=None, choice=None):
        self.calls += 1
        if not self.act:
            return {"content": "all done"}
        return {"content": "", "tool_calls": [tool_call("write_file", path="plan.md", content="step one")]}


def desk_task(june, act: bool = True) -> tuple[FakeRun, ScriptedBrain]:
    run, brain = FakeRun(), ScriptedBrain(act)
    june.client.portal.call(june.state._work_on, run, brain, "Plan", "write a plan")
    return run, brain


def card_ids(june) -> list[str]:
    return [c["id"] for c in june.client.get("/v1/today").json()["cards"]]


def test_a_task_stopped_by_a_policy_file_she_cannot_read_says_so_and_the_card_comes_at_once(june, box):
    (june.data / "sentinel.json").write_text(json.dumps({"verdicts": {"mail.send": "Allow"}}))  # "Allow" is not a verdict
    run, brain = desk_task(june)
    assert brain.calls == 0 and not (june.state.commands.workspace / "plan.md").exists()
    assert ("step", {"summary": "June's policy file can't be read"}) in run.events
    assert run.events[-2][1]["text"] == "June's policy file can't be read, so this stopped"  # not "June is paused"
    assert run.events[-1] == ("status", {"status": "failed"})
    assert brain_watch.POLICY_CARD in card_ids(june)  # now, not at the next look a minute away
    assert len(lines(june, "i can talk, but i can't do anything right now")) == 1
    desk_task(june)  # a second task stops the same way, and Today and the chat are not told again
    assert len(lines(june, "i can talk, but i can't do anything right now")) == 1
    assert card_ids(june).count(brain_watch.POLICY_CARD) == 1


def test_a_task_stopped_by_a_pause_the_owner_asked_for_still_says_paused(june, box):
    june.state.gate.sentinel.pause("away for the weekend", by="terminal")
    run, brain = desk_task(june)
    assert brain.calls == 0 and run.events[-2][1]["text"] == "June is paused, so this stopped"
    assert not [event for event in run.events if event[0] == "step"]  # nothing of hers is wrong: no reason to give
    assert brain_watch.POLICY_CARD not in card_ids(june) and brain_watch.LOG_CARD not in card_ids(june)


def test_a_task_stopped_by_a_log_she_cannot_write_says_so_and_the_card_stays_until_it_is_fixed(june, box):
    audit = june.data / "audit.jsonl"
    june.state.gate.sentinel.check_now("file.write", "a.txt")  # the log has a line
    audit.chmod(0o400)
    try:
        run, brain = desk_task(june)
        assert brain.calls == 0 and not (june.state.commands.workspace / "plan.md").exists()
        assert ("step", {"summary": "June can't write her log (Permission denied)"}) in run.events
        assert run.events[-2][1]["text"] == "June can't write her log (Permission denied), so this stopped"
        assert run.events[-1] == ("status", {"status": "failed"})
        assert brain_watch.LOG_CARD in card_ids(june) and brain_watch.POLICY_CARD not in card_ids(june)
        told = lines(june, "I can talk, but I can't act right now because I can't write my log")
        assert len(told) == 1 and told[0].endswith("(Permission denied). I'll pick it up as soon as it's fixed.")
        assert str(june.data) not in told[0]
        desk_task(june)  # again, and at the next look too: Today and the chat are not told again
        june.client.portal.call(june.watch.look_at_gate)
        assert len(lines(june, "I can talk, but I can't act right now")) == 1 and card_ids(june).count(brain_watch.LOG_CARD) == 1
        assert json.loads((june.data / "brain.json").read_text())["log_problem"] == "Permission denied"
    finally:
        audit.chmod(0o600)
    june.client.portal.call(june.watch.look_at_gate)
    assert lines(june, "I can write my log again") == ["I can write my log again, so I can act again."]
    assert brain_watch.LOG_CARD not in card_ids(june)
    assert json.loads((june.data / "brain.json").read_text())["log_problem"] is None
    run, brain = desk_task(june, act=False)  # and a task goes on to its first round again
    assert brain.calls == 1 and run.events[-1] == ("status", {"status": "done"})


def test_a_log_file_that_is_gone_stops_a_task_says_so_and_is_not_made_again_empty(june, box):
    audit = june.data / "audit.jsonl"
    june.state.gate.sentinel.check_now("file.write", "a.txt")  # the log has a line
    kept = audit.read_bytes()
    audit.unlink()  # deleted while June runs
    run, brain = desk_task(june)
    assert brain.calls == 0 and not audit.exists()  # nothing was done, and the file did not come back empty
    assert ("step", {"summary": f"June can't write her log ({LOG_GONE})"}) in run.events
    assert brain_watch.LOG_CARD in card_ids(june)
    told = lines(june, "I can talk, but I can't act right now because I can't write my log")
    assert len(told) == 1 and "the log file is gone" in told[0] and str(june.data) not in told[0]
    audit.write_bytes(kept)  # put back
    june.client.portal.call(june.watch.look_at_gate)
    assert lines(june, "I can write my log again") == ["I can write my log again, so I can act again."]
    assert brain_watch.LOG_CARD not in card_ids(june)


# --- slow after a switch of models ---------------------------------------------------------------------------------


def test_a_slow_first_word_after_a_switch_says_why_and_is_remembered(june, box):
    june.watch.first_word_wait, june.watch.slow_switch = 0.2, 0.5
    box.swap = 1.0
    # A call used the fast model: the box has it loaded now.
    june.client.portal.call(functools.partial(june.state.fast_brain.call, [{"role": "user", "content": "hi"}], max_tokens=1))
    assert june.watch.loaded == FAST

    events = send(june.client, text="hey")
    names = [name for name, _ in events]
    assert events[names.index("tool")] == ("tool", {"summary": "loading the model, this can take a minute"})
    assert names.index("tool") < names.index("delta")
    assert events[-1][0] == "done" and events[-1][1]["tools"] == []  # the line was only while you waited
    switch = june.watch.switches[-1]
    assert (switch["from"], switch["to"]) == (FAST, MAIN) and switch["seconds"] >= 0.5

    # The next time, the line says how long it took.
    june.client.portal.call(functools.partial(june.state.fast_brain.call, [{"role": "user", "content": "hi"}], max_tokens=1))
    events = send(june.client, text="hey again")
    assert ("tool", {"summary": "loading the model, about 5 s"}) in events


def test_a_warm_model_never_says_it_is_loading(june, box):
    june.watch.first_word_wait = 1.0
    events = send(june.client, text="hey")
    assert events[-1][0] == "done"
    assert not [data for name, data in events if name == "tool" and data["summary"].startswith("loading")]


def test_doctor_and_selftest_name_the_fix_for_slow_switches(june, box, tmp_path):
    june.watch.slow_switch = 0.0
    june.client.portal.call(functools.partial(june.state.fast_brain.call, [{"role": "user", "content": "hi"}], max_tokens=1))
    send(june.client, text="hey")
    june.watch._save()

    config = tmp_path / "doctor.toml"
    config.write_text(f'[server]\ndata_dir = "{june.data}"\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{box.url}"\nmain_model = "{MAIN}"\nfast_model = "{FAST}"\n')
    view = home.load_view(config)
    line = Doctor(view, None, june.settings).model_speed()[0]
    assert line.state == "warn" and "the model server is unloading one model to load the other" in line.text
    assert line.fix == "keep both models loaded on the model server, or set fast_model to the same model as main_model in [machines.gpu]"
    note = selftest.model_switch(view, june.settings)
    assert note.state == "warn" and note.text.endswith(f"Fix: {brain_watch.SWITCH_FIX}")


def test_doctor_shows_the_first_word_times_when_nothing_is_slow(june, box, tmp_path):
    send(june.client, text="hey")
    june.watch._save()
    config = tmp_path / "doctor.toml"
    config.write_text(f'[server]\ndata_dir = "{june.data}"\n[brain]\nprovider = "local"\n[machines.gpu]\nbase_url = "{box.url}"\nmain_model = "{MAIN}"\n')
    line = Doctor(home.load_view(config), None, june.settings).model_speed()[0]
    assert line.state == "ok" and line.text.startswith("first word in ") and f"({MAIN})" in line.text


# --- warming the chat model ------------------------------------------------------------------------------------------


def test_opening_the_chat_loads_the_chat_model_when_the_other_one_was_loaded(june, box):
    june.watch.loaded = FAST
    june.watch._used[FAST] = dt.datetime.now().astimezone() - dt.timedelta(minutes=10)
    june.client.get("/v1/chat/messages")
    until(lambda: any(c["model"] == MAIN and c["max_tokens"] == 1 for c in box.calls))
    calls = len(box.calls)
    june.client.get("/v1/chat/messages")  # loaded now: nothing more
    time.sleep(0.3)
    assert len(box.calls) == calls


def test_opening_the_chat_leaves_a_model_in_use_alone(june, box):
    june.watch.loaded = FAST
    june.watch._used[FAST] = dt.datetime.now().astimezone()  # a call, a moment ago
    june.client.get("/v1/chat/messages")
    time.sleep(0.3)
    assert box.calls == []


# --- the small parts ----------------------------------------------------------------------------------------------


def test_times_are_written_the_way_you_text_them():
    now = dt.datetime(2026, 12, 2, 18, 30).astimezone()
    assert said(now.replace(hour=4, minute=2), now) == "4:02 am"
    assert said(now.replace(hour=12, minute=5), now) == "12:05 pm"
    assert said(now.replace(hour=0, minute=15), now) == "12:15 am"
    assert said(now - dt.timedelta(days=1), now) == "6:30 pm yesterday"
    assert said(now - dt.timedelta(days=3), now) == "6:30 pm Sun"


def test_a_sample_server_has_no_watch(settings, box):
    from june_server.app import create_app

    app = create_app(dataclasses.replace(settings, gpu=GpuSettings(base_url=box.url, main_model=MAIN)))
    assert app.state.june.brain_watch.active is False
    assert app.state.june.local_brain.watch is None


def test_a_kept_file_that_does_not_read_is_no_file(tmp_path):
    (tmp_path / "brain.json").write_text("{not json")
    assert brain_watch.read_file(tmp_path) == {} and brain_watch.switch_note(tmp_path) is None

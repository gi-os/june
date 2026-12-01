"""Calls (contract 0.4): text over a WebSocket, speech on the phone."""

import dataclasses

import pytest

import contract

from june_server.config import GpuSettings
from june_server.routes.call import SAMPLE_ANSWER
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real, real_settings, start  # noqa: F401 (fixtures)


def until_said(socket):
    """Messages until June's answer is said and the call is listening again, each checked against the contract."""
    got = []
    while True:
        message = socket.receive_json()
        contract.check(message, contract.CALL_DOWN[message["type"]])
        got.append(message)
        if message["type"] == "state" and message["state"] == "listening" and any(m["type"] in ("said", "error") for m in got):
            return got


def test_a_call_needs_a_token(anon):
    with pytest.raises(Exception):
        with anon.websocket_connect("/v1/call"):
            pass


def test_with_sample_data_june_answers_in_words(client):
    with client.websocket_connect("/v1/call") as socket:
        assert socket.receive_json() == {"type": "state", "state": "listening"}
        socket.send_json({"type": "say", "id": "t1", "text": "what's up with the mac mini"})
        got = until_said(socket)
    kinds = [m["type"] for m in got]
    assert kinds[:2] == ["state", "state"] and [m["state"] for m in got[:2]] == ["thinking", "speaking"]
    words = "".join(m["text"] for m in got if m["type"] == "words")
    said = next(m for m in got if m["type"] == "said")
    assert words == SAMPLE_ANSWER and said == {"type": "said", "turn": "t1", "text": SAMPLE_ANSWER, "interrupted": False}


@pytest.fixture
def real_call(real_settings, fake_model, frozen):
    settings = dataclasses.replace(
        real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="big-model", fast_model="fast-model")
    )
    client = start(settings)
    yield client
    client.__exit__(None, None, None)


def test_a_real_call_uses_the_fast_model_and_streams(real_call, fake_model):
    fake_model.replies.append("it's at 71 percent, done around two.")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "is training done"})
        got = until_said(socket)
    assert "".join(m["text"] for m in got if m["type"] == "words") == "it's at 71 percent, done around two."
    assert next(m for m in got if m["type"] == "said")["text"] == "it's at 71 percent, done around two"  # tidied
    request = fake_model.calls[-1]
    assert (request["model"], request["stream"], request["reasoning_effort"]) == ("fast-model", True, "none")
    assert "tools" not in request  # no tool rounds on a call: the first word matters
    assert "## This is a voice call" in request["messages"][0]["content"]
    assert request["messages"][-1] == {"role": "user", "content": "is training done"}
    history = [(m["role"], m["text"]) for m in real_call.get("/v1/chat/messages").json()]
    assert history[-2:] == [("you", "is training done"), ("june", "it's at 71 percent, done around two")]


def test_interrupting_stops_june(real_call, fake_model):
    fake_model.replies.append({"content": "well, there are a lot of things to say about that one", "slow": 0.15})
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "tell me everything"})
        while socket.receive_json()["type"] != "words":
            pass
        socket.send_json({"type": "interrupt"})
        got = until_said(socket)
    said = next(m for m in got if m["type"] == "said")
    assert said["interrupted"] is True and said["turn"] == "t1"
    assert said["text"] and "about that one" not in said["text"]
    assert real_call.get("/v1/chat/messages").json()[-1]["text"].endswith("…")  # kept as cut off


def test_a_new_say_stops_the_answer_in_flight(real_call, fake_model):
    fake_model.replies += [{"content": "this is a long and slow answer that goes on", "slow": 0.15}, "sure"]
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "first"})
        while socket.receive_json()["type"] != "words":
            pass
        socket.send_json({"type": "say", "id": "t2", "text": "never mind"})
        first = until_said(socket)
        second = until_said(socket)
    assert next(m for m in first if m["type"] == "said") ["interrupted"] is True
    assert next(m for m in second if m["type"] == "said") == {"type": "said", "turn": "t2", "text": "sure", "interrupted": False}


def test_a_real_call_without_a_model_says_so(real):
    with real.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "hello"})
        got = until_said(socket)
    assert {"type": "error", "code": "unavailable", "message": "June has no model set up yet."} in got



def test_a_call_keeps_the_instructions_the_same_each_turn(real_call, fake_model):
    fake_model.replies += ["one", "two"]
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "first thing"})
        until_said(socket)
        socket.send_json({"type": "say", "id": "t2", "text": "second thing"})
        until_said(socket)
    first, second = fake_model.calls[-2]["messages"], fake_model.calls[-1]["messages"]
    assert first[0] == second[0]  # same instructions: the model server can reuse them
    assert "Never make up numbers" in first[0]["content"]



def test_your_turn_is_kept_even_without_a_model(real):
    with real.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "hello?"})
        until_said(socket)
    assert [m["text"] for m in real.get("/v1/chat/messages").json()] == ["hello?"]


def test_a_quick_second_say_keeps_both_turns(real_call, fake_model):
    fake_model.replies += [{"content": "slow first answer here", "slow": 0.2}, "ok"]
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "first"})
        socket.send_json({"type": "say", "id": "t2", "text": "second"})
        until_said(socket)
        until_said(socket)
    yours = [m["text"] for m in real_call.get("/v1/chat/messages").json() if m["role"] == "you"]
    assert yours == ["first", "second"]


def test_an_older_app_sending_audio_is_told_to_update(real_call):
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_bytes(bytes(3200))
        socket.send_bytes(bytes(3200))
        assert socket.receive_json() == {"type": "error", "code": "invalid_request", "message": "Update June to talk on calls."}


def test_a_model_failure_keeps_what_was_spoken(real_settings, frozen):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Cut(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"it is at seventy "}}]}\n\n')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Cut)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = start(dataclasses.replace(real_settings, gpu=GpuSettings(base_url=f"http://127.0.0.1:{server.server_port}/v1", main_model="m", fast_model="f")))
    try:
        with client.websocket_connect("/v1/call") as socket:
            socket.receive_json()
            socket.send_json({"type": "say", "id": "t1", "text": "how far along"})
            got = until_said(socket)
        assert {"type": "said", "turn": "t1", "text": "it is at seventy", "interrupted": True} in got
        assert client.get("/v1/chat/messages").json()[-1]["text"] == "it is at seventy…"
    finally:
        client.__exit__(None, None, None)
        server.shutdown()

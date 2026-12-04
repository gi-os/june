"""Chat when the model refuses, or fails on the way: what the app is told, and that one big message can't stop the next ones.

The stand-in answers the way ``llama-server`` does: HTTP 400 "the request exceeds the available context size" for a request
that is too big, and it can be told to fail in the other ways a model server fails.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from june_server.app import create_app
from june_server.brain import HISTORY_CHARS, MESSAGE_CHARS, LocalModel, ModelError, conversation
from june_server.config import GpuSettings
from june_server.models import Message

TOO_BIG = {
    "error": {
        "code": 400,
        "message": "the request exceeds the available context size, try increasing it",
        "type": "exceed_context_size_error",
    }
}


@contextmanager
def stand_in(*, refuse_over: int | None = None, mode: str = "answer", pause: float = 0.0):
    """A model server. It answers "ok", unless the request is bigger than ``refuse_over`` bytes (400, as llama-server
    does) or ``mode`` is another way to fail: ``500``, ``cut`` (a streamed answer that stops after a few words),
    ``torn`` (the stream breaks in the middle of a chunk), ``garbage`` (an answer that is not JSON) or ``silent``
    (it takes ``pause`` seconds to say anything)."""
    seen = SimpleNamespace(sizes=[], bodies=[], url="")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code: int, payload: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):  # noqa: N802
            self._send(404, b"{}")

        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            body = json.loads(raw)
            if body.get("max_tokens") == 1:  # a warm-up
                return self._send(200, json.dumps({"choices": [{"message": {"role": "assistant", "content": "ok"}}]}).encode())
            seen.sizes.append(len(raw))
            seen.bodies.append(body)
            if refuse_over is not None and len(raw) > refuse_over:
                return self._send(400, json.dumps(TOO_BIG).encode())
            if mode == "500":
                return self._send(500, b'{"error": {"code": 500, "message": "the model crashed"}}')
            if mode == "garbage":
                return self._send(200, b"<html>not what a model says</html>", "text/html")
            if mode == "silent":
                time.sleep(pause)
            if not body.get("stream"):
                message = {"role": "assistant", "content": "ok"}
                return self._send(200, json.dumps({"choices": [{"message": message}]}).encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            if mode == "torn":
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                piece = b'data: {"choices":[{"delta":{"content":"half a sen"}}]}\n\n'
                self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
                self.wfile.flush()
                self.close_connection = True
                return  # the connection ends here, without the chunk that closes a chunked answer
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"half a sen"}}]}\n\n')
            if mode == "cut":
                return
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n')
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    seen.url = f"http://127.0.0.1:{server.server_port}/v1"
    try:
        yield seen
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def paired(settings, url: str):
    settings = dataclasses.replace(settings, gpu=GpuSettings(base_url=url, main_model="test-model"))
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        code = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
        client.headers["Authorization"] = f"Bearer {code.json()['token']}"
        yield client


def send(client, text: str) -> list[tuple[str, dict]]:
    response = client.post("/v1/chat/messages", json={"text": text, "agent": "local"})
    assert response.status_code == 200, response.text
    return contract.parse_events(response.text)


def last(events: list[tuple[str, dict]]) -> tuple[str, dict]:
    return events[-1]


def message(role: str, text: str, number: int = 0) -> Message:
    return Message(id=f"msg_{number:04d}", role=role, text=text, created_at="2026-12-01T10:00:00Z", memory=[], tools=[], skills=[], model="")


# --- the words ---------------------------------------------------------------------------


def test_a_refusal_for_size_says_the_message_was_too_long(settings):
    with stand_in(refuse_over=0) as box, paired(settings, box.url) as client:
        name, data = last(send(client, "hello"))
    assert name == "error" and data["code"] == "unavailable"
    assert data["message"] == "The model said the message was too long."


def test_a_model_server_error_says_it_had_an_error(settings):
    with stand_in(mode="500") as box, paired(settings, box.url) as client:
        name, data = last(send(client, "hello"))
    assert (name, data["message"]) == ("error", "The model server had an error.")


def test_an_answer_that_is_not_an_answer_says_the_server_had_an_error(settings):
    with stand_in(mode="garbage") as box, paired(settings, box.url) as client:
        name, data = last(send(client, "hello"))
    assert (name, data["message"]) == ("error", "The model server had an error.")


@pytest.mark.parametrize("mode", ["cut", "torn"])
def test_an_answer_that_stops_in_the_middle_says_so(settings, mode):
    with stand_in(mode=mode) as box, paired(settings, box.url) as client:
        events = send(client, "hello")
        kept = [m["text"] for m in client.get("/v1/chat/messages").json()]
    assert [name for name, _ in events] == ["delta", "error"]
    assert last(events)[1]["message"] == "The model stopped in the middle of its answer. Try again."
    assert "half a sen" not in kept


def test_a_server_that_is_not_there_is_still_could_not_reach_it(settings):
    with paired(settings, "http://127.0.0.1:9/v1") as client:  # nothing listens on port 9
        name, data = last(send(client, "hello"))
    assert (name, data["message"]) == ("error", "Could not reach the model on the GPU box.")


def test_a_server_that_takes_too_long_is_still_could_not_reach_it():
    with stand_in(mode="silent", pause=1.0) as box:
        model = LocalModel(box.url, "test-model", timeout=0.2)
        with pytest.raises(ModelError) as problem:
            asyncio.run(model.call([{"role": "user", "content": "hello"}]))
    assert problem.value.why == "unreachable"


# What each failure is called inside, for the places that tell the owner (chat, a call, carrying on after a card).
@pytest.mark.parametrize(
    ("refuse_over", "mode", "asked", "streamed"),
    [
        (0, "answer", "too_long", "too_long"),
        (None, "500", "server", "server"),
        (None, "garbage", "server", "server"),  # it said nothing a model says: not an answer cut in the middle
        (None, "cut", None, "cut"),
    ],
)
def test_the_error_knows_what_went_wrong(refuse_over, mode, asked, streamed):
    async def stream(model: LocalModel) -> list[str]:
        return [piece async for piece in model.stream([{"role": "user", "content": "hello"}])]

    with stand_in(refuse_over=refuse_over, mode=mode) as box:
        model = LocalModel(box.url, "test-model", timeout=5)
        if asked is not None:
            with pytest.raises(ModelError) as problem:
                asyncio.run(model.call([{"role": "user", "content": "hello"}]))
            assert problem.value.why == asked
        with pytest.raises(ModelError) as problem:
            asyncio.run(stream(model))
    assert problem.value.why == streamed


# --- the size ------------------------------------------------------------------------------


def test_one_big_paste_does_not_stop_the_next_twenty_messages(settings):
    """The QA run: a model that refuses requests over 100 KB; one 150 KB paste; then twenty more messages."""
    with stand_in(refuse_over=100_000) as box, paired(settings, box.url) as client:
        assert last(send(client, "hello"))[0] == "done"
        assert last(send(client, "Please summarise this: " + "word " * 30_000))[0] == "done"
        for number in range(1, 21):
            name, data = last(send(client, f"are you there? ({number})"))
            assert name == "done", (number, data)
    assert max(box.sizes) < 100_000


def test_a_paste_goes_to_the_model_cut_and_says_so(settings):
    paste = "start of the paste. " + "x" * 60_000 + " end of the paste."
    with stand_in() as box, paired(settings, box.url) as client:
        assert last(send(client, paste))[0] == "done"
        kept = [m["text"] for m in client.get("/v1/chat/messages").json() if m["role"] == "you"]
    asked = box.bodies[0]["messages"][-1]["content"]  # the first request of the turn: the message, before any tool round
    assert len(asked) <= MESSAGE_CHARS
    assert asked.startswith("start of the paste.") and asked.endswith("end of the paste.")
    assert "left out" in asked and "Say so in your answer." in asked  # the model is told, so it can tell them
    assert paste in kept  # what they sent stays whole in the chat


def test_an_earlier_cut_message_says_so_but_does_not_ask_for_it_again():
    history = [message("you", "start. " + "x" * 50_000 + " end.")]
    turns = conversation(history, "and then?")
    assert "characters left out" in turns[0]["content"] and "Say so" not in turns[0]["content"]
    assert turns[-1]["content"] == "and then?"


def test_a_message_that_fits_is_sent_as_it_is():
    text = "short " * 100
    turns = conversation([message("you", text), message("june", "ok", 1)], "and now")
    assert [turn["content"] for turn in turns] == [text, "ok", "and now"]


def test_a_long_message_keeps_its_start_and_its_end():
    text = "BEGIN " + "m" * 100_000 + " END"
    cut = conversation([], text)[-1]["content"]
    assert len(cut) <= MESSAGE_CHARS
    assert cut.startswith("BEGIN ") and cut.endswith(" END")
    head, note, tail = re.fullmatch(r"(.*?)\s*(\[\u2026 [\d,]+ characters left out.*?\])\s*(.*)", cut, re.S).groups()
    left_out = int(re.search(r"([\d,]+) characters", note).group(1).replace(",", ""))
    assert len(head) + len(tail) + left_out == pytest.approx(len(text), abs=4)  # the blanks around the note


def test_the_oldest_messages_go_first_when_the_history_is_too_big():
    each = MESSAGE_CHARS - 1_000
    history = [message("you" if number % 2 == 0 else "june", f"{number:02d} " + "y" * each, number) for number in range(20)]
    turns = conversation(history, "newest")
    sent = [turn["content"][:2] for turn in turns[:-1]]
    assert turns[-1]["content"] == "newest"
    assert sent == [f"{number:02d}" for number in range(20 - len(sent), 20)]  # the newest ones, in order
    assert 0 < len(sent) < 20
    assert sum(len(turn["content"]) for turn in turns[:-1]) <= HISTORY_CHARS


def test_a_big_message_in_the_history_does_not_push_out_the_small_ones_after_it():
    history = [message("you", "first"), message("june", "second", 1), message("you", "z" * 500_000, 2), message("june", "after", 3)]
    turns = conversation(history, "now")
    assert [turn["content"] for turn in turns[:2]] == ["first", "second"]
    assert turns[-2]["content"] == "after" and turns[-1]["content"] == "now"
    assert len(turns[2]["content"]) <= MESSAGE_CHARS


def test_a_call_keeps_all_of_its_history_but_still_cuts_each_message():
    history = [message("you" if number % 2 == 0 else "june", f"{number:02d} " + "y" * 5_000, number) for number in range(60)]
    turns = conversation(history, "now", limit=None)
    assert len(turns) == 61  # the same start every turn, so the model server keeps what it already read

"""A small stand-in for the Anthropic API, for tests: it answers POST /v1/messages with server-sent events.

The SDK is pointed at it with ``ANTHROPIC_BASE_URL``. Each request is recorded, and each is answered with
the next reply in ``replies``. A reply is a string (the text), or a dict:

    {"text": "…", "thinking": "…", "tools": [{"id": "toolu_1", "name": "search_memory", "input": {...}}],
     "stop": "max_tokens", "status": 401}

``status`` answers with that error instead of a stream. ``raw_input`` streams that exact text as a tool's
JSON input (to test input that doesn't parse). ``cut`` ends the stream right after a tool's input, with no
stop events (a connection that dropped).
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

KEY = "test-key-not-a-real-one-0000"  # what the tests use as the API key


def _events(reply) -> list[tuple[str, dict]]:
    reply = {"text": reply} if isinstance(reply, str) else reply
    tools = reply.get("tools", [])
    stop = reply.get("stop") or ("tool_use" if tools else "end_turn")
    out = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_test",
                    "type": "message",
                    "role": "assistant",
                    "model": reply.get("model", "claude-test"),
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                },
            },
        )
    ]
    index = 0

    def start(block):
        out.append(("content_block_start", {"type": "content_block_start", "index": index, "content_block": block}))

    def delta(change):
        out.append(("content_block_delta", {"type": "content_block_delta", "index": index, "delta": change}))

    def stop_block():
        nonlocal index
        out.append(("content_block_stop", {"type": "content_block_stop", "index": index}))
        index += 1

    if reply.get("thinking"):
        start({"type": "thinking", "thinking": "", "signature": ""})
        delta({"type": "thinking_delta", "thinking": reply["thinking"]})
        delta({"type": "signature_delta", "signature": "sig_test_123"})
        stop_block()
    if reply.get("text"):
        start({"type": "text", "text": ""})
        words = reply["text"].split(" ")
        for number, word in enumerate(words):
            delta({"type": "text_delta", "text": word + (" " if number < len(words) - 1 else "")})
        stop_block()
    for tool in tools:
        start({"type": "tool_use", "id": tool["id"], "name": tool["name"], "input": {}})
        raw = reply.get("raw_input", json.dumps(tool["input"]))
        half = len(raw) // 2
        delta({"type": "input_json_delta", "partial_json": raw[:half]})
        delta({"type": "input_json_delta", "partial_json": raw[half:]})
        if reply.get("cut"):
            return out
        stop_block()
    out.append(("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 15}}))
    out.append(("message_stop", {"type": "message_stop"}))
    return out


@pytest.fixture
def fake_claude(monkeypatch):
    """The Anthropic API as a local server. ``.calls`` holds each request (``.body``, ``.headers``, ``.path``)."""
    calls: list[SimpleNamespace] = []
    replies: list = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 (the name http.server wants)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(SimpleNamespace(path=self.path, headers={k.lower(): v for k, v in self.headers.items()}, body=body))
            reply = replies.pop(0) if replies else "ok"
            if isinstance(reply, dict) and reply.get("status"):
                payload = json.dumps({"type": "error", "error": {"type": "api_error", "message": "something went wrong"}}).encode()
                self.send_response(reply["status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for name, data in _events(reply):
                self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    yield SimpleNamespace(url=url, calls=calls, replies=replies, key=KEY)
    server.shutdown()


def tool_call(name: str, call_id: str = "toolu_1", **input_) -> dict:
    """A reply that asks for a tool."""
    return {"thinking": "they want that looked up.", "text": "one sec.", "tools": [{"id": call_id, "name": name, "input": input_}]}

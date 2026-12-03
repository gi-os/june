"""Chat with the local model (phase 1), against a fake OpenAI-compatible server."""

import dataclasses
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import PAIR_CODE
from june_server.app import create_app
from june_server.brain import AGENT_TOOL_NAMES, APP_TOOL_NAMES, BROWSER_TOOL_NAMES, recall
from june_server.config import GpuSettings, YouSettings
from test_chat import send


@pytest.fixture
def fake_model():
    """An LM Studio stand-in: answers each chat request with the next reply.

    A reply is text, or a dict like ``{"tool_calls": [...]}`` for a turn that asks
    for tools. Streamed requests get server-sent events after some reasoning; the
    others get one JSON message, the way LM Studio answers them.
    """
    calls: list[dict] = []
    replies: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 (the name http.server wants)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            reply = replies.pop(0) if replies and body.get("max_tokens") != 1 else "ok"  # a call's warm-up takes none
            if not body.get("stream"):
                message = {"role": "assistant", "content": reply} if isinstance(reply, str) else {"role": "assistant", "content": "", **reply}
                payload = json.dumps({"choices": [{"message": message}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            text = reply if isinstance(reply, str) else reply.get("content", "")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [{"reasoning_content": "they want a status. keep it short."}]
            chunks += [{"content": piece} for piece in re.findall(r"\S+\s*", text)]
            # Tool calls stream the way LM Studio sends them: the name, then the arguments in pieces.
            for index, call in enumerate([] if isinstance(reply, str) else reply.get("tool_calls", [])):
                arguments = call["function"]["arguments"]
                half = len(arguments) // 2
                chunks.append({"tool_calls": [{"index": index, "id": call["id"], "type": "function", "function": {"name": call["function"]["name"], "arguments": ""}}]})
                chunks.append({"tool_calls": [{"index": index, "function": {"arguments": arguments[:half]}}]})
                chunks.append({"tool_calls": [{"index": index, "function": {"arguments": arguments[half:]}}]})
            slow = 0 if isinstance(reply, str) else reply.get("slow", 0)  # seconds between pieces
            for delta in chunks:
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
                if slow:
                    self.wfile.flush()
                    time.sleep(slow)
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/v1", calls=calls, replies=replies)
    server.shutdown()


def _paired(settings, base_url: str):
    settings = dataclasses.replace(settings, gpu=GpuSettings(base_url=base_url, main_model="test-model"))
    client = TestClient(create_app(settings), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    return client


@pytest.fixture
def model_chat(settings, fake_model):
    client = _paired(settings, fake_model.url)
    yield client
    client.__exit__(None, None, None)


LOOKED_UP = {"tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "search_memory", "arguments": '{"query": "training"}'}}]}


def test_the_reply_comes_from_the_model(model_chat, fake_model):
    # It looks first: an answer with nothing looked up is asked for again (see test_hustle.py).
    fake_model.replies += [LOOKED_UP, "still at 71%, should finish around two"]
    events = send(model_chat, text="is training done", agent="local")
    names = [name for name, _ in events]
    assert names[-1] == "done"
    done = events[-1][1]
    assert done["text"] == "still at 71%, should finish around two"
    assert (done["model"], done["where"], done["role"]) == ("test-model", "local", "june")
    # Streamed in pieces, with the model's reasoning left out.
    assert "".join(data["text"] for name, data in events if name == "delta") == done["text"]
    # Kept in the history, after your message.
    history = model_chat.get("/v1/chat/messages").json()
    assert [m["text"] for m in history[-2:]] == ["is training done", done["text"]]


def test_the_prompt_is_soul_today_and_the_conversation(model_chat, fake_model):
    send(model_chat, text="what's for dinner", agent="local")
    request = fake_model.calls[-1]
    assert request["model"] == "test-model" and request["stream"] is True  # streamed, as written
    assert {tool["function"]["name"] for tool in request["tools"]} == {"search_memory", "remember", "run_command", "read_file", "write_file", "list_files", "read_skill", "save_skill", "suggest_pinned", "what_i_can_do"} | BROWSER_TOOL_NAMES | AGENT_TOOL_NAMES | APP_TOOL_NAMES
    system, *turns = request["messages"]
    assert system["role"] == "system"
    assert "I'm June" in system["content"]  # SOUL.md
    assert "Today is" in system["content"]
    assert "Don't make one up" in system["content"]  # no [you] name in the test config
    assert turns[-1] == {"role": "user", "content": "what's for dinner"}
    # The conversation so far comes before it, each message once.
    assert {turn["role"] for turn in turns[:-1]} == {"user", "assistant"}
    assert [t["content"] for t in turns].count("what's for dinner") == 1


def test_the_prompt_uses_your_name(settings, fake_model):
    client = _paired(dataclasses.replace(settings, you=YouSettings(name="Sam")), fake_model.url)
    try:
        send(client, text="hey", agent="local")
    finally:
        client.__exit__(None, None, None)
    assert "You're texting with Sam." in fake_model.calls[-1]["messages"][0]["content"]


def test_memory_comes_from_the_wiki(model_chat, fake_model):
    events = send(model_chat, text="is the mac mini still dropping off the wifi", agent="local")
    remembered = [data["title"] for name, data in events if name == "memory"]
    assert "Mac mini" in remembered
    system = fake_model.calls[-1]["messages"][0]["content"]
    assert "## What you remember" in system and "### Mac mini" in system
    assert events[-1][1]["memory"][0]["title"] == remembered[0]


def test_a_message_about_nothing_remembers_nothing(model_chat, fake_model):
    events = send(model_chat, text="lol ok", agent="local")
    assert not [name for name, _ in events if name == "memory"]
    assert "## What you remember" not in fake_model.calls[-1]["messages"][0]["content"]


def test_a_bot_reply_is_rewritten_once(model_chat, fake_model):
    fake_model.replies += ["Certainly! The longer cable arrives Thursday.", "longer cable lands thursday"]
    events = send(model_chat, text="when's the cable coming", agent="local")
    assert events[-1][1]["text"] == "longer cable lands thursday"
    assert len(fake_model.calls) == 2
    asked_again = fake_model.calls[-1]["messages"]
    # The draft is tidied first (the last full stop goes), then rewritten for "Certainly".
    assert asked_again[-2] == {"role": "assistant", "content": "Certainly! The longer cable arrives Thursday"}
    assert asked_again[-1]["content"].startswith("This sounds like a bot")
    # The draft streamed as it was written; the rewrite comes in `done`, and the app swaps it in.
    assert "".join(data["text"] for name, data in events if name == "delta") == "Certainly! The longer cable arrives Thursday."
    assert events[-1][0] == "done"


def test_no_model_server_is_an_error_event(settings):
    client = _paired(settings, "http://127.0.0.1:9/v1")  # nothing listens on port 9
    try:
        events = send(client, text="hello?", agent="local")
    finally:
        client.__exit__(None, None, None)
    assert [name for name, _ in events] == ["error"]
    assert events[0][1]["code"] == "unavailable"


def test_recall_ranks_pages_by_the_words_they_share(model_chat):
    state = model_chat.app.state.june
    titles = [page.title for page in recall(state.wiki, "did the gpu box finish training")]
    assert titles and titles[0] == "GPU box"
    assert recall(state.wiki, "the and of to is") == []



def test_a_dash_and_a_last_full_stop_are_tidied_without_a_rewrite(model_chat, fake_model):
    fake_model.replies += [LOOKED_UP, "cable lands thursday — longer one this time."]
    events = send(model_chat, text="cable?", agent="local")
    assert events[-1][1]["text"] == "cable lands thursday, longer one this time"
    assert len(fake_model.calls) == 2  # the lookup and the answer: no third call for a rewrite



def test_a_reply_cut_off_mid_stream_is_an_error(settings):
    """A model server that closes the stream without [DONE] or a finish reason: not a finished reply."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Cut(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"half a sen"}}]}\n\n')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Cut)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = _paired(settings, f"http://127.0.0.1:{server.server_port}/v1")
    try:
        events = send(client, text="hello", agent="local")
        assert [name for name, _ in events] == ["delta", "error"]
        assert "hello" in [m["text"] for m in client.get("/v1/chat/messages").json()]
        assert "half a sen" not in [m["text"] for m in client.get("/v1/chat/messages").json()]
    finally:
        client.__exit__(None, None, None)
        server.shutdown()

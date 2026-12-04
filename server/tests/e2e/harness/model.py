"""The model box, scripted: it answers from a script and keeps every request it was given.

It is the repository's own stand-in for an OpenAI-compatible model server (``fake_model_server.model_server``,
which speaks the stream the way LM Studio and llama.cpp do), with a script on top:

    model.script(call("run_command", command="touch made.txt", why="Make a file"), "It's up to you.")

The first request to the model gets the first reply (a tool call here), the next gets the next, and so on. A
reply is a string (what June says) or ``call(...)`` (a tool June is asked to use). When the script runs out,
``default`` answers. ``when(words, reply)`` answers any request whose last message holds ``words``, whatever is
left in the script. ``background(words, reply)`` answers what the server asks on its own, by words in the system prompt, and
leaves the script alone. What the server sent is in ``requests``: ``system(r)`` is its system prompt, ``user(r)`` the
last thing said to it, ``tools(r)`` the names of the tools it offered, ``turns()`` the requests that were a chat
or task turn (the ones that offered tools).
"""

from __future__ import annotations

import http.client
import json
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fake_model_server import model_server, tool_call

from .server import MODEL


def call(name: str, call_id: str = "call_1", **arguments) -> dict:
    """A reply that asks June to use a tool."""
    return {"content": "", "tool_calls": [tool_call(name, arguments, call_id)]}


def _text_of(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content or "")


def system(request: dict) -> str:
    return next((_text_of(m) for m in request.get("messages", []) if m.get("role") == "system"), "")


def user(request: dict) -> str:
    return next((_text_of(m) for m in reversed(request.get("messages", [])) if m.get("role") == "user"), "")


def tools(request: dict) -> list[str]:
    return [tool["function"]["name"] for tool in request.get("tools") or []]


def everything_said(request: dict) -> str:
    """All of the messages in a request as one string, for a test that asks whether some words reached the model."""
    return json.dumps(request.get("messages", []), ensure_ascii=False)


class _Front(BaseHTTPRequestHandler):
    """The model's address when faults are on: it passes each request to the scripted model, unless a fault says to answer
    with an error status or to cut the answer off, the way a real model server does when something goes wrong."""

    protocol_version = "HTTP/1.0"

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802 (the name http.server wants)
        self._pass(None)

    def do_POST(self) -> None:  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        refusal = self.server.model.refusal(len(body))
        if refusal is not None:
            status, text = refusal
            payload = json.dumps({"error": {"message": text, "type": "server_error"}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self._pass(body)

    def _pass(self, body: bytes | None) -> None:
        upstream = http.client.HTTPConnection("127.0.0.1", self.server.upstream, timeout=120)
        headers = {key: value for key, value in self.headers.items() if key.lower() in ("content-type", "authorization")}
        upstream.request(self.command, self.path, body, headers)
        answer = upstream.getresponse()
        self.send_response(answer.status)
        self.send_header("Content-Type", answer.getheader("Content-Type", "application/json"))
        self.end_headers()
        sent, cut = 0, self.server.model.cut_after
        while chunk := answer.read(256):
            if cut is not None and sent + len(chunk) > cut:
                self.wfile.write(chunk[: max(cut - sent, 0)])
                self.wfile.flush()
                return  # the connection closes: the answer stops in the middle
            self.wfile.write(chunk)
            self.wfile.flush()
            sent += len(chunk)


class ScriptedModel:
    def __init__(self, default: str = "Okay.", models: tuple[str, ...] = (MODEL,), faults: bool = False) -> None:
        self.default = default
        self.models = list(models)
        self.faults = faults  # put a front on the model's address that can fail the way a real model server does
        self.limit: int | None = None
        self.error: tuple[int, str] | None = None
        self.cut_after: int | None = None
        self._script: list = []
        self._rules: list[tuple[str, object]] = []
        self._background: list[tuple[str, object, str]] = []
        self.background_seen: list[dict] = []  # what the background rules answered: kept across ``reset``
        # After the owner answers a card from chat, June picks the turn up again and asks the model what to say. That
        # request comes by itself, a moment after the answer, and must not take a reply meant for a later chat turn: so it
        # is always answered here, whatever the script holds. A test that cares what she says sets ``wake``.
        self.wake = "Okay."
        self._background.append(('talk to them as "you"', lambda: self.wake, "user"))
        self._lock = threading.Lock()
        self._stack = ExitStack()
        self.url = ""
        self.requests: list[dict] = []

    # -- the script ---------------------------------------------------------------------------------

    def script(self, *replies) -> None:
        """Replies for the next requests, in order."""
        with self._lock:
            self._script += list(replies)

    def when(self, words: str, reply) -> None:
        """Answer every request whose last message holds ``words`` (the script, if it has something, goes first)."""
        with self._lock:
            self._rules.append((words, reply))

    def background(self, words: str, reply, where: str = "system") -> None:
        """Answer every request whose system prompt (or, with ``where="user"``, last message) holds ``words`` without
        touching the script: for what the server asks the model on its own (the mail reader's questions, say), which must
        not take a reply meant for a chat turn. ``reply`` may be a function that gives it. These stay across ``reset``,
        and so does the list of what they were asked (``background_seen``)."""
        with self._lock:
            self._background.append((words, reply, where))

    def reset(self) -> None:
        """Forget the script, the rules, the faults and what was asked, between tests that share this model. ``background`` stays."""
        with self._lock:
            self._script.clear()
            self._rules.clear()
            self.limit = self.error = self.cut_after = None
            self.wake = "Okay."
        self.requests.clear()

    # -- faults (need ``faults=True``) --------------------------------------------------------------

    def refuse_over(self, size: int) -> None:
        """Answer HTTP 400 "the request exceeds the available context size" to any request bigger than ``size`` bytes, as
        llama-server does."""
        self.limit = size

    def fail_with(self, status: int, text: str) -> None:
        """Answer every request with this HTTP error."""
        self.error = (status, text)

    def stop_midway(self, after_bytes: int = 700) -> None:
        """Let an answer start, then drop the connection after this many bytes of it."""
        self.cut_after = after_bytes

    def refusal(self, size: int) -> tuple[int, str] | None:
        if self.error is not None:
            return self.error
        if self.limit is not None and size > self.limit:
            return 400, "the request exceeds the available context size"
        return None

    def _respond(self, body: dict):
        with self._lock:
            prompt, last = system(body), user(body)
            for words, reply, where in self._background:
                if words in (prompt if where == "system" else last):
                    self.background_seen.append(body)
                    return reply() if callable(reply) else reply
            if self._script:
                return self._script.pop(0)
            last = user(body)
            for words, reply in self._rules:
                if words in last:
                    return reply
        return self.default

    # -- what it was asked --------------------------------------------------------------------------

    def turns(self) -> list[dict]:
        return [r for r in list(self.requests) if r.get("tools")]

    @property
    def last(self) -> dict:
        return self.requests[-1]

    # -- running ------------------------------------------------------------------------------------

    def __enter__(self) -> ScriptedModel:
        stand_in = self._stack.enter_context(model_server(self._respond, models=self.models))
        self.url = stand_in.url
        self.requests = stand_in.requests  # the server's own list: it is appended to as requests arrive
        if self.faults:
            front = ThreadingHTTPServer(("127.0.0.1", 0), _Front)
            front.model, front.upstream = self, int(stand_in.url.split(":")[2].split("/")[0])
            threading.Thread(target=front.serve_forever, daemon=True).start()
            self._stack.callback(lambda: (front.shutdown(), front.server_close()))
            self.url = f"http://127.0.0.1:{front.server_port}/v1"
        return self

    def __exit__(self, *_) -> None:
        self._stack.close()

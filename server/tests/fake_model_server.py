"""A stand-in for an OpenAI-compatible model server (LM Studio), for the evals' tests.

``respond(body)`` gets each request's JSON and returns the reply: text, or a dict like
``{"tool_calls": [...], "content": "", "slow": 0.01}`` for a turn that asks for tools.
Streamed requests get server-sent events, the way LM Studio sends them.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace


def tool_call(name: str, arguments: dict | str, call_id: str = "call_1") -> dict:
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": text}}


@contextmanager
def model_server(respond: Callable[[dict], object], models: list[str] | None = None):
    """``models``, when given, are the ids ``GET /v1/models`` lists, so a command can ask the server what it has."""
    requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            payload = json.dumps({"object": "list", "data": [{"id": name, "object": "model"} for name in models or []]}).encode()
            self.send_response(200 if models is not None and self.path.rstrip("/").endswith("/models") else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):  # noqa: N802 (the name http.server wants)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            reply = respond(body)
            text = reply if isinstance(reply, str) else reply.get("content", "")
            calls = [] if isinstance(reply, str) else reply.get("tool_calls", [])
            if not body.get("stream"):
                message = {"role": "assistant", "content": text, **({"tool_calls": calls} if calls else {})}
                payload = json.dumps({"choices": [{"message": message}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [{"reasoning_content": "thinking about it."}]
            chunks += [{"content": piece} for piece in re.findall(r"\S+\s*", text)]
            for index, call in enumerate(calls):
                arguments = call["function"]["arguments"]
                half = len(arguments) // 2
                head = {"index": index, "id": call["id"], "type": "function", "function": {"name": call["function"]["name"], "arguments": ""}}
                chunks.append({"tool_calls": [head]})
                chunks.append({"tool_calls": [{"index": index, "function": {"arguments": arguments[:half]}}]})
                chunks.append({"tool_calls": [{"index": index, "function": {"arguments": arguments[half:]}}]})
            slow = 0 if isinstance(reply, str) else reply.get("slow", 0)
            for delta in chunks:
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
                if slow:
                    self.wfile.flush()
                    time.sleep(slow)
            self.wfile.write(b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/v1", requests=requests)
    finally:
        server.shutdown()
        server.server_close()

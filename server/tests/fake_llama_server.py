"""A stand-in for llama.cpp's ``llama-server``, for the add-on tests.

Speaks the parts the experiment uses: ``GET /health``, ``GET`` and ``POST /lora-adapters``, and a chat endpoint
whose answer comes from ``respond(body, scales)`` (the scale of each add-on by name). As a program (``python fake_llama_server.py --port N [--lora FILE
[--lora-init-without-apply]]``) it reads the adapter file once at start, as llama-server does, then does not need it again.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace


def make_server(port: int = 0, *, adapters: list[str] = (), applied: bool = True, respond: Callable[[dict, dict], str] | None = None):
    state = SimpleNamespace(adapters=[], requests=[], posts=[])
    state.adapters = [{"id": number, "path": path, "scale": 1.0 if applied else 0.0} for number, path in enumerate(adapters)]
    respond = respond or (lambda body, scale: "ok")

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload) -> None:
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                self._send(200, {"status": "ok"})
            elif self.path == "/lora-adapters":
                self._send(200, state.adapters)
            else:
                self._send(404, {})

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/lora-adapters":
                state.posts.append(body)
                for entry in body:
                    for adapter in state.adapters:
                        if adapter["id"] == entry["id"]:
                            adapter["scale"] = entry["scale"]
                self._send(200, {"success": True})
                return
            state.requests.append(body)
            scale = {a["path"].replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]: a["scale"] for a in state.adapters}
            reply = respond(body, scale)
            text = reply if isinstance(reply, str) else reply.get("content", "")
            calls = [] if isinstance(reply, str) else reply.get("tool_calls", [])
            message = {"role": "assistant", "content": text, **({"tool_calls": calls} if calls else {})}
            self._send(200, {"choices": [{"message": message}]})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.server = server
    state.url = f"http://127.0.0.1:{server.server_port}/v1"
    state.stop = lambda: (server.shutdown(), server.server_close())
    return state


def main(argv: list[str]) -> int:
    port, adapters, applied = 0, [], True
    for number, arg in enumerate(argv):
        if arg == "--port":
            port = int(argv[number + 1])
        elif arg == "--lora":
            adapters.append(argv[number + 1])
        elif arg == "--lora-init-without-apply":
            applied = False
    for adapter in adapters:
        Path(adapter).read_bytes()  # the file must be there at start, and only then
    state = make_server(port, adapters=adapters, applied=applied)
    try:
        threading.Event().wait()
    finally:
        state.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

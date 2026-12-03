"""A small APNs for the tests: HTTP/2 on this machine (plain TCP, no TLS), recording every push it gets.

It answers like Apple: 200 for a push it takes, and for a token you told it about, the status and the
``{"reason": ...}`` body Apple would send (410 Unregistered, 400 BadDeviceToken, 403 ExpiredProviderToken).
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field

from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import DataReceived, RequestReceived, StreamEnded


@dataclass
class Push:
    token: str  # the device token from the path
    headers: dict[str, str]
    body: dict
    raw: bytes
    connection: int  # which connection it came over


@dataclass
class FakeApns:
    pushes: list[Push] = field(default_factory=list)
    connections: int = 0
    answers: dict[str, list[tuple[int, str]]] = field(default_factory=dict)  # token -> answers to give, one per push

    def __post_init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._server = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._ready = threading.Event()
        self.url = ""

    # --- running ---

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._server = self._loop.run_until_complete(asyncio.start_server(self._serve, "127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        self._ready.set()
        self._loop.run_forever()

    def start(self) -> FakeApns:
        self._thread.start()
        assert self._ready.wait(5)
        return self

    def stop(self) -> None:
        async def close() -> None:
            self._server.close()
            await self._server.wait_closed()

        asyncio.run_coroutine_threadsafe(close(), self._loop).result(5)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)

    # --- what it says ---

    def answer(self, token: str, *answers: tuple[int, str]) -> None:
        """The next pushes to ``token`` get these answers (status, reason); after them, 200."""
        self.answers.setdefault(token, []).extend(answers)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        number = self.connections
        conn = H2Connection(H2Configuration(client_side=False, header_encoding="utf-8"))
        conn.initiate_connection()
        writer.write(conn.data_to_send())
        streams: dict[int, dict] = {}
        try:
            while data := await reader.read(65535):
                for event in conn.receive_data(data):
                    if isinstance(event, RequestReceived):
                        streams[event.stream_id] = {"headers": dict(event.headers), "body": b""}
                    elif isinstance(event, DataReceived):
                        streams[event.stream_id]["body"] += event.data
                        conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                    elif isinstance(event, StreamEnded):
                        self._reply(conn, event.stream_id, streams.pop(event.stream_id), number)
                writer.write(conn.data_to_send())
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    def _reply(self, conn: H2Connection, stream_id: int, request: dict, number: int) -> None:
        headers = request["headers"]
        token = headers[":path"].rsplit("/", 1)[-1]
        self.pushes.append(
            Push(
                token=token,
                headers={name: value for name, value in headers.items()},
                body=json.loads(request["body"] or b"{}"),
                raw=request["body"],
                connection=number,
            )
        )
        status, reason = self.answers.get(token, [(200, "")]).pop(0) if self.answers.get(token) else (200, "")
        body = json.dumps({"reason": reason}).encode() if reason else b""
        conn.send_headers(stream_id, [(":status", str(status)), ("content-length", str(len(body)))])
        conn.send_data(stream_id, body, end_stream=True)

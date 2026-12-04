"""How June's zones talk: HTTP on a Unix socket, with the caller's user id checked on every connection.

Keys and the Messages reader each listen on a socket file in a folder of their own. The folder and
the file let only Core's account in, and on top of that every connection is checked by the user id
the kernel gives for the other end (``LOCAL_PEERCRED`` on macOS, ``SO_PEERCRED`` on Linux). A
connection from any other user id is closed before a byte of it is read.

Standard library only: this runs in the small programs that hold secrets and Full Disk Access.
"""

from __future__ import annotations

import http.client
import http.server
import json
import os
import socket
import socketserver
import stat
import struct
import sys
from pathlib import Path
from typing import Any

MOST_JSON = 256_000  # a request to Keys or the reader is a few lines of JSON

# macOS: getsockopt(SOL_LOCAL, LOCAL_PEERCRED) gives a struct xucred (version, uid, groups).
_SOL_LOCAL = 0
_LOCAL_PEERCRED = 0x001
_XUCRED_SIZE = 76


def peer_uid(sock: socket.socket) -> int | None:
    """The user id of the process at the other end of a Unix socket, or None if the system won't say."""
    try:
        if sys.platform == "darwin":
            raw = sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED_SIZE)
            _version, uid = struct.unpack_from("=II", raw)
            return uid
        if hasattr(socket, "SO_PEERCRED"):
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", raw)
            return uid
    except (OSError, struct.error):
        return None
    return None


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """A threaded HTTP server on a Unix socket that only lets ``allowed`` user ids in.

    ``refused(uid)`` is called for every connection turned away (the owner of the server logs it)."""

    daemon_threads = True
    request_queue_size = 16

    def __init__(self, path: str | Path, handler: type[http.server.BaseHTTPRequestHandler], allowed: set[int], *, mode: int = 0o660) -> None:
        self.path = str(path)
        self.allowed = set(allowed)
        _clear_stale(Path(self.path))
        super().__init__(self.path, handler)
        os.chmod(self.path, mode)

    def verify_request(self, request, client_address) -> bool:  # noqa: ARG002
        uid = peer_uid(request)
        if uid is None or uid not in self.allowed:
            self.refused(uid)
            return False
        return True

    def refused(self, uid: int | None) -> None:
        pass

    def server_close(self) -> None:
        super().server_close()
        try:
            if stat.S_ISSOCK(os.lstat(self.path).st_mode):
                os.unlink(self.path)
        except OSError:
            pass


def _clear_stale(path: Path) -> None:
    """A socket file left by a run that stopped is removed. Anything else in its place is not touched."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode):
        raise OSError(f"{path.name} is in the way and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(1)
        probe.connect(str(path))
    except OSError:
        os.unlink(path)  # nobody answers on it
        return
    finally:
        probe.close()
    raise OSError(f"Something is already listening on {path.name}")


class Handler(http.server.BaseHTTPRequestHandler):
    """Requests and answers in JSON. Never logs a request line: the server logs what it chooses to."""

    protocol_version = "HTTP/1.1"
    server_version = "june"
    sys_version = ""
    timeout = 120

    def address_string(self) -> str:
        return "local"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    @property
    def caller(self) -> int | None:
        return peer_uid(self.request)

    def read_body(self, most: int) -> bytes | None:
        """The request's body, or None when it has none it may send (too big, or sent in chunks)."""
        if self.headers.get("transfer-encoding"):
            return None
        try:
            size = int(self.headers.get("content-length") or 0)
        except ValueError:
            return None
        if size < 0 or size > most:
            return None
        return self.rfile.read(size) if size else b""

    def read_json(self) -> dict | None:
        raw = self.read_body(MOST_JSON)
        if raw is None:
            return None
        try:
            value = json.loads(raw or b"{}")
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def send_json(self, status: int, value: Any, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        for name, header in (headers or {}).items():
            self.send_header(name, header)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)


# --- the client side ---------------------------------------------------------------------------


class UnixConnection(http.client.HTTPConnection):
    """``http.client`` over a Unix socket. ``server_uid`` is the user id of the program that answered."""

    def __init__(self, socket_path: str | Path, timeout: float = 30.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.socket_path = str(socket_path)
        self.server_uid: int | None = None

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.socket_path)
        except OSError:
            sock.close()
            raise
        self.server_uid = peer_uid(sock)
        self.sock = sock


class Unreachable(Exception):
    """Nothing answers on the socket, or the answer wasn't JSON."""


def call(
    socket_path: str | Path, method: str, route: str, body: dict | None = None, timeout: float = 30.0, most: int = 8_000_000
) -> tuple[int, Any, int | None]:
    """One request. Returns ``(status, the JSON answer, the user id that answered)``. Raises ``Unreachable``."""
    connection = UnixConnection(socket_path, timeout)
    try:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"content-type": "application/json"} if data is not None else {}
        connection.request(method, route, body=data, headers=headers)
        response = connection.getresponse()
        raw = response.read(most + 1)
        if len(raw) > most:
            raise Unreachable("The answer was too long.")
        try:
            value = json.loads(raw or b"null")
        except ValueError:
            raise Unreachable("The answer wasn't JSON.") from None
        return response.status, value, connection.server_uid
    except (OSError, http.client.HTTPException) as problem:
        raise Unreachable(type(problem).__name__) from None
    finally:
        connection.close()

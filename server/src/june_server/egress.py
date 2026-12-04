"""The way out of the workroom: an HTTP forward proxy that June's core runs.

Everything in the workroom that talks to the internet (the browser, ``curl``, ``pip``,
an MCP program) goes through this proxy, and nothing else leaves the room. For each
request the proxy:

1. reads where it goes: ``CONNECT host:port`` for https and other tunnels, or a full
   ``http://`` address for plain http;
2. refuses names and addresses that are not on the public internet (this machine, the
   home network, link-local, Tailscale), the same vetting as ``browser_egress``;
3. asks the policy, ``policy(host, port, method, path)``, which answers allow, ask or
   deny, alone or with a reason: ``(verdict, "why")``. The path has no query. For a tunnel
   the method is ``CONNECT`` and the path is ``None``. A policy that takes a ``who``
   keyword also gets which room or client asked. "Ask" goes to the ``ask`` callback when
   there is one, and is a no otherwise;
4. resolves the name itself and connects only to a public address it vetted;
5. logs one line: what the policy said, the method, host, port and path, never the
   query, and how it went.

Who asked: a room's connection comes in through ``open(who)``, in this process, so the
proxy knows the room for certain (``rooms.py`` keeps one room per kind of hand). A client
on this machine (a remote tool server's connection, made by the core) comes in over TCP
through a door, ``door(who)``: a proxy address with a password only the core knows, which
names it. A connection with neither is ``who=None``.

The gate is the policy for June's rooms (``rooms.GatePolicy``). ``web_only`` (public
addresses on ports 80 and 443) is the policy for the command line and the tests.

A plain http request carries exactly one request: the proxy asks the upstream to close
after its answer and reads nothing more from the client, so a second request on the same
connection cannot slip past the policy. Inside a tunnel the proxy sees only bytes: the
policy decides on the host and port, not on what is said inside.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import enum
import inspect
import ipaddress
import logging
import secrets
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from .browser_egress import _connect as connect_public
from .browser_egress import _public

__all__ = ["EgressProxy", "StandIns", "Verdict", "connect_public", "private_name", "web_only"]

log = logging.getLogger("june.egress")

HEAD_LIMIT = 64 * 1024
MOST_HEADERS = 100
HEAD_SECONDS = 10
IDLE_SECONDS = 600
MOST_CONNECTIONS = 256
CHUNK = 64 * 1024
KEEP_EVERY = 1.0  # how often, at most, an open connection asks whether it may still carry bytes
# Names that only mean something inside the home or this machine.
PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".home.arpa", ".lan", ".home")
# Request headers that are about the hop to the proxy, not for the site.
HOP_HEADERS = {"connection", "proxy-connection", "keep-alive", "proxy-authorization", "proxy-authenticate", "te",
               "trailer", "upgrade", "expect", "host"}  # fmt: skip


class Verdict(enum.StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


# ``policy(host, port, method, path)``, or with a ``who`` keyword. It returns a verdict, or (verdict, reason).
Policy = Callable[..., "Verdict | str | tuple | Awaitable[Verdict | str | tuple]"]
Asker = Callable[..., Awaitable[bool]]
Connector = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


def _takes_who(function: Callable) -> bool:
    try:
        parameters = inspect.signature(function).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "who" or p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)


class StandIns:
    """Tokens the room holds instead of real ones. Not active yet: the design is in ``docs/workroom.md``.

    A program in a room that needs a token (an API key for a tool server, a git password) gets a placeholder, made
    here and bound to the one host the real token is for. The proxy would swap the placeholder for the real token on
    its way to that host, and refuse a request that carries it anywhere else. Swapping needs the proxy to read inside
    https for those hosts, which isn't built: until it is, ``EgressProxy`` refuses any connection to a bound host, so a
    placeholder never stands in for nothing, and no real token goes into a room."""

    PREFIX = "june-stand-in-"

    def __init__(self) -> None:
        self._bound: dict[str, tuple[str, Callable[[], str]]] = {}  # placeholder -> (host, where the real one is)

    def make(self, host: str, real: Callable[[], str]) -> str:
        """A new placeholder for the token ``real()`` gives, good only for ``host``."""
        placeholder = self.PREFIX + secrets.token_urlsafe(24)
        self._bound[placeholder] = (host.lower().rstrip("."), real)
        return placeholder

    def hosts(self) -> set[str]:
        return {host for host, _ in self._bound.values()}

    def bound_to(self, placeholder: str) -> str | None:
        found = self._bound.get(placeholder)
        return found[0] if found else None

    def forget(self, placeholder: str) -> None:
        self._bound.pop(placeholder, None)


def web_only(host: str, port: int, method: str, path: str | None) -> Verdict:
    """The starting policy: web ports only. Address vetting still applies on top."""
    return Verdict.ALLOW if port in (80, 443) else Verdict.DENY


def private_name(host: str) -> bool:
    """True for a name or address that is not on the public internet."""
    host = host.lower().rstrip(".")
    try:
        return not _public(host)
    except ValueError:
        pass
    if not host or "." not in host or host == "localhost" or host.endswith(PRIVATE_SUFFIXES):
        return True
    return any(not (part.isascii() and part.replace("-", "").replace("_", "").isalnum()) for part in host.split("."))


class _Refused(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


def _authority(host: str, port: int, default: int) -> str:
    shown = f"[{host}]" if ":" in host else host
    return shown if port == default else f"{shown}:{port}"


def _target(text: str) -> tuple[str, int]:
    """``host:port`` or ``[v6]:port`` from a CONNECT line."""
    if text.startswith("["):
        host, sep, rest = text[1:].partition("]")
        if not sep or not rest.startswith(":"):
            raise ValueError(text)
        port = rest[1:]
    else:
        host, sep, port = text.rpartition(":")
        if not sep or ":" in host:
            raise ValueError(text)
    number = int(port)
    if not host or not 0 < number < 65536:
        raise ValueError(text)
    return host, number


async def _read_head(reader: asyncio.StreamReader) -> tuple[str, list[tuple[str, str]]]:
    """A request or status line and its headers, within the limits."""
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as error:
        raise _Refused(431, "Headers too large") from error
    lines = head[:-4].decode("latin-1").split("\r\n")
    if len(lines) > MOST_HEADERS + 1:
        raise _Refused(431, "Too many headers")
    headers = []
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip() or not name.isascii():
            raise _Refused(400, "Bad header")
        headers.append((name, value.strip()))
    return lines[0], headers


class _Keep:
    """Whether a connection may still carry bytes (June isn't paused), asked at most every ``KEEP_EVERY`` seconds.
    Shared by both directions of a tunnel: once one finds June paused, the other carries nothing more either."""

    def __init__(self, still: Callable[[], bool] | None) -> None:
        self.still, self.asked, self.closed = still, -KEEP_EVERY, False

    def check(self) -> None:
        if self.closed:
            raise ConnectionAbortedError("closed by June")
        if self.still is None:
            return
        now = asyncio.get_running_loop().time()
        if now - self.asked >= KEEP_EVERY:
            self.asked = now
            if not self.still():
                self.closed = True
                raise ConnectionAbortedError("closed by June")


async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, keep: _Keep | None = None) -> None:
    while True:
        async with asyncio.timeout(IDLE_SECONDS):
            data = await reader.read(CHUNK)
        if not data:
            break
        if keep is not None:
            keep.check()
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        with contextlib.suppress(OSError):
            writer.write_eof()


async def _copy_exactly(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, size: int, keep: _Keep | None = None) -> None:
    while size > 0:
        async with asyncio.timeout(IDLE_SECONDS):
            data = await reader.read(min(size, CHUNK))
        if not data:
            raise asyncio.IncompleteReadError(b"", size)
        if keep is not None:
            keep.check()
        writer.write(data)
        await writer.drain()
        size -= len(data)


async def _copy_chunked(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, keep: _Keep | None = None) -> None:
    """A chunked body, to its end and not a byte further."""
    while True:
        async with asyncio.timeout(IDLE_SECONDS):
            line = await reader.readuntil(b"\r\n")
        size = int(line.split(b";", 1)[0].strip(), 16)
        writer.write(line)
        if size == 0:
            while True:  # trailers, up to the empty line
                async with asyncio.timeout(IDLE_SECONDS):
                    trailer = await reader.readuntil(b"\r\n")
                writer.write(trailer)
                if trailer == b"\r\n":
                    await writer.drain()
                    return
        await _copy_exactly(reader, writer, size, keep)
        async with asyncio.timeout(IDLE_SECONDS):
            end = await reader.readexactly(2)
        if end != b"\r\n":
            raise ValueError("Bad chunk")
        writer.write(end)
        await writer.drain()


class EgressProxy:
    def __init__(
        self,
        policy: Policy,
        *,
        ask: Asker | None = None,
        connect: Connector = connect_public,
        ask_seconds: float = 120,
        stand_ins: StandIns | None = None,
        keep_open: Callable[[], bool] | None = None,
        refused: Callable[[str, int, str, str | None, str | None, str], None] | None = None,
    ) -> None:
        self._policy = policy
        self._ask = ask
        self._policy_who = _takes_who(policy)
        self._ask_who = ask is not None and _takes_who(ask)
        self._connect = connect
        self._ask_seconds = ask_seconds
        self._stand_ins = stand_ins
        # Asked while a connection carries bytes: False closes it (June was paused after it opened).
        self._keep_open = keep_open
        # Told of a request turned away before the policy was asked (a private address, a host held for a stand-in):
        # ``refused(host, port, method, path, who, reason)``. The gate's log keeps it, like every other request.
        self._refused = refused
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task] = set()
        self._doors: dict[str, str] = {}  # password -> who
        self.address: tuple[str, int] | None = None

    @property
    def url(self) -> str:
        if self.address is None:
            raise RuntimeError("The proxy is not running")
        return f"http://{self.address[0]}:{self.address[1]}"

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> tuple[str, int]:
        self._server = await asyncio.start_server(self._accept, host, port, limit=HEAD_LIMIT)
        self.address = self._server.sockets[0].getsockname()[:2]
        return self.address

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server:
            server.close()
        connections = tuple(self._connections)
        for task in connections:
            task.cancel()
        await asyncio.gather(*connections, return_exceptions=True)
        if server:
            await server.wait_closed()
        self.address = None

    def _accept(self, client: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._server is None or len(self._connections) >= MOST_CONNECTIONS:
            writer.close()
            return
        self._track(asyncio.create_task(self._serve(client, writer)))

    def _track(self, task: asyncio.Task) -> None:
        self._connections.add(task)
        task.add_done_callback(self._connections.discard)

    async def open(self, who: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """A connection to the proxy for ``who`` (a room), made in this process: the proxy knows for certain who it is."""
        if self._server is None or len(self._connections) >= MOST_CONNECTIONS:
            raise OSError("The proxy is not taking connections")
        ours, theirs = socket.socketpair()
        try:
            client, writer = await asyncio.open_connection(sock=ours, limit=HEAD_LIMIT)
            outside = await asyncio.open_connection(sock=theirs)
        except BaseException:
            ours.close()
            theirs.close()
            raise
        self._track(asyncio.create_task(self._serve(client, writer, who)))
        return outside

    def door(self, who: str) -> str:
        """A proxy address for a client on this machine that names it as ``who``, by a password only this process
        knows. For the core's own clients (a remote tool server), never for a room."""
        if self.address is None:
            raise RuntimeError("The proxy is not running")
        password = next((key for key, name in self._doors.items() if name == who), None) or secrets.token_urlsafe(24)
        self._doors[password] = who
        return f"http://june:{password}@{self.address[0]}:{self.address[1]}"

    def _who(self, headers: list[tuple[str, str]]) -> str | None:
        for name, value in headers:
            if name.lower() != "proxy-authorization":
                continue
            scheme, _, encoded = value.partition(" ")
            if scheme.lower() != "basic":
                return None
            try:
                _, _, password = base64.b64decode(encoded.strip(), validate=True).decode("latin-1").partition(":")
            except (binascii.Error, ValueError):
                return None
            for key, who in self._doors.items():
                if secrets.compare_digest(key.encode(), password.encode()):
                    return who
            return None
        return None

    async def _decide(self, host: str, port: int, method: str, path: str | None, who: str | None) -> tuple[Verdict, str]:
        more = {"who": who} if self._policy_who else {}
        try:
            said = self._policy(host, port, method, path, **more)
            if inspect.isawaitable(said):
                said = await said
            verdict, reason = said if isinstance(said, tuple) else (said, "")
            verdict, reason = Verdict(verdict), str(reason or "")
        except Exception:  # a policy that fails says no
            log.exception("egress policy failed for %s:%d", host, port)
            return Verdict.DENY, ""
        if verdict is not Verdict.ASK:
            return verdict, reason
        if self._ask is None:
            return Verdict.DENY, reason
        more = {"who": who} if self._ask_who else {}
        try:
            async with asyncio.timeout(self._ask_seconds):
                return (Verdict.ALLOW, "") if await self._ask(host, port, method, path, **more) is True else (Verdict.DENY, "They said no")
        except TimeoutError:
            log.info("egress ask for %s:%d had no answer in time", host, port)
            return Verdict.DENY, "No answer in time"
        except Exception:
            log.exception("egress ask failed for %s:%d", host, port)
            return Verdict.DENY, ""

    def _turned_away(self, host: str, port: int, method: str, path: str | None, who: str | None, reason: str) -> None:
        """Say so to ``refused``, if there is one. A line that can't be written never changes the answer."""
        if self._refused is None:
            return
        try:
            self._refused(host, port, method, path, who, reason)
        except Exception:
            log.exception("egress refusal of %s:%d could not be recorded", host, port)

    async def _open(self, host: str, port: int, method: str, path: str | None, who: str | None = None):
        """Vet, decide, log and connect. Returns the upstream streams, or raises ``_Refused``."""
        host = host.lower().rstrip(".")
        shown = f"{method} {_authority(host, port, 0)} {path or ''}".rstrip()
        if private_name(host):
            log.info("egress refused %s: not a public address", shown)
            self._turned_away(host, port, method, path, who, "Not a public address")
            raise _Refused(403, "Not a public address")
        if self._stand_ins is not None and host in self._stand_ins.hosts():
            log.info("egress refused %s: a stand-in host", shown)
            self._turned_away(host, port, method, path, who, "Tokens for this site can't be swapped in yet")
            raise _Refused(403, "Blocked by June: tokens for this site can't be swapped in yet")
        verdict, reason = await self._decide(host, port, method, path, who)
        if verdict is not Verdict.ALLOW:
            log.info("egress %s %s%s", verdict, shown, f" ({who})" if who else "")
            words = " ".join(reason.split())[:200].encode("ascii", "replace").decode()
            raise _Refused(403, f"Blocked by June: {words}" if words else "Blocked by June")
        try:
            async with asyncio.timeout(HEAD_SECONDS):
                upstream = await self._connect(host, port)
        except (OSError, TimeoutError) as error:
            log.info("egress allow %s: no connection", shown)
            raise _Refused(502, "No connection") from error
        peer = upstream[1].get_extra_info("peername")
        log.info("egress allow %s -> %s", shown, peer[0] if peer else "?")
        return upstream

    async def _serve(self, client: asyncio.StreamReader, writer: asyncio.StreamWriter, who: str | None = None) -> None:
        upstream: asyncio.StreamWriter | None = None
        keep: _Keep | None = None
        try:
            try:
                async with asyncio.timeout(HEAD_SECONDS):
                    line, headers = await _read_head(client)
                method, target, version = line.split(" ")
                if not method.isalpha() or not method.isupper() or version not in ("HTTP/1.1", "HTTP/1.0"):
                    raise _Refused(400, "Bad request")
                if who is None and self._doors:
                    who = self._who(headers)
                if method == "CONNECT":
                    try:
                        host, port = _target(target)
                    except ValueError as error:
                        raise _Refused(400, "Bad request") from error
                    remote, upstream = await self._open(host, port, method, None, who)
                    writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    await writer.drain()
                    keep = _Keep(self._keep_open)
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(_relay(client, upstream, keep))
                        tasks.create_task(_relay(remote, writer, keep))
                    return
                remote, upstream = await self._forward(client, writer, method, target, headers, who)
            except (TimeoutError, ValueError, asyncio.IncompleteReadError) as error:
                raise _Refused(400, "Bad request") from error
        except _Refused as refused:
            with contextlib.suppress(OSError):
                body = refused.reason.encode() + b"\n"
                writer.write(
                    f"HTTP/1.1 {refused.status} {refused.reason}\r\nContent-Type: text/plain\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
                )
                await writer.drain()
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, ExceptionGroup):
            pass
        finally:
            if keep is not None and keep.closed:  # paused: what is still waiting to be sent is dropped, not sent
                writer.transport.abort()
                if upstream:
                    upstream.transport.abort()
            else:
                writer.close()
                if upstream:
                    upstream.close()

    async def _forward(self, client, writer, method: str, target: str, headers: list[tuple[str, str]], who: str | None = None):
        """One plain http request: rewritten to the site's form, its body, and the answer back."""
        url = urlsplit(target)
        if url.scheme != "http" or not url.hostname:
            raise _Refused(400, "Only http:// addresses here; use CONNECT for https")
        host, port = url.hostname, url.port or 80
        path = url.path or "/"
        names = {name.lower() for name, _ in headers}
        listed = {item.strip().lower() for name, value in headers if name.lower() == "connection" for item in value.split(",")}
        lengths = {value for name, value in headers if name.lower() == "content-length"}
        coding = [value.lower() for name, value in headers if name.lower() == "transfer-encoding"]
        if coding and (lengths or coding != ["chunked"]):
            raise _Refused(400, "Bad request")
        if len(lengths) > 1 or (lengths and not next(iter(lengths)).isdigit()):
            raise _Refused(400, "Bad request")
        remote, upstream = await self._open(host, port, method, path, who)
        keep = _Keep(self._keep_open)
        try:
            kept = [(name, value) for name, value in headers if name.lower() not in HOP_HEADERS | listed]
            request = [f"{method} {path}{'?' + url.query if url.query else ''} HTTP/1.1",
                       f"Host: {_authority(host, port, 80)}", *(f"{name}: {value}" for name, value in kept),
                       "Connection: close"]  # fmt: skip
            upstream.write(("\r\n".join(request) + "\r\n\r\n").encode("latin-1"))
            if "expect" in names:
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            await upstream.drain()

            async def body() -> None:
                if coding:
                    await _copy_chunked(client, upstream, keep)
                elif lengths:
                    await _copy_exactly(client, upstream, int(next(iter(lengths))), keep)

            async def answer() -> None:
                try:
                    async with asyncio.timeout(IDLE_SECONDS):
                        status, reply = await _read_head(remote)
                        while status.split(" ")[1:2] and status.split(" ")[1].startswith("1"):  # interim answers
                            status, reply = await _read_head(remote)
                except _Refused as error:
                    raise _Refused(502, "Bad answer from the site") from error
                kept = [f"{name}: {value}" for name, value in reply if name.lower() not in ("connection", "keep-alive", "proxy-connection")]
                writer.write(("\r\n".join([status, *kept, "Connection: close"]) + "\r\n\r\n").encode("latin-1"))
                await writer.drain()
                await _relay(remote, writer, keep)

            # The answer may come before the whole body was sent (a site that refuses an upload early).
            sending, answering = asyncio.create_task(body()), asyncio.create_task(answer())
            try:
                await asyncio.wait((sending, answering), return_when=asyncio.FIRST_COMPLETED)
                if sending.done() and not sending.cancelled() and sending.exception() is None:
                    await answering
                elif answering.done():
                    answering.result()
                else:
                    sending.result()
            finally:
                for task in (sending, answering):
                    task.cancel()
                await asyncio.gather(sending, answering, return_exceptions=True)
        except BaseException:
            upstream.close()
            raise
        return remote, upstream

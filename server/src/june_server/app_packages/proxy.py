"""The way out of an app's rooms: a proxy that reads inside https, so it can hold an app to its manifest.

``egress.py``'s proxy decides on a tunnel's host and port and passes its bytes through unread. That is enough for
June's own hands, not for an app: an app could write to its host during a call that only reads, or carry its key
somewhere else. So app rooms get this proxy instead (``docs/app-packages.md``, "Network"):

- **TLS ends here.** A room trusts one certificate authority, made for app rooms only and kept in Core
  (``AppCA``). The proxy answers a room's ``CONNECT`` with a certificate for the host it asked for, reads the one
  request inside, and opens its own TLS to the real host with the normal checks. Plain ``http://`` is refused:
  apps use ``https`` on 443.
- **One request per tunnel.** The proxy reads one request, asks the upstream to close after its answer, and closes
  the tunnel when it ends, so every request is checked.
- **The rules** come from the room's lease (``Lease``), which the runtime sets for each run and each tool call: the
  hosts the owner approved; ``GET`` and ``HEAD`` and the host's listed ``queries`` for a background run or a read call;
  also the ``requests`` the tool lists for a change call; nothing between calls; budgets of requests and of bytes
  sent out. Every request is also a gate decision (``net.fetch``), recorded, so the owner's rules and a pause apply.
- **Stand-ins.** An app holds ``june_si_…`` in place of its account's token. On a request to the host bound to that
  account, in the header its manifest names, the proxy swaps in the real token, which never enters the room. The
  stand-in anywhere else (another host, the address, another header, the body) is refused, and the lease's
  ``on_leak`` pauses the app.
- It logs per request: app, part, call, host, method, path without the query, status and bytes. Never bodies,
  queries or headers.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import os
import re
import secrets
import socket
import ssl
import tempfile
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from ..egress import _read_head, _Refused, _target, connect_public, private_name
from .manifest import Host, Tool

log = logging.getLogger("june.apps.proxy")

STAND_IN = "june_si_"
_STAND_IN = re.compile(r"june_si_[A-Za-z0-9]{32}")
HEAD_SECONDS = 10
IDLE_SECONDS = 60
CHUNK = 64 * 1024
MOST_ANSWER = 8 * 1024 * 1024  # what one answer may carry back into a room
# Request headers that are about the hop, not for the site.
HOP = {"connection", "proxy-connection", "keep-alive", "proxy-authorization", "te", "trailer", "upgrade", "expect", "host",
       "transfer-encoding", "content-length"}  # fmt: skip
READS = ("GET", "HEAD")


def new_stand_in() -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    return STAND_IN + "".join(secrets.choice(alphabet) for _ in range(32))


# --- the app rooms' certificate authority ---------------------------------------------------------


class AppCA:
    """A certificate authority only app rooms trust. Its key stays in Core, in ``folder`` (mode 700).

    Its certificates carry key identifiers, which strict verification (Python 3.13's default) needs. A host's
    certificate lasts 30 days and is made again a day before it ends."""

    LEAF_DAYS = 30
    RENEW = dt.timedelta(days=1)

    def __init__(self, folder: Path, *, now=lambda: dt.datetime.now(dt.UTC)) -> None:
        self.folder = folder
        self._now = now
        self._lock = threading.Lock()
        self._contexts: dict[str, tuple[ssl.SSLContext, dt.datetime]] = {}
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(folder, 0o700)
        key_file, cert_file = folder / "ca.key", folder / "ca.pem"
        if key_file.is_file() and cert_file.is_file():
            self._key = serialization.load_pem_private_key(key_file.read_bytes(), None)
            self._cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
            if not self._usable():  # an older authority without key identifiers, or one near its end: a new one
                self._make(key_file, cert_file)
        else:
            self._make(key_file, cert_file)

    def _usable(self) -> bool:
        try:
            self._cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
        except x509.ExtensionNotFound:
            return False
        return self._cert.not_valid_after_utc - self._now() > dt.timedelta(days=self.LEAF_DAYS + 1)

    def _make(self, key_file: Path, cert_file: Path) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "June app rooms")])
        now = self._now()
        self._cert = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(self._key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(self._key.public_key()), critical=False)
            .sign(self._key, hashes.SHA256())
        )  # fmt: skip
        _write_private(key_file, self._key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        _write_private(cert_file, self._cert.public_bytes(serialization.Encoding.PEM))
        self._contexts.clear()

    def pem(self) -> bytes:
        """The certificate a room trusts (never the key)."""
        return self._cert.public_bytes(serialization.Encoding.PEM)

    def context_for(self, host: str) -> ssl.SSLContext:
        """A server-side TLS context with a certificate for ``host``, signed by this authority."""
        with self._lock:
            now = self._now()
            found = self._contexts.get(host)
            if found is not None and found[1] - now > self.RENEW:
                return found[0]
            key = ec.generate_private_key(ec.SECP256R1())
            ends = now + dt.timedelta(days=self.LEAF_DAYS)
            ca_key = self._cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
            cert = (
                x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
                .issuer_name(self._cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(ends)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_key), critical=False)
                .sign(self._key, hashes.SHA256())
            )  # fmt: skip
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            with tempfile.TemporaryDirectory() as scratch:  # load_cert_chain reads files; they go at once
                chain, private = Path(scratch) / "chain.pem", Path(scratch) / "key.pem"
                _write_private(chain, cert.public_bytes(serialization.Encoding.PEM) + self.pem())
                _write_private(private, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                context.load_cert_chain(chain, private)
            self._contexts[host] = (context, ends)
            return context


def _payload(body: bytes | bytearray, headers: list[tuple[str, str]], method: str) -> bytes:
    """An answer's body as the app will read it, for the token check. Nothing is decompressed: the proxy asked for
    ``Accept-Encoding: identity``, so an encoded body is refused rather than read. A chunked body is read through its
    framing, so a token can't hide across two chunks. A HEAD answer has no body."""
    if method == "HEAD" or not body:
        return b""
    coding = ",".join(value.lower() for name, value in headers if name.lower() == "content-encoding").replace(" ", "")
    if coding not in ("", "identity"):
        raise _Refused(502, "June asked the service for a plain answer and got an encoded one")
    if not any(name.lower() == "transfer-encoding" and "chunked" in value.lower() for name, value in headers):
        return bytes(body)
    raw, data, at = bytes(body), bytearray(), 0
    while True:  # by position, so many small chunks cost no more than a few big ones
        end = raw.find(b"\r\n", at)
        if end < 0:
            raise _Refused(502, "The service's answer couldn't be read")
        try:
            size = int(raw[at:end].split(b";", 1)[0].strip() or b"x", 16)
        except ValueError:
            raise _Refused(502, "The service's answer couldn't be read") from None
        if size < 0 or end + 2 + size > len(raw):
            raise _Refused(502, "The service's answer couldn't be read")
        if size == 0:
            return bytes(data)
        data += raw[end + 2 : end + 2 + size]
        at = end + 2 + size + 2


def _write_private(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.chmod(path, 0o600)


# --- what a room may do now -----------------------------------------------------------------------


@dataclass
class Line:
    """One request, as the log keeps it: no query, body or header."""

    host: str
    method: str
    path: str
    status: int
    sent: int
    got: int
    why: str = ""


@dataclass
class Lease:
    """What one app room may do while a run or a call is in flight."""

    who: str  # the room's label
    install_id: str
    part: str  # view, background or tools
    hosts: dict[str, Host]  # the hosts the owner approved, by name
    account: str = ""  # the account the run or call is for
    call: Tool | None = None  # the tool call in flight; None between calls
    most_requests: int = 0
    most_out: int = 0
    stand_ins: dict[str, str] = field(default_factory=dict)  # stand-in -> account id, every one this app holds
    bound: dict[str, str] = field(default_factory=dict)  # host -> account id whose token goes there
    inject: dict[str, tuple[str, str]] = field(default_factory=dict)  # account id -> (header, value with {token})
    token: Callable[[str], str | None] = lambda account: None  # the real token for an account, from the key store
    on_leak: Callable[[str], None] = lambda host: None  # pauses the app
    paused: Callable[[], bool] = lambda: False
    lines: list[Line] = field(default_factory=list)
    requests: int = 0
    out: int = 0
    failed: str = ""  # why the run or call must fail: a budget, a leak
    ended: bool = False  # the run or call is over: a connection it opened carries nothing more

    def methods(self, host: str) -> list[str]:
        """``METHOD /path`` patterns allowed to ``host`` now, beyond GET and HEAD."""
        listed = self.hosts.get(host)
        allowed = list(listed.queries) if listed else []
        if self.call is not None and self.call.changes:
            allowed += list(self.call.requests)
        return allowed


def allowed(lease: Lease, host: str, method: str, path: str) -> str:
    """Why this request may not go, or "": the part, the call, the host, the method and path, the budgets."""
    if lease.part == "view":
        return "An app's page has no network"
    if lease.part == "tools" and lease.call is None:
        return "No tool call is running"
    if host not in lease.hosts:
        return f"{host} isn't a host this app lists"
    if lease.requests >= lease.most_requests:
        return "Too many requests for one run"
    if method in READS:
        return ""
    for pattern in lease.methods(host):
        want, _, shape = pattern.partition(" ")
        if want == method and _path_matches(shape, path):
            return ""
    if lease.call is not None and lease.call.changes:
        return f"{lease.call.name} doesn't list {method} {path}"
    return f"{method} isn't allowed while it only reads"


def _path_matches(pattern: str, path: str) -> bool:
    """``*`` matches one path segment."""
    parts, wants = path.split("/"), pattern.split("/")
    return len(parts) == len(wants) and all(want == "*" and part or want == part for want, part in zip(wants, parts, strict=True))


class AppPolicy:
    """The leases of the app rooms running now, and the gate every request is recorded with."""

    def __init__(self, gate) -> None:
        self.gate = gate
        self.leases: dict[str, Lease] = {}

    def begin(self, lease: Lease) -> None:
        self.leases[lease.who] = lease

    def end(self, lease: Lease) -> None:
        lease.ended = True
        if self.leases.get(lease.who) is lease:
            del self.leases[lease.who]

    async def decide(self, lease: Lease, host: str, method: str, path: str) -> str:
        """Why not, or "". The app's own rules first, then the gate (``net.fetch``), which records it."""
        if lease.ended or self.leases.get(lease.who) is not lease:
            return "That run or call is over"
        if self.gate.paused or lease.paused():
            return "Paused"
        why = allowed(lease, host, method, path)
        if why:
            if why.startswith("Too many"):
                lease.failed = lease.failed or why
            return why
        detail = f"{lease.install_id} {lease.part}" + (f" {lease.call.name}" if lease.call else "")
        decision = await self.gate.check("net.fetch", f"{host}:443{path}", detail, tainted=False, count=False)
        if not decision.allowed:
            self.gate.sentinel.record("net.fetch", f"{host}:443{path}", "refused", ref=decision.id)
            return decision.reason or "Not allowed"
        return ""


# --- the proxy ------------------------------------------------------------------------------------

Connector = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


class AppProxy:
    """One proxy for every app room. Rooms come in through ``open(who)``, in this process: the proxy knows for
    certain which room asked, and no client on this machine can reach it over TCP."""

    def __init__(self, policy: AppPolicy, ca: AppCA, *, connect: Connector = connect_public, upstream: ssl.SSLContext | None = None) -> None:
        self.policy = policy
        self.ca = ca
        self._connect = connect
        self._upstream = upstream or ssl.create_default_context()
        self._tasks: set[asyncio.Task] = set()

    async def open(self, who: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        loop = asyncio.get_running_loop()
        ours, theirs = socket.socketpair()
        try:
            reader = asyncio.StreamReader(limit=CHUNK)

            def serve(client: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                task = asyncio.ensure_future(self._serve(client, writer, who))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

            protocol = asyncio.StreamReaderProtocol(reader, serve)  # a "server" side, so TLS can start as the server
            await loop.connect_accepted_socket(lambda: protocol, sock=ours)
            return await asyncio.open_connection(sock=theirs)
        except BaseException:
            ours.close()
            theirs.close()
            raise

    async def stop(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _serve(self, client: asyncio.StreamReader, writer: asyncio.StreamWriter, who: str) -> None:
        lease = self.policy.leases.get(who)
        upstream: asyncio.StreamWriter | None = None
        host, method, path, sent, got, status, why = "?", "?", "", 0, 0, 0, ""
        try:
            try:
                async with asyncio.timeout(HEAD_SECONDS):
                    line, _ = await _read_head(client)
                verb, target, _ = line.split(" ")
                if lease is None:
                    raise _Refused(403, "No run or call of this app is going on")
                if verb != "CONNECT":
                    raise _Refused(403, "Apps reach their hosts over https only")
                host, port = _target(target)
                host = host.lower().rstrip(".")
                if _STAND_IN.search(target):
                    self._leak(lease, host)
                    raise _Refused(403, "Its key can't go there")
                if port != 443 or private_name(host) or host not in lease.hosts:
                    raise _Refused(403, f"{host} isn't a host this app lists" if host not in lease.hosts else "https on 443 only")
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
                await writer.start_tls(self.ca.context_for(host))
                async with asyncio.timeout(HEAD_SECONDS):
                    line, headers = await _read_head(client)
                method, address, version = line.split(" ")
                if not method.isalpha() or not method.isupper() or version not in ("HTTP/1.1", "HTTP/1.0") or not address.startswith("/"):
                    raise _Refused(400, "Bad request")
                path = address.split("?", 1)[0]
                body = await self._body(client, headers, lease)
                if why := self._stand_in_problem(lease, host, address, headers, body):
                    self._leak(lease, host)
                    raise _Refused(403, why)
                if why := await self.policy.decide(lease, host, method, path):
                    raise _Refused(403, why)
                lease.requests += 1
                lease.out += len(body) + len(address) + sum(len(name) + len(value) + 4 for name, value in headers)
                if lease.out > lease.most_out:
                    lease.failed = lease.failed or "Sent out more than one run may"
                    raise _Refused(403, "Sent out more than one run may")
                headers, secret = self._swapped(lease, host, headers)
                sent = len(body)
                remote, upstream = await self._open_upstream(host)
                if lease.ended or self.policy.leases.get(who) is not lease:  # the call ended while it connected
                    raise _Refused(403, "That run or call is over")
                request = [f"{method} {address} HTTP/1.1", f"Host: {host}", "Accept-Encoding: identity",
                           *(f"{name}: {value}" for name, value in headers if name.lower() not in HOP | {"accept-encoding"}),
                           *([f"Content-Length: {len(body)}"] if body or method not in READS else []), "Connection: close"]  # fmt: skip
                upstream.write(("\r\n".join(request) + "\r\n\r\n").encode("latin-1") + body)
                await upstream.drain()
                status, got = await self._answer(remote, writer, secret, method)
            except (TimeoutError, ValueError, asyncio.IncompleteReadError, ssl.SSLError) as error:
                raise _Refused(400, "Bad request") from error
        except _Refused as refused:
            status, why = refused.status, refused.reason
            with contextlib.suppress(OSError, RuntimeError):
                data = refused.reason.encode("ascii", "replace") + b"\n"
                writer.write(f"HTTP/1.1 {refused.status} {refused.reason}\r\nContent-Type: text/plain\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode("ascii", "replace") + data)
                await writer.drain()
        except (OSError, ConnectionError, RuntimeError):
            status, why = status or 502, why or "No connection"
        finally:
            if lease is not None and host != "?":
                entry = Line(host, method, path, status, sent, got, why)
                lease.lines.append(entry)
                log.info("app %s %s%s %s %s %s %d %d%s", lease.install_id, lease.part, f" {lease.call.name}" if lease.call else "", method, host, path, status, got, f" ({why})" if why else "")
            with contextlib.suppress(Exception):
                writer.close()
            if upstream is not None:
                with contextlib.suppress(Exception):
                    upstream.close()

    async def _body(self, client: asyncio.StreamReader, headers: list[tuple[str, str]], lease: Lease) -> bytes:
        lengths = [value for name, value in headers if name.lower() == "content-length"]
        coding = [value.lower() for name, value in headers if name.lower() == "transfer-encoding"]
        room = max(0, lease.most_out - lease.out)
        if coding:
            if coding != ["chunked"] or lengths:
                raise _Refused(400, "Bad request")
            data = bytearray()
            while True:
                async with asyncio.timeout(IDLE_SECONDS):
                    size = int((await client.readuntil(b"\r\n")).split(b";", 1)[0].strip(), 16)
                if size == 0:
                    while (await client.readuntil(b"\r\n")) != b"\r\n":
                        pass
                    return bytes(data)
                if len(data) + size > room:
                    lease.failed = lease.failed or "Sent out more than one run may"
                    raise _Refused(413, "Sent out more than one run may")
                data += await client.readexactly(size)
                await client.readexactly(2)
        if not lengths:
            return b""
        if len(set(lengths)) != 1 or not lengths[0].isdigit():
            raise _Refused(400, "Bad request")
        size = int(lengths[0])
        if size > room:
            lease.failed = lease.failed or "Sent out more than one run may"
            raise _Refused(413, "Sent out more than one run may")
        async with asyncio.timeout(IDLE_SECONDS):
            return await client.readexactly(size)

    @staticmethod
    def _stand_in_problem(lease: Lease, host: str, address: str, headers: list[tuple[str, str]], body: bytes) -> str:
        """A stand-in anywhere but its own header on its own host."""
        mine = lease.stand_ins
        if any(token in mine for token in _STAND_IN.findall(address)) or any(token in mine for token in _STAND_IN.findall(body.decode("latin-1"))):
            return "Its key can't go there"
        for name, value in headers:
            for token in _STAND_IN.findall(value):
                if token not in mine:
                    continue
                account = mine[token]
                header, _ = lease.inject.get(account, ("", ""))
                if lease.bound.get(host) != account or name.lower() != header.lower():
                    return "Its key can't go there"
        return ""

    @staticmethod
    def _swapped(lease: Lease, host: str, headers: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], str]:
        """The headers with the bound account's stand-in replaced by its real token, and that token ("" if none)."""
        account = lease.bound.get(host)
        if not account:
            return headers, ""
        header, _ = lease.inject.get(account, ("", ""))
        out = []
        secret = ""
        for name, value in headers:
            if name.lower() == header.lower() and _STAND_IN.search(value):
                real = lease.token(account)
                if not real:
                    raise _Refused(401, "The account needs signing in again")
                value = _STAND_IN.sub(lambda found, real=real: real if lease.stand_ins.get(found.group()) == account else found.group(), value)
                secret = real
            out.append((name, value))
        return out, secret

    def _leak(self, lease: Lease, host: str) -> None:
        lease.failed = "It tried to send its key somewhere else"
        try:
            lease.on_leak(host)
        except Exception:  # the refusal stands whatever the pause does
            log.exception("pausing %s failed", lease.install_id)

    async def _open_upstream(self, host: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            async with asyncio.timeout(HEAD_SECONDS):
                reader, writer = await self._connect(host, 443)
                await writer.start_tls(self._upstream, server_hostname=host)
        except (OSError, TimeoutError, ssl.SSLError) as error:
            raise _Refused(502, "No connection") from error
        return reader, writer

    @staticmethod
    async def _answer(remote: asyncio.StreamReader, writer: asyncio.StreamWriter, secret: str = "", method: str = "GET") -> tuple[int, int]:
        """The site's answer, read whole (up to ``MOST_ANSWER``), then handed back into the room. An answer that holds
        the real token (a service that echoes it) never reaches the room. Returns its status and size."""
        async with asyncio.timeout(IDLE_SECONDS):
            status_line, reply = await _read_head(remote)
        parts = status_line.split(" ", 2)
        status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 502
        body = bytearray()
        while len(body) <= MOST_ANSWER:
            async with asyncio.timeout(IDLE_SECONDS):
                data = await remote.read(CHUNK)
            if not data:
                break
            body += data
        del body[MOST_ANSWER:]
        kept = [f"{name}: {value}" for name, value in reply if name.lower() not in ("connection", "keep-alive", "proxy-connection")]
        forwarded = "\r\n".join([status_line, *kept]).encode("latin-1")  # what the service sent: the proxy's own line is left out
        key = secret.encode()
        # Everything the room would get: the head, the raw body with its chunk sizes, extensions and trailers (and any
        # bytes after a HEAD answer), and the body as the app reads it, joined across chunks.
        if secret and (key in forwarded or key in body or key in _payload(body, reply, method)):
            raise _Refused(502, "The service sent its key back, so June kept its answer")
        head = forwarded + b"\r\nConnection: close\r\n\r\n"
        writer.write(head + bytes(body))
        await writer.drain()
        return status, len(body)

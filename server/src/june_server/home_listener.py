"""The listener on home Wi-Fi (issue 475, contract: Home Wi-Fi).

With ``[server] home_wifi`` the server answers two ways, in one process:

- **On the network:** ``https`` only, with the server's own key (``home_tls``), on the machine's Wi-Fi addresses.
  TLS 1.3, or TLS 1.2 with forward-secret suites only. It serves the app's API only: no web pairing, no ``/web/…``
  routes and no web client. Forwarding headers are never read there.
- **On this machine:** plain ``http`` on ``127.0.0.1``, for ``june`` itself, as before.

What took a connection is marked in its scope (``HOME``), so ``came_privately`` decides from the listener, never from
a header. The https listener binds the Wi-Fi addresses one by one (not the wildcard), so the loopback listener can
keep the same port; when the addresses change, the certificate is made again and the listener moves with them.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import shutil
import socket
import ssl
import subprocess

import uvicorn

from . import home_tls

log = logging.getLogger("june_home")

HOME = "june_home"  # set in the scope of every request the home listener took
CIPHERS = "ECDHE+AESGCM:ECDHE+CHACHA20"  # TLS 1.2: forward-secret suites only (TLS 1.3's are all forward secret)
LOOK_EVERY = 60.0  # seconds between looks at the Wi-Fi addresses
_PROBE = ("203.0.113.7", 9)  # a documentation address: connecting a UDP socket sends nothing, it only picks the route
BROWSER_PAGE = (
    "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width, "
    "initial-scale=1\"><title>June</title></head><body><p>Use the June app at home, or Tailscale for a browser.</p></body></html>"
)
REFUSED = "Use the June app at home, or Tailscale for a browser"


def wifi_addresses() -> list[str]:
    """The addresses a phone on the home network reaches this machine at: the one each address family routes out of.
    Never loopback, link-local or a Tailscale address."""
    found = []
    for family, probe in ((socket.AF_INET, _PROBE[0]), (socket.AF_INET6, str(ipaddress.IPv6Address(0x20010DB8 << 96 | 7)))):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as udp:
                udp.connect((probe, _PROBE[1]))
                address = ipaddress.ip_address(udp.getsockname()[0])
        except OSError:
            continue
        if not (address.is_loopback or address.is_link_local or address.is_unspecified or _tailscale(address)):
            found.append(str(address))
    return found


def _tailscale(address) -> bool:
    from .routes.proposals import TAILSCALE  # late: that module imports the whole app

    return any(address in network for network in TAILSCALE)


def context(home: home_tls.HomeKey) -> ssl.SSLContext:
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.set_ciphers(CIPHERS)
    tls.load_cert_chain(home.cert_file, home.key_file)
    return tls


class HomeOnly:
    """The app on the home listener: marks the scope, and refuses what a browser would use."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, HOME: True}
            path = scope.get("path", "")
            if scope["type"] == "http" and (path in ("/web", "/pair", "/pair/") or path.startswith("/web/")):
                await _answer(send, 403, BROWSER_PAGE.encode(), b"text/html; charset=utf-8")
                return
            if path == "/v1/web" or path.startswith("/v1/web/"):
                if scope["type"] == "http":
                    body = json.dumps({"error": {"code": "forbidden", "message": REFUSED}}).encode()
                    await _answer(send, 403, body, b"application/json")
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


async def _answer(send, status: int, body: bytes, kind: bytes) -> None:
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", kind), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def announcer(name: str, addresses: list[str], port: int, which=shutil.which) -> list[str] | None:
    """The command that answers for the neutral name on the network (multicast DNS), with the system's own tool:
    ``dns-sd`` on a Mac, ``avahi-publish`` on Linux. None when neither is there (``june doctor`` says so). It names the
    neutral name only, never the machine's own."""
    first = next((a for a in addresses if ":" not in a), addresses[0] if addresses else None)
    if first is None:
        return None
    host = f"{name}.local"
    if program := which("dns-sd"):
        return [program, "-P", "June", "_june._tcp", "local", str(port), host, first]
    if program := which("avahi-publish"):
        return [program, "-a", "-R", host, first]
    return None


class Announcer:
    """Keeps the system's tool answering for the name while the listener is on those addresses."""

    def __init__(self, command: list[str] | None, start=subprocess.Popen) -> None:
        self.process = None
        if command is None:
            log.warning("Home Wi-Fi: no dns-sd or avahi-publish here, so phones can't find June by its name")
            return
        try:
            self.process = start(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as problem:
            log.warning("Home Wi-Fi: couldn't announce the name: %s", type(problem).__name__)

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is not None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()


def on_home_listener(scope_or_request) -> bool:
    scope = getattr(scope_or_request, "scope", scope_or_request)
    return bool(scope.get(HOME))


def bind(address: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    sock.bind((address, port))
    sock.set_inheritable(True)
    return sock


class Listeners:
    """The loopback ``http`` server and the home ``https`` one, started and stopped together."""

    def __init__(self, app, data_dir, port: int, log_config: dict, server_class, on_exit, addresses=wifi_addresses, announce=None) -> None:
        self.app, self.data_dir, self.port, self.log_config = app, data_dir, port, log_config
        self.server_class, self.on_exit, self.addresses = server_class, on_exit, addresses
        self.announce = announce or (lambda name, wanted: Announcer(announcer(name, wanted, port)))
        self.loopback = None
        self.pinned = None
        self.stopping = False
        self._stopped: asyncio.Event | None = None

    def _home_server(self, wanted: list[str]):
        home = home_tls.ensure(self.data_dir, wanted)
        config = uvicorn.Config(
            HomeOnly(self.app), lifespan="off", proxy_headers=False, server_header=False, log_config=self.log_config,
            ssl_certfile=str(home.cert_file), ssl_keyfile=str(home.key_file), ssl_ciphers=CIPHERS, timeout_graceful_shutdown=5,
        )
        server = self.server_class(config, on_exit=self.stop)
        sockets = []
        for address in wanted:
            try:
                sockets.append(bind(address, self.port))
            except OSError as problem:
                log.warning("Couldn't listen on a Wi-Fi address: %s", type(problem).__name__)
        return server, sockets, home

    def stop(self) -> None:
        if self.stopping:
            return
        self.stopping = True
        if self._stopped is not None:
            self._stopped.set()
        self.on_exit()
        for server in (self.loopback, self.pinned):
            if server is not None:
                server.should_exit = True

    async def serve(self) -> None:
        self._stopped = asyncio.Event()
        local_config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_config=self.log_config, timeout_graceful_shutdown=5)
        self.loopback = self.server_class(local_config, on_exit=self.stop)
        local = asyncio.create_task(self.loopback.serve())
        wanted = self.addresses()
        try:
            while not self.stopping and not local.done():
                self.pinned, sockets, home = self._home_server(wanted)
                log.info("Home Wi-Fi: https on %d address(es) as %s, key %s", len(sockets), home.host, home_tls.fingerprint(home.pin))
                served = asyncio.create_task(self.pinned.serve(sockets=sockets)) if sockets else None
                named = self.announce(home.name, wanted) if sockets else None
                while not self.stopping and not local.done():
                    try:
                        await asyncio.wait_for(self._stopped.wait(), LOOK_EVERY)
                    except TimeoutError:
                        pass
                    if self.stopping:
                        break
                    now = self.addresses()
                    if now != wanted:
                        log.info("Home Wi-Fi: the addresses changed, so the https listener moves with them")
                        wanted = now
                        break
                if named is not None:
                    named.stop()
                if served is not None:
                    self.pinned.should_exit = True
                    await served
                for sock in sockets:
                    sock.close()
        finally:
            self.stop()
            await local

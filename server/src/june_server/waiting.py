"""A device that waits for its owner's OK opens nothing but its own status (contract, Waiting for approval).

While a phone that signs is paired, a new device of any kind is *waiting*: its token is issued, and the owner's approval
switches it on. Until then every route, stream and socket turns it away with ``403 not_approved``, and so does the token
of a device that was turned down or ran out of time. This is the one place that decides that. It stands in front of the
whole app (``Waiting``, a middleware), so a route added later is turned away by default, and it is the second line in
``deps.require_device`` for the routes behind it.

What a waiting device may do is the short list below. What needs no device at all (the health check, the web client's own
files, the sign-in pages for outside apps, pairing itself) answers the same to anyone, so it is in ``PUBLIC``: a
browser's cookie goes with every request it makes, the web client's files among them. A route on neither list is
refused. ``tests/test_device_waits.py`` walks every route, stream and socket the app has and checks each against these
lists, so a route can't be added without saying which it is.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from . import signing
from .deps_token import bearer_token
from .errors import ApiError, error_body
from .web import access as web

STATUS = ("GET", "/v1/pair")  # a device's own status: the one thing a device that was turned down may still ask
# A device that waits may also remove itself (``DELETE /pair``: it only takes power away), send the keys it paired with
# (``PUT /devices/keys``: nothing changes), and a browser makes its passkey (``POST /web/passkey``) before its request can be made.
WAITING_MAY = frozenset({STATUS, ("DELETE", "/v1/pair"), ("PUT", "/v1/devices/keys"), ("POST", "/v1/web/passkey/options"), ("POST", "/v1/web/passkey")})
ENDED_MAY = frozenset({STATUS})

# Routes that need no device and answer the same to anyone (``*``: any method). ``PUBLIC_UNDER`` is for a whole folder.
PUBLIC = frozenset({
    ("GET", "/healthz"), ("GET", "/pair"), ("GET", "/web"), ("GET", "/openapi.json"), ("GET", "/docs"), ("GET", "/redoc"),
    ("POST", "/v1/pair"),  # pairing: the pairing code is its proof
    ("POST", "/v1/web/session/options"),  # a sign-in challenge: nothing about anyone in it
    ("POST", "/v1/web/session"),  # signing in with a passkey; ``routes/web.py`` turns a device that waits away itself
    ("GET", "/connectors/callback"), ("*", "/connect/mail"),
})
PUBLIC_UNDER = (("GET", "/web/"), ("GET", "/docs/"), ("*", "/oauth/"), ("*", "/.well-known/"))


def public(method: str, path: str) -> bool:
    """Whether this route needs no device, so a device that waits may call it like anyone."""
    if (method, path) in PUBLIC or ("*", path) in PUBLIC:
        return True
    return any(path.startswith(under) and (kind in ("*", method)) for kind, under in PUBLIC_UNDER)


def route_path(scope: Scope) -> str:
    """The path as the routes see it: without the prefix the app is served under (``root_path``)."""
    path, root = scope.get("path", ""), scope.get("root_path", "")
    if root and path.startswith(root) and (len(path) == len(root) or path[len(root)] == "/"):
        return path[len(root):] or "/"
    return path


def standing_of(connection: HTTPConnection) -> str | None:
    """``"waiting"``, ``"ended"`` (turned down or ran out of time) or None, for the device that makes this request: by its
    token, else by a browser's cookie. A token is judged alone; the cookie counts only when there is none."""
    devices = connection.app.state.devices
    token = bearer_token(connection.headers.get("authorization"))
    if token:
        return devices.standing(token)
    value = web.cookie(connection)
    if not value:
        return None
    device = web.web_device(connection)
    if device is not None:
        return devices.standing_of(device)
    return "ended" if devices.ended(value) is not None else None


def refusal(connection: HTTPConnection, method: str, path: str) -> ApiError | None:
    """The answer for a request that must be turned away, or None when it may go on. The one decision."""
    standing = standing_of(connection)
    if standing is None or public(method, path):
        return None
    if (method, path) in (WAITING_MAY if standing == "waiting" else ENDED_MAY):
        return None
    return ApiError(403, "not_approved", signing.WAITING if standing == "waiting" else signing.NOT_APPROVED)


class Waiting:
    """In front of the whole app: a device that waits (or was turned down) is refused everything but what the lists above
    allow, whatever route, stream or socket it asks for."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET") if scope["type"] == "http" else "WEBSOCKET"
        problem = refusal(HTTPConnection(scope), method, route_path(scope))
        if problem is None:
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await WebSocketClose(code=1008, reason=problem.message)(scope, receive, send)
        else:
            await JSONResponse(error_body(problem.code, problem.message), status_code=problem.status)(scope, receive, send)


PROXY_HEADERS = (
    "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded", "x-real-ip", "cf-connecting-ip", "true-client-ip", "via",
    "tailscale-user-login", "tailscale-funnel-request",
)  # a proxy in front of June (a tunnel, Tailscale's own) says so in one of these
NOT_PUBLIC = (".ts.net", ".local", ".lan", ".home", ".internal", ".localhost")  # names that only the owner's own networks answer to


def _address(text: str | None):
    """An IP address from a header or a socket, or None (a name, nothing, or text that isn't one)."""
    try:
        found = ipaddress.ip_address((text or "").strip().strip("[]"))
    except ValueError:
        return None
    return found.ipv4_mapped if found.version == 6 and found.ipv4_mapped else found


def forwarded_address(headers) -> object | None:
    """The address a proxy in front of June says the request came from (the first it names), or None."""
    for name in ("cf-connecting-ip", "true-client-ip", "x-real-ip"):
        if (found := _address(headers.get(name))) is not None:
            return found
    if (found := _address((headers.get("x-forwarded-for") or "").split(",")[0])) is not None:
        return found
    standard = re.search(r'for="?\[?([0-9a-fA-F:.]+)', headers.get("forwarded") or "")
    return _address(standard.group(1)) if standard else None


def public_hosts(settings) -> frozenset[str]:
    """The names of the server's public address, as the owner set them: ``connect_url`` is a tunnel for the Claude app, public by
    what it is; ``public_url`` is the phone's address, public unless it is a Tailscale name or one of the owner's own networks."""
    names = set()
    for url, always in ((settings.server.connect_url, True), (settings.server.public_url, False)):
        name = (urlsplit(url).hostname or "").lower() if (url or "").strip() else ""
        if not name:
            continue
        own = name == "localhost" or name.endswith(NOT_PUBLIC) or ((address := _address(name)) is not None and not address.is_global)
        if always or not own:
            names.add(name)
    return frozenset(names)


def reached_by(scheme: str, client: str | None, headers, public: frozenset[str] | set[str] = frozenset()) -> str:
    """How a device reached June, in words for the owner, from the connection itself: ``this machine``, ``Tailscale``, ``home
    Wi-Fi``, ``https`` (an address that isn't public, over https) or ``the internet``. The last is for a request that came in
    through the server's public address (a tunnel, or a proxy on this machine that forwards an outside address), whatever the
    scheme, and for one whose way in the server can't tell: the line that tells the owner that anyone, anywhere, may be behind it."""
    from .routes.proposals import TAILSCALE  # late: the routes import this module; the address ranges are kept in one place

    outside = forwarded_address(headers)
    name = (headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
    if (outside is not None and outside.is_global) or name in public or "tailscale-funnel-request" in headers:
        return "the internet"
    address = outside if outside is not None else _address(client)
    proxied = outside is not None or any(header in headers for header in PROXY_HEADERS)
    if address is None:
        return "this machine" if client is None and not proxied else "the internet"  # a local socket; else it can't tell
    if any(address in network for network in TAILSCALE):
        return "Tailscale"
    if address.is_loopback:
        if not proxied:
            return "this machine"
        # A proxy on this machine that names no outside address: Tailscale's own says so, any other we can't read.
        return "Tailscale" if "tailscale-user-login" in headers or name.endswith(".ts.net") else "the internet"
    if address.is_global:
        return "the internet"
    return "https" if scheme in ("https", "wss") else "home Wi-Fi"

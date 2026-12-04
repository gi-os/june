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

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from . import signing
from .deps_token import bearer_token
from .errors import ApiError, error_body
from .web import access as web

STATUS = ("GET", "/v1/pair")  # a device's own status: the one thing a device that was turned down may still ask
# A device that waits may also send the keys it paired with (``PUT /devices/keys``: nothing changes), and a browser makes
# its passkey (``POST /web/passkey``) before its request can be made.
WAITING_MAY = frozenset({STATUS, ("PUT", "/v1/devices/keys"), ("POST", "/v1/web/passkey/options"), ("POST", "/v1/web/passkey")})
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


def reached_by(scheme: str, host: str | None) -> str:
    """How a device reached June, in words for the owner, from the connection itself: ``this machine``, ``Tailscale``,
    ``https`` (an address with a certificate: a tunnel or the owner's own domain), ``home Wi-Fi`` (a private address on
    the local network), or ``the internet`` (an address from outside, over plain http)."""
    from .routes.proposals import TAILSCALE  # late: the routes import this module; the address ranges are kept in one place

    if host is None:
        return "this machine"  # a local socket
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "home Wi-Fi"
    secure = scheme in ("https", "wss")
    if address.is_loopback and not secure:
        return "this machine"
    if any(address in network for network in TAILSCALE):
        return "Tailscale"
    if secure:
        return "https"
    return "the internet" if address.is_global else "home Wi-Fi"


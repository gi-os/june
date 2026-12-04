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
)  # a proxy in front of June (a tunnel, Tailscale's own) puts one of these on a request; so can any device
NOT_PUBLIC = (".ts.net", ".local", ".lan", ".home", ".internal", ".localhost")  # names that only the owner's own networks answer to
INTERNET = "the internet"


def _address(text: str | None):
    """An IP address from a socket or a header (with its port, in brackets for IPv6, or quoted, as ``Forwarded`` has it), or None
    for a name, nothing, or text that isn't one."""
    text = (text or "").strip().strip('"')
    if text.startswith("["):
        text = text[1:].split("]", 1)[0]
    elif text.count(":") == 1:
        text = text.split(":", 1)[0]
    try:
        found = ipaddress.ip_address(text)
    except ValueError:
        return None
    return found.ipv4_mapped if found.version == 6 and found.ipv4_mapped else found


def seen_by_the_proxy(headers):
    """The address the nearest proxy says it saw: the LAST entry of ``X-Forwarded-For`` and the last ``for=`` of ``Forwarded``.
    Each proxy adds the address it saw at the end of the list, so what stands before is what the client, or a proxy further out,
    wrote, and proves nothing. None when there is no such entry, it isn't an address, or the two headers disagree."""
    found = []
    entries = [part for part in (headers.get("x-forwarded-for") or "").split(",") if part.strip()]
    if entries:
        found.append(_address(entries[-1]))
    elements = [part for part in (headers.get("forwarded") or "").split(",") if part.strip()]
    if elements:
        pairs = (pair.strip().partition("=") for pair in elements[-1].split(";"))
        found.append(next((_address(value) for key, _, value in pairs if key.strip().lower() == "for"), None))
    return found[0] if found and found[0] is not None and all(item == found[0] for item in found) else None


def _url_host(url: str | None) -> str:
    return (urlsplit(url).hostname or "").lower() if (url or "").strip() else ""


def public_hosts(settings) -> frozenset[str]:
    """The names of the server's public address, as the owner set them: ``connect_url`` is a tunnel for the Claude app, public by
    what it is; ``public_url`` is the phone's address, public unless it is a Tailscale name or one of the owner's own networks."""
    names = set()
    for url, always in ((settings.server.connect_url, True), (settings.server.public_url, False)):
        name = _url_host(url)
        if not name:
            continue
        own = name == "localhost" or name.endswith(NOT_PUBLIC) or ((address := _address(name)) is not None and not address.is_global)
        if always or not own:
            names.add(name)
    return frozenset(names)


def tailnet_names(settings) -> frozenset[str]:
    """The server's own name on a tailnet, as the owner set it: the host of ``public_url`` when it is a Tailscale name, which is what
    ``tailscale serve`` answers to. A proxy on this machine is believed to speak for a tailnet only under this name."""
    name = _url_host(settings.server.public_url)
    return frozenset({name}) if name.endswith(".ts.net") else frozenset()


def reached_by(
    scheme: str, peer: str | None, headers, public: frozenset[str] | set[str] = frozenset(), tailnet: frozenset[str] | set[str] = frozenset(),
) -> str:
    """How a device reached June, in words for the owner: ``this machine``, ``Tailscale``, ``home Wi-Fi``, ``https`` (an address
    that isn't public, over https) or ``the internet``. This line on the card is the one meant to warn, and the device asking to be
    let in is the one party with a reason to lie in it, so the answer comes from how the connection arrived and never from what a
    device says about itself:

    - the address on the socket (``peer``), and the scheme as the server sees it;
    - when the socket's other end is this machine (a proxy), the LAST address that proxy passed on, which is the one it saw;
    - the server's own configuration: ``public`` (its public names) and ``tailnet`` (its own name on a tailnet).

    A header, or a name in ``Host``, can only make the answer ``the internet``. Anything that came through a proxy, and can't be
    placed, is ``the internet``: wrongly alarming is the mistake that costs nothing. The one thing a proxy's word buys is
    ``Tailscale``, for an address of a tailnet's range that arrived under the server's own tailnet name."""
    from .routes.proposals import TAILSCALE  # late: the routes import this module; the address ranges are kept in one place

    host = (headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
    if host in public or "tailscale-funnel-request" in headers:
        return INTERNET  # asked for by its public name, or Funnel's own mark: a device can only be more suspect for sending these
    address = _address(peer)
    proxied = any(header in headers for header in PROXY_HEADERS)
    if address is None:  # a socket the server can't read (a test client, say): local only when nothing shows or says otherwise
        return "this machine" if peer is None and not proxied and not public else INTERNET
    if address.is_loopback:
        if not proxied:
            # A local client. With a public address set it might also be a tunnel that carries the whole port and tells nothing.
            return INTERNET if public else "this machine"
        address = seen_by_the_proxy(headers)
        if address is None or address.is_loopback:
            return INTERNET
    in_a_tailnet = any(address in network for network in TAILSCALE)
    if proxied:
        return "Tailscale" if in_a_tailnet and host in tailnet else INTERNET
    if in_a_tailnet:
        return "Tailscale"
    if address.is_global:
        return INTERNET
    return "https" if scheme in ("https", "wss") else "home Wi-Fi"

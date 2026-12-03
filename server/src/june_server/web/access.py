"""Who a browser is, and where it must be (contract 0.11, Web client, The session).

- **The web client's origin.** Passkeys are bound to a site, so the server must know the address the browser
  uses: the scheme, host and port of ``[server] public_url`` (an ``https`` address the browser trusts, such as the
  tailnet's own). Without one, only ``localhost`` on this machine works, which a browser counts as secure. The rp id
  is that host.
- **The cookie.** ``__Host-june``: ``Secure``, ``HttpOnly``, ``SameSite=Strict``, ``Path=/``. A browser holds no
  bearer token.
- **Requests from other sites.** Every request with the cookie that isn't a ``GET`` must carry ``X-June: 1`` and the
  web client's own ``Origin``, else ``403 forbidden``. The server sends no CORS headers, so no other site can read
  an answer either.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import Response

from ..errors import ApiError
from .sessions import COOKIE, LIFETIME

NEEDS_HTTPS = "The web client needs June's https address. Set public_url on the server, or open it at localhost there."
OTHER_SITE = "This request must come from June's web client."


@dataclass(frozen=True)
class Place:
    """Where the web client lives: its origin (``https://june.example``) and its rp id (``june.example``)."""

    origin: str
    rp_id: str


def place(connection: HTTPConnection) -> Place | None:
    """The web client's origin and rp id, or None when this server can't serve one to this request."""
    settings = getattr(connection.app.state, "settings", None)
    public = (settings.server.public_url.strip() if settings else "")
    if public:
        parts = urlsplit(public)
        if parts.scheme != "https" or not parts.hostname:
            return None  # passkeys need https
        try:
            port = parts.port
        except ValueError:
            return None
        host = parts.hostname.lower()
        return Place(f"https://{host}" + (f":{port}" if port and port != 443 else ""), host)
    # No https address: only localhost, from this machine. A browser counts http://localhost as secure.
    host = (connection.url.hostname or "").lower()
    if host != "localhost" and not host.endswith(".localhost"):
        return None
    try:
        if not ipaddress.ip_address(connection.client.host if connection.client else "").is_loopback:
            return None
    except ValueError:
        return None
    scheme = {"ws": "http", "wss": "https"}.get(connection.url.scheme, connection.url.scheme)
    port = connection.url.port
    return Place(f"{scheme}://{host}" + (f":{port}" if port else ""), host)


def needs_place(connection: HTTPConnection) -> Place:
    found = place(connection)
    if found is None:
        raise ApiError(403, "forbidden", NEEDS_HTTPS)
    return found


def from_the_client(connection: HTTPConnection) -> bool:
    """Whether a request carries ``X-June: 1`` and the web client's own ``Origin``."""
    found = place(connection)
    return (
        found is not None
        and connection.headers.get("x-june") == "1"
        and connection.headers.get("origin") == found.origin
    )


def from_the_client_socket(connection: HTTPConnection) -> bool:
    """A WebSocket handshake from the web client's own page: its ``Origin``. (A browser can't add ``X-June`` to one.)"""
    found = place(connection)
    return found is not None and connection.headers.get("origin") == found.origin


def same_site(connection: HTTPConnection, method: str | None = None) -> None:
    """``403 forbidden`` for a request that isn't a ``GET`` and didn't come from the web client itself."""
    if (method or getattr(connection, "method", "GET")) in ("GET", "HEAD"):
        return
    if not from_the_client(connection):
        raise ApiError(403, "forbidden", OTHER_SITE)


def cookie(connection: HTTPConnection) -> str | None:
    return (getattr(connection, "cookies", None) or {}).get(COOKIE) or None


def web_device(connection: HTTPConnection) -> dict | None:
    """The browser this cookie signs in, as ``Devices.record`` gives it, or None. Looked up on every request, so a
    device unpaired anywhere (another device, ``june devices revoke``) is signed out at once."""
    value = cookie(connection)
    if not value:
        return None
    cached = getattr(connection.state, "web_device", False)
    if cached is not False:
        return cached
    found = None
    sessions = getattr(connection.app.state, "web_sessions", None)
    if sessions is not None:
        device_id = sessions.device_of(value)
        if device_id:
            devices = connection.app.state.devices
            found = devices.by_id(device_id)
            if found is None or found.get("client") != "web":
                sessions.end_device(device_id)
                found = None
            else:
                devices.seen_id(device_id)
    connection.state.web_device = found
    return found


def signed_in(connection: HTTPConnection) -> dict:
    """The browser making this request, checked as the session rules say: ``401`` without a sign-in, ``403`` from
    another site."""
    device = web_device(connection)
    if device is None:
        raise ApiError(401, "unauthorized", "Sign in again")
    same_site(connection)
    return device


def set_cookie(response: Response, value: str) -> None:
    response.set_cookie(COOKIE, value, max_age=LIFETIME, path="/", secure=True, httponly=True, samesite="strict")


def clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")


# --- approving with a passkey ---------------------------------------------------------------------


@dataclass(frozen=True)
class Passkeys:
    """What checking a passkey answer needs from the request: where the client lives, and what to do when a
    passkey looks copied."""

    origin: str
    rp_id: str
    copied: Callable[[dict], None]


def passkeys_for(connection: HTTPConnection) -> Passkeys | None:
    found = place(connection)
    if found is None:
        return None
    return Passkeys(found.origin, found.rp_id, lambda device: copied(connection.app, device))


def copied(app, device: dict) -> None:
    """A passkey's sign count went backwards: stop that browser approving, and say so on Today."""
    from .. import clock
    from ..models import Action, Card

    stopped = app.state.devices.stop_passkey(device["id"])
    sessions = getattr(app.state, "web_sessions", None)
    if sessions is not None:
        sessions.end_device(device["id"])
    june = getattr(app.state, "june", None)
    if stopped is None or june is None:
        return
    name = device.get("device_name") or "A browser"
    june.today.put(Card(
        id=f"card_passkey_{device['id']}",
        kind="other",
        tag="Devices",
        pebble="clay",
        title=f"{name} can't approve any more",
        body=(
            "Its passkey answered with an old count, so it may have been copied. June stopped it approving and "
            "signed it out. If you didn't expect this, unpair it and pair it again."
        ),
        actions=[Action(id="act_devices", label="Devices", kind="link", target="june://devices")],
        sources=[],
        created_at=clock.now(),
    ))

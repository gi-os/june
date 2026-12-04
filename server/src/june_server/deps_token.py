"""Whether the device behind a connection is still paired. Apart from ``deps`` so ``streams`` can use it."""

from __future__ import annotations

import contextlib

from starlette.requests import HTTPConnection

from .web import access as web


def bearer_token(header: str | None) -> str | None:
    scheme, _, token = (header or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def still_here(connection: HTTPConnection, *, apps_only: bool = False) -> bool:
    """The device that opened this connection is still paired, and may be sent things: one that waits for its owner's OK is
    paired and opens nothing, so it is not here. Looked at again now (a browser's cookie is not remembered from when the
    connection began). ``apps_only``: an ``app`` device, as the sockets need."""
    devices = connection.app.state.devices
    token = bearer_token(connection.headers.get("authorization"))
    if token:
        return devices.knows(token) and devices.standing(token) is None and (not apps_only or devices.scope_of(token) == "app")
    if web.cookie(connection):
        with contextlib.suppress(AttributeError, KeyError):  # nothing looked at this connection yet: nothing to forget
            del connection.state.web_device
        found = web.web_device(connection)
        return found is not None and devices.standing_of(found) is None and (not apps_only or found.get("scope") == "app")
    return False

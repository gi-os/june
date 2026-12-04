"""What the routes share: the in-memory state, settings, and the device check.

A device proves itself with its bearer token, or, for a browser (the web client, contract 0.11), with its session
cookie. A request with a token is judged by the token alone; the cookie counts only when there is none.
"""

from __future__ import annotations

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param
from starlette.requests import HTTPConnection

from . import signing, waiting
from .config import Settings
from .deps_token import bearer_token  # noqa: F401 - routes import it from here
from .errors import ApiError
from .state import State
from .web import access as web

_bearer = HTTPBearer(auto_error=False, description="Device token from POST /v1/pair")

# Every JSON route leaves optional fields out when they have no value.
OUT = {"response_model_exclude_none": True}

# How the OpenAPI page describes a stream.
SSE = {200: {"description": "Server-Sent Events", "content": {"text/event-stream": {}}}}


def get_state(request: Request) -> State:
    return request.app.state.june


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def token_is_known(connection: HTTPConnection, token: str | None) -> bool:
    """For the sockets (``/call``, ``/browser/live``): a paired ``app`` device. ``read`` and ``mcp`` tokens can't open them."""
    devices = connection.app.state.devices
    return bool(token) and devices.knows(token) and devices.scope_of(token) == "app" and not devices.is_waiting(token)


def calling_device(request: Request) -> dict | None:
    """The calling device's record (``Devices.record``), or None: by its token, else by a browser's session cookie."""
    token = bearer_token(request.headers.get("authorization"))
    if token:
        return request.app.state.devices.record(token)
    return web.web_device(request)




def bearer_credentials(header: str | None) -> str | None:
    """The token in an ``Authorization`` header, read exactly as the ``HTTPBearer`` scheme above reads it."""
    scheme, credentials = get_authorization_scheme_param(header)
    return credentials if header and scheme and credentials and scheme.lower() == "bearer" else None


def refuse_a_device_that_waits(request: Request) -> None:
    """The first line of every device check: a device that waits for its owner's OK, or was turned down, gets nothing here but what
    ``waiting.py`` allows. ``Waiting`` already stands in front of the whole app; this is the line behind it, for a check that runs
    inside a route or before its body, and it comes before any other look at the token."""
    problem = waiting.refusal(request, request.method, waiting.route_path(request.scope))
    if problem is not None:
        raise problem


def check_device(request: Request, token: str | None) -> None:
    """The device check, on what the headers say (the token, or a browser's session cookie), never on the body.

    ``require_device`` runs it as a dependency, and ``token_first.TokenBeforeBody`` runs it before the body of
    a request is read, so a request with no valid token is refused before a byte of its body is taken."""
    refuse_a_device_that_waits(request)
    devices = request.app.state.devices
    if not token and web.cookie(request):
        _require_browser(request)
        return
    if not token or not devices.knows(token):
        if devices.ended(token) is not None:  # removed in the look this very request made: it wasn't approved
            raise ApiError(403, "not_approved", signing.NOT_APPROVED)
        raise ApiError(401, "unauthorized", "Missing or unknown device token", headers={"WWW-Authenticate": "Bearer"})
    scope = devices.scope_of(token)
    if scope == "app" or (request.method == "DELETE" and request.url.path.endswith("/v1/pair")):
        return
    if scope == "read" and request.method in ("GET", "HEAD"):
        return
    # An mcp token only reaches /mcp; a read token only reads.
    raise ApiError(403, "wrong_scope", "This device's token can't do that" if scope == "read" else "This token is for June's tools only")


def require_device(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    check_device(request, credentials.credentials if credentials else None)


def require_known_token(request: Request) -> dict:
    """For a route that decides by the token's scope itself (the pinned texts): there must be a known device token at all.
    Returns the device. ``403 not_approved`` for a device that waits or was turned down, as in ``check_device``, and ``401`` for a
    missing or unknown token."""
    refuse_a_device_that_waits(request)
    device = calling_device(request)
    if device is None or not bearer_token(request.headers.get("authorization")):
        raise ApiError(401, "unauthorized", "Missing or unknown device token", headers={"WWW-Authenticate": "Bearer"})
    return device


def require_app_scope(request: Request) -> None:
    """For a route a ``read`` device may not call even though it is a GET (places): the device must have scope ``app``.
    ``require_device`` has already run: an ``mcp`` token was turned away there, and a missing or unknown one."""
    device = calling_device(request)
    if device is None or device["scope"] != "app":
        raise ApiError(403, "wrong_scope", "Only June's own app can see this")


def _require_browser(request: Request) -> None:
    """A browser's session cookie: signed in, from the web client itself unless it's a GET, and within its scope."""
    device = web.signed_in(request)
    if device["scope"] == "app" or (request.method == "DELETE" and request.url.path.endswith("/v1/pair")):
        return
    if device["scope"] == "read" and request.method in ("GET", "HEAD"):
        return
    raise ApiError(403, "wrong_scope", "This browser can only look")

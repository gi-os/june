"""What the routes share: the in-memory state, settings, and the device check."""

from __future__ import annotations

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from .config import Settings
from .errors import ApiError
from .state import State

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
    return bool(token) and devices.knows(token) and devices.scope_of(token) == "app"


def calling_device(request: Request) -> dict | None:
    """The calling device's record (``Devices.record``), or None."""
    return request.app.state.devices.record(bearer_token(request.headers.get("authorization")))


def bearer_token(header: str | None) -> str | None:
    scheme, _, token = (header or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def require_device(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    token = credentials.credentials if credentials else None
    devices = request.app.state.devices
    if not token or not devices.knows(token):
        raise ApiError(
            401,
            "unauthorized",
            "Missing or unknown device token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    scope = devices.scope_of(token)
    if scope == "app" or (request.method == "DELETE" and request.url.path.endswith("/v1/pair")):
        return
    if scope == "read" and request.method in ("GET", "HEAD"):
        return
    # An mcp token only reaches /mcp; a read token only reads.
    raise ApiError(403, "wrong_scope", "This device's token can't do that" if scope == "read" else "This token is for June's tools only")

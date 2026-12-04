"""Check a request's token from its headers before any of its body is read.

FastAPI reads and parses the body of a route that takes one before it runs the route's dependencies, so a
request with no valid token could make the server take a body up to the size limit before it was told no. This
sits in front of the routes and runs the same check ``require_device`` does (``deps.check_device``) on the
headers alone, so the answer is the one the dependency gives: the same status and body.

It works the safe way round. Every ``/v1`` request needs a valid token unless it is on ``OPEN``, the list of the
routes that take none on purpose, each with its reason. A route added later is therefore refused without a token
until someone puts it on the list, and ``tests/test_token_before_body.py`` walks the route table to check that the
list is exactly the open routes. WebSockets (``/call``, ``/browser/live``) check their token in the handshake and
never pass through here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from . import waiting
from .deps import bearer_credentials, check_device, require_known_token
from .errors import ApiError, api_error_response
from .web import access as web


@dataclass(frozen=True)
class OpenRoute:
    reason: str
    # What can still be asked of the headers alone before the body is read: the route's own first check, the very
    # call it makes itself. None: the route has no credential in the headers to check.
    check: Callable[[Request], object] | None = None


# (method, path) of each /v1 route that takes no device token, and why.
OPEN: dict[tuple[str, str], OpenRoute] = {
    ("POST", "/v1/pair"): OpenRoute("Pairing is how a device gets its token, so it has none yet: it needs the pairing code, which is in the body."),
    ("GET", "/v1/pair"): OpenRoute(
        "A device's own status (routes/pairing.py): the route finds the device itself, by its token or a browser's cookie, because a device that waits, "
        "one that was turned down and one of any scope may all ask it, and check_device turns those away. It takes no body."
    ),
    ("POST", "/v1/web/session/options"): OpenRoute("A browser signing in again has no session yet (contract 0.11): nothing in the headers to check."),
    ("POST", "/v1/web/session"): OpenRoute("A browser signing in has no session yet; the passkey it signs in with is in the body."),
    ("DELETE", "/v1/web/session"): OpenRoute("A browser signing out: the route ends the session cookie it has, and does nothing without one."),
    ("POST", "/v1/web/passkey/options"): OpenRoute("A browser making its passkey right after pairing: the route needs its own session cookie, checked first.", web.signed_in),
    ("POST", "/v1/web/passkey"): OpenRoute("The same: the route needs the browser's own session cookie, checked first, before its body.", web.signed_in),
    ("GET", "/v1/settings/pinned"): OpenRoute(
        "The pinned texts judge the token themselves, by its scope (routes/pinned.py): an mcp or read device may use them, and require_device would turn those tokens away. A known token is still needed.",
        require_known_token,
    ),
    ("PATCH", "/v1/settings/pinned"): OpenRoute("The same: the route decides by the token's scope itself. A known token is needed first.", require_known_token),
}


class TokenBeforeBody:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = waiting.route_path(scope)  # the path as the routes see it, as the check for a device that waits reads it: no prefix the app is served under
        if scope["type"] == "http" and path.startswith("/v1"):
            request = Request(scope)
            open_route = OPEN.get((scope["method"], path.rstrip("/")))
            try:
                if open_route is None:
                    check_device(request, bearer_credentials(request.headers.get("authorization")))
                elif open_route.check is not None:
                    open_route.check(request)
            except ApiError as refused:
                await api_error_response(refused)(scope, receive, send)
                return
        await self.app(scope, receive, send)

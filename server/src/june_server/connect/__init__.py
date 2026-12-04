"""June as an MCP server, so Claude can read June's memory and write into it.

``/mcp`` (outside ``/v1``, so the app's contract is untouched) speaks MCP over Streamable HTTP.
The server is reached through a tunnel, so every request needs a token June knows:

- a device token, from pairing a device named "Claude Code" (``claude mcp add ... --header``);
- an OAuth token, for the Claude app's custom connector, which you approve on your phone.

A new app can only register, and start its first sign-in, while you have opened that with
``june connections open`` (see ``store``), and only one waits on your phone at a time. The page that
started a sign-in and its card on the phone show the same code. The address apps use is ``[server] connect_url`` when it
is set (a tunnel that carries only ``/mcp``, ``/oauth/`` and ``/.well-known/``), else ``public_url``.

The pieces: ``store`` keeps the tokens (hashed), ``oauth`` is the sign-in, ``tools`` is what
Claude can do, ``learn`` files what Claude writes in your own wiki.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.register import RegistrationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.json_response import PydanticJSONResponse
from mcp.server.auth.middleware.client_auth import AuthenticationError, ClientAuthenticator
from mcp.server.auth.settings import ClientRegistrationOptions
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, RequestBodyLimitMiddleware, TransportSecuritySettings
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route, request_response
from starlette.types import ASGIApp, Receive, Scope, Send

from .. import clock
from ..deps import bearer_token
from ..pair_page import base_address
from .learn import Journal, WriteLimit
from .oauth import GONE, HEADERS, IDLE_CLIENT_SECONDS, JuneOAuth, approve_page
from .store import SCOPE, Connections
from .tools import Caller, build_server, caller_var

__all__ = ["Connect"]

CLOSED = "Adding an app to June is closed. On the machine that runs June, run june connections open, then try again."
CLOSED_PAGE = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect to June</title></head>
<body style="font: 17px/1.45 -apple-system, system-ui, sans-serif; margin: 32px 16px">
<p>{CLOSED}</p></body></html>
"""
BUSY = "Another app is waiting for approval in June. If it isn't yours, deny it on your phone. Then try again."
BUSY_PAGE = CLOSED_PAGE.replace(CLOSED, BUSY)


def _cors(app: ASGIApp, methods: list[str]) -> ASGIApp:
    return CORSMiddleware(app, allow_origins=["*"], allow_methods=methods, allow_headers=["mcp-protocol-version", "content-type", "authorization"])


def _limited(app: ASGIApp) -> ASGIApp:
    return RequestBodyLimitMiddleware(app, DEFAULT_MAX_REQUEST_BODY_SIZE)


class Gate:
    """In front of ``/mcp``: no known token, no further."""

    def __init__(self, connect: Connect, inner: ASGIApp) -> None:
        self.connect = connect
        self.inner = inner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        token = bearer_token(headers.get("authorization"))
        caller = self.connect.caller(token) if token else None
        if caller is None:
            await self._refuse(scope, receive, send, presented=token is not None)
            return
        reset = caller_var.set(caller)
        try:
            await self.inner(scope, receive, send)
        finally:
            caller_var.reset(reset)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send, presented: bool) -> None:
        # The address of the resource's metadata is how a connector finds out where to sign in.
        found = f'resource_metadata="{self.connect.base(scope)}/.well-known/oauth-protected-resource/mcp"'
        said = f'Bearer error="invalid_token", error_description="Missing or unknown token", {found}' if presented else f"Bearer {found}"
        response = JSONResponse({"error": "invalid_token", "error_description": "Missing or unknown token"}, status_code=401, headers={"WWW-Authenticate": said})
        await response(scope, receive, send)


class Connect:
    def __init__(self, settings, state, devices) -> None:
        folder = settings.server.data_dir / "connect"
        # The Claude app's address first, then the phone's: a client that came to the phone's address (Claude Code
        # on the tailnet) is told about that one, and signs in there.
        self.addresses = list(dict.fromkeys(found for found in map(base_address, (settings.server.connect_url, settings.server.public_url)) if found))
        self.public_url = self.addresses[0] if self.addresses else ""
        self.devices = devices
        self.store = Connections(folder, now=lambda: clock.now().timestamp())
        # Apps that registered and were never approved go, and refresh tokens from before the shorter lifetime are cut down.
        self.store.forget_idle_clients(IDLE_CLIENT_SECONDS)
        self.store.cap_refresh()
        self.store.as_devices()
        self.provider = JuneOAuth(self.store, state.proposals, self.public_url, also=tuple(self.addresses[1:]))
        self.limit = WriteLimit()
        self.journal = Journal(state, folder)
        self.server = build_server(state, self.journal, self.limit)
        # Stateless and plain JSON: a restart (June updates itself) loses nothing, and a tunnel
        # has no long-lived stream to cut. The bearer token guards the door, so the Host check is off.
        self.server.streamable_http_app(
            streamable_http_path="/mcp",
            json_response=True,
            stateless_http=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )

    # --- starting and stopping ---

    @asynccontextmanager
    async def running(self):
        async with self.server.session_manager.run():
            yield

    # --- who is asking ---

    def base(self, scope_or_request: Scope | Request) -> str:
        """June's address as the caller sees it: the configured address this request came to (``connect_url`` or
        ``public_url``), else the first of them, else the address in the request."""
        scope = scope_or_request.scope if isinstance(scope_or_request, Request) else scope_or_request
        host = Headers(scope=scope).get("host") or "localhost"
        if self.addresses:
            name = urlsplit("//" + host).hostname
            return next((address for address in self.addresses if urlsplit(address).hostname == name), self.addresses[0])
        return f"{scope.get('scheme', 'http')}://{host}"

    def caller(self, token: str) -> Caller | None:
        found = self.store.access(token)
        if found:
            return Caller(name=(found.claims or {}).get("name") or "Claude", how="connection")
        if self.devices.knows(token) and self.devices.takes_mcp(token) and not self.devices.is_waiting(token):
            return Caller(name=self.devices.name_of(token) or "Claude", how="device")
        return None

    # --- the sign-in pages and endpoints ---

    def _metadata(self, base: str) -> OAuthMetadata:
        return OAuthMetadata(
            issuer=base,
            authorization_endpoint=f"{base}/oauth/authorize",
            token_endpoint=f"{base}/oauth/token",
            registration_endpoint=f"{base}/oauth/register",
            revocation_endpoint=f"{base}/oauth/revoke",
            scopes_supported=[SCOPE],
            response_types_supported=["code"],
            grant_types_supported=["authorization_code", "refresh_token"],
            token_endpoint_auth_methods_supported=["none"],
            revocation_endpoint_auth_methods_supported=["none"],
            code_challenge_methods_supported=["S256"],
        )

    async def _authorization_server(self, request: Request) -> Response:
        return PydanticJSONResponse(self._metadata(self.base(request)), headers={"Cache-Control": "public, max-age=300"})

    async def _protected_resource(self, request: Request) -> Response:
        base = self.base(request)
        found = ProtectedResourceMetadata(resource=f"{base}/mcp", authorization_servers=[base], scopes_supported=[SCOPE], resource_name="June")
        return PydanticJSONResponse(found, headers={"Cache-Control": "public, max-age=300"})

    async def _approve_page(self, request: Request) -> Response:
        pending = self.provider.pending(request.path_params["pending_id"])
        if pending is None:
            return HTMLResponse(GONE, status_code=404, headers=HEADERS)
        return HTMLResponse(approve_page(pending.name, pending.match), headers=HEADERS)

    async def _approve_status(self, request: Request) -> Response:
        pending = self.provider.pending(request.path_params["pending_id"])
        if pending is None:
            return JSONResponse({"status": "expired", "redirect": None}, status_code=404, headers={"Cache-Control": "no-store"})
        status, redirect = self.provider.outcome(pending)
        return JSONResponse({"status": status, "redirect": redirect}, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    # --- adding an app: closed unless you opened it ---

    def _registering(self, handler):
        """Registration, only while ``june connections open`` has it open."""

        async def gated(request: Request) -> Response:
            if request.method == "POST" and self.store.registration_until() is None:
                return JSONResponse({"error": "access_denied", "error_description": CLOSED}, status_code=403, headers={"Cache-Control": "no-store"})
            return await handler(request)

        return gated

    def _signing_in(self, handler):
        """A sign-in from an app you never approved (or whose connection you ended) also needs the window open,
        and waits alone: while one such app waits on your phone, another can't start. Its card and its page show
        the same code. An app with a connection can sign in again at any time: that is one more approval on your phone."""

        async def gated(request: Request) -> Response:
            asked = request.query_params if request.method == "GET" else await request.form()  # the form is kept for the handler
            client_id = str(asked.get("client_id") or "")
            if client_id and self.store.client(client_id) is not None and not self.store.has_connection(client_id):
                if self.store.registration_until() is None:
                    return HTMLResponse(CLOSED_PAGE, status_code=403, headers=HEADERS)
                if any(item.client_id != client_id and not self.store.has_connection(item.client_id) for item in self.provider.waiting()):
                    return HTMLResponse(BUSY_PAGE, status_code=409, headers=HEADERS)
            return await handler(request)

        return gated

    async def _revoke(self, request: Request) -> Response:
        """RFC 7009 for public clients: the app says which token to end, and the whole connection ends."""
        try:
            client = await ClientAuthenticator(self.provider).authenticate_request(request)
        except AuthenticationError as problem:
            return JSONResponse({"error": "invalid_client", "error_description": problem.message}, status_code=401)
        token = str((await request.form()).get("token") or "")
        found = await self.provider.load_access_token(token) or await self.provider.load_refresh_token(client, token)
        if found and found.client_id == client.client_id:
            await self.provider.revoke_token(found)
        return Response(status_code=200, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    def routes(self) -> list[Route]:
        provider = self.provider
        authenticator = ClientAuthenticator(provider)
        registering = RegistrationHandler(provider, options=ClientRegistrationOptions(enabled=True, default_scopes=[SCOPE]))
        get_only = ["GET", "OPTIONS"]
        post_only = ["POST", "OPTIONS"]

        def open_to_apps(handler, methods: list[str]) -> ASGIApp:
            return _cors(_limited(request_response(handler)), methods)

        return [
            Route("/.well-known/oauth-authorization-server", _cors(request_response(self._authorization_server), get_only), methods=get_only),
            Route("/.well-known/oauth-protected-resource", _cors(request_response(self._protected_resource), get_only), methods=get_only),
            Route("/.well-known/oauth-protected-resource/mcp", _cors(request_response(self._protected_resource), get_only), methods=get_only),
            Route("/oauth/register", open_to_apps(self._registering(registering.handle), post_only), methods=post_only),
            # Not for browsers' scripts: an app sends the user's browser here, it doesn't fetch it.
            Route("/oauth/authorize", _limited(request_response(self._signing_in(AuthorizationHandler(provider).handle))), methods=["GET", "POST"]),
            Route("/oauth/token", open_to_apps(TokenHandler(provider, authenticator).handle, post_only), methods=post_only),
            Route("/oauth/revoke", open_to_apps(self._revoke, post_only), methods=post_only),
            Route("/oauth/approve/{pending_id}", self._approve_page, methods=["GET"]),
            Route("/oauth/approve/{pending_id}/status", self._approve_status, methods=["GET"]),
            Route("/mcp", Gate(self, StreamableHTTPASGIApp(self.server.session_manager))),
        ]

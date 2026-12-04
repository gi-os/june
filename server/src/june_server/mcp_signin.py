"""Signing in to a service's own MCP server with its own page (OAuth 2.1, as the MCP spec says).

The meeting notes services and the connectors share this: the server finds the service's sign-in with
the standard discovery, registers June by itself (dynamic client registration), sends you to the
service's page with a PKCE challenge, and comes back to ``<base>/connectors/callback`` with a code.
The tokens are kept in the server's data folder, readable only by its user, and never logged.

``McpSignIn`` is a mixin: whatever uses it has ``settings`` (with ``url`` and ``name``), ``tokens``,
``callback_url``, ``status`` and ``detail``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import secrets
import socket
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken

from .errors import ApiError
from .models import ConnectResult

SIGN_IN_WAIT = 15.0  # seconds until the service's sign-in page address is known
SIGN_IN_PATIENCE = 600  # seconds the owner has to sign in on the service's page


class WiderKey(Exception):
    """The service's answer granted more scopes than June asked for: that key is never kept (issue 610)."""


def openable(url: str) -> bool:
    """A sign-in page the phone may be sent to: https, or http on this machine (for development)."""
    address = urlsplit(url)
    return bool(address.hostname) and (address.scheme == "https" or (address.scheme == "http" and address.hostname in ("127.0.0.1", "localhost", "::1")))


class PrivateAddress(Exception):
    """A service's sign-in documents pointed June at an address inside the home network."""


def only_public(own_url: str) -> dict:
    """Event hooks for a client that talks to a service: a request goes only to a public address, or to the service's own
    host and port. The sign-in documents a service sends name other addresses (where to register, where to swap a code for
    tokens), and a service must not be able to aim June at a machine at home.

    The address that was checked is the one connected to: the request is sent to that address (with the host name kept for
    the Host header and the certificate), so the name can't be answered differently a moment later."""
    own_parts = urlsplit(own_url)
    ports = {"https": 443, "http": 80}
    own = ((own_parts.hostname or "").lower(), own_parts.port or ports.get(own_parts.scheme))

    async def check(request: httpx2.Request) -> None:
        host = (request.url.host or "").lower()
        port = request.url.port or ports.get(request.url.scheme)
        if not host or (host, port) == own:
            return
        try:
            found = await asyncio.get_running_loop().getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
        except OSError:
            return  # it can't be found, so the request fails by itself
        addresses = [info[4][0].split("%")[0] for info in found]
        if any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise PrivateAddress("a sign-in address inside the home network")
        if _is_ip(host):
            return  # already an address, and a public one
        request.extensions["sni_hostname"] = host  # the Host header and the certificate stay the service's name
        request.url = request.url.copy_with(host=addresses[0])

    return {"request": [check]}


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def write_private(path: Path, text: str) -> None:
    """Write a file only the server's user can read, all at once (its folder too)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = path.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        handle.write(text)
    os.replace(partial, path)


def _same_endpoint(kept: str, url: str) -> bool:
    """Whether credentials kept for ``kept`` belong to ``url``: the same scheme, host, port, path and query (a trailing
    slash and the case of the host aside). ``config.same_address`` is looser, for finding duplicates."""
    if not kept:
        return False
    a, b = urlsplit(kept), urlsplit(url)
    ports = {"https": 443, "http": 80}
    return (
        a.scheme == b.scheme and (a.hostname or "").lower() == (b.hostname or "").lower()
        and (a.port or ports.get(a.scheme)) == (b.port or ports.get(b.scheme))
        and a.path.rstrip("/") == b.path.rstrip("/") and a.query == b.query
    )


class TokenFile:
    """A service's tokens and the client it registered for June, in the server's data folder (never the repo)."""

    def __init__(self, path: Path, url: str | None = None) -> None:
        self.path = path
        self.url = url  # the service's address: what is kept for another address isn't used for this one

    def _read(self) -> dict:
        try:
            saved = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(saved, dict):
            return {}
        if self.url and not _same_endpoint(str(saved.get("url") or ""), self.url):
            return {}  # signed in to a service at another address (or kept with none): never send its tokens to this one
        return saved

    def _write(self, key: str, value: dict) -> None:
        write_private(self.path, json.dumps(self._read() | {key: value} | ({"url": self.url} if self.url else {})))

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        """Keep the tokens with the time they were issued: ``expires_in`` counts from then, not from the next load."""
        saved = self._read()
        saved |= {"tokens": tokens.model_dump(mode="json", exclude_none=True), "issued_at": time.time()}
        write_private(self.path, json.dumps(saved | ({"url": self.url} if self.url else {})))

    def expiry(self) -> float | None:
        """When the saved access token runs out (wall clock), or None when the service didn't say."""
        saved = self._read()
        tokens, issued = saved.get("tokens") or {}, saved.get("issued_at")
        lifetime = tokens.get("expires_in") if isinstance(tokens, dict) else None
        if not isinstance(issued, (int, float)) or not isinstance(lifetime, (int, float)) or isinstance(lifetime, bool):
            return None
        return float(issued) + float(lifetime)

    def set_metadata(self, metadata: OAuthMetadata | None) -> None:
        """The service's sign-in metadata (where its token endpoint is), so a refresh after a restart goes there."""
        if metadata is not None:
            self._write("metadata", metadata.model_dump(mode="json", exclude_none=True))

    def get_metadata(self) -> OAuthMetadata | None:
        raw = self._read().get("metadata")
        try:
            return OAuthMetadata.model_validate(raw) if raw else None
        except ValueError:
            return None

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read().get("client")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write("client", client_info.model_dump(mode="json", exclude_none=True))

    def signed_in(self) -> bool:
        return bool(self._read().get("tokens"))

    def kept_without_address(self) -> bool:
        """Tokens saved before addresses were kept with them (an older server's file). They are used for no endpoint, since
        nothing says which one they belong to: the service has to be signed in to again, once."""
        try:
            saved = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return False
        return bool(self.url and isinstance(saved, dict) and saved.get("tokens") and not saved.get("url"))

    def approved(self) -> bool:
        """Whether the owner said yes to June using this sign-in (``mcp.connect``). Kept with the tokens, so it goes when they do."""
        return bool(self._read().get("approved")) and self.signed_in()

    def approve(self) -> None:
        self._write("approved", True)  # type: ignore[arg-type]

    def sign_in_id(self) -> str | None:
        """Which sign-in this is. It changes with every new sign-in (not with a refresh of the tokens) and goes with
        them, so what was kept about one sign-in (an entry in What June Did) never acts on another."""
        value = self._read().get("sign_in")
        return value if isinstance(value, str) and value and self.signed_in() else None

    def new_sign_in(self) -> None:
        self._write("sign_in", secrets.token_hex(8))  # type: ignore[arg-type]

    def forget_client_unless(self, redirect_uri: str) -> None:
        """June registered with the service for one return address. If the phone now reaches the server at
        another one, the service would turn the old registration down: register again."""
        saved = self._read()
        client = saved.get("client")
        if client and [str(uri) for uri in client.get("redirect_uris") or []] != [redirect_uri]:
            saved.pop("client", None)
            write_private(self.path, json.dumps(saved))

    def drop_tokens(self, approval: bool = False) -> None:
        """Forget the tokens only (the registered client and the owner's OK stay): the next sign-in asks the service again.
        With ``approval`` the OK goes too, so the next sign-in waits for the owner's yes."""
        saved = self._read()
        dropped = saved.pop("tokens", None) is not None
        if approval:
            dropped = saved.pop("approved", None) is not None or dropped
        if dropped:
            write_private(self.path, json.dumps(saved))

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


class _Provider(OAuthClientProvider):
    """The SDK's provider, asking for the scopes June wants, and no more: left alone, it asks for what the service's documents
    list (all of its scopes), whatever was wanted. A read only account must not be given a key that can write."""

    wanted: str | None = None
    wanted_now = None  # a function giving the scopes wanted now: what is asked for follows the account's mode as it changes
    on_wider = None  # told (the extra scopes, whether at a refresh) when an answer grants more than was asked for

    def _scope(self) -> str | None:
        return self.wanted_now() if self.wanted_now is not None else self.wanted

    def _beyond(self, raw: bytes) -> list[str]:
        """The scopes a token answer grants beyond what June asked for (issue 610). Nothing to compare with when June asked
        for none (the service names none: its key is the service's), and an answer with no ``scope`` grants what was asked
        (RFC 6749, 5.1). A narrower answer is fine."""
        wanted = self._scope()
        if not wanted:
            return []
        try:
            granted = json.loads(raw).get("scope")
        except (ValueError, AttributeError):
            return []  # not a token answer: the SDK turns it down itself
        if not isinstance(granted, str):
            return []
        return sorted(set(granted.split()) - set(wanted.split()))

    def _wider(self, extra: list[str], refresh: bool) -> None:
        self.context.clear_tokens()  # never used, not even for the request waiting on it
        if self.on_wider is not None:
            self.on_wider(extra, refresh)

    async def _initialize(self) -> None:
        """Load the tokens as the SDK does, and also when they run out (it would count their lifetime from now) and where
        the service's token endpoint is (it would guess the server's own ``/token`` after a restart)."""
        await super()._initialize()
        storage = self.context.storage
        expiry = storage.expiry() if hasattr(storage, "expiry") else None
        if expiry is not None and self.context.current_tokens is not None:
            lifetime = float(self.context.current_tokens.expires_in or 0)
            self.context.token_expiry_time = expiry - min(30.0, lifetime / 10)  # a little early, so a call doesn't go out on its last second
        if self.context.oauth_metadata is None and hasattr(storage, "get_metadata"):
            self.context.oauth_metadata = storage.get_metadata()

    def _keep_metadata(self) -> None:
        if hasattr(self.context.storage, "set_metadata"):
            self.context.storage.set_metadata(self.context.oauth_metadata)

    async def _handle_token_response(self, response):
        """A sign-in's answer. One that grants more than was asked for is refused before anything is kept."""
        if response.status_code in (200, 201) and (extra := self._beyond(await response.aread())):
            self._wider(extra, refresh=False)
            raise WiderKey()
        await super()._handle_token_response(response)
        self._keep_metadata()

    async def _handle_refresh_response(self, response) -> bool:
        """A refresh's answer. One that grants more than was asked for is a changed sign-in: it is kept nowhere and turns
        the refresh down, so the owner has to sign in again (``on_wider`` says what the account does about it)."""
        if response.status_code == 200 and (extra := self._beyond(await response.aread())):
            self._wider(extra, refresh=True)
            return False
        done = await super()._handle_refresh_response(response)
        if done:
            self._keep_metadata()
        return done

    async def _auth_flow(self, request):
        """The SDK's flow, with one thing more: when the service turns the access token down (401) and there is a
        refresh token, refresh once and send the request again. Only if that refresh is turned down does the SDK go on
        to a whole new sign-in (for a connector: "Sign in again")."""
        flow = super()._auth_flow(request)
        tried = False
        try:
            outgoing = await flow.__anext__()
            while True:
                response = yield outgoing
                if outgoing is request and response.status_code == 401 and not tried and self.context.can_refresh_token():
                    tried = True
                    refreshed = yield await self._refresh_token()
                    if await self._handle_refresh_response(refreshed):
                        self._add_auth_header(request)
                        response = yield request
                outgoing = await flow.asend(response)
        except StopAsyncIteration:
            return

    async def _perform_authorization_code_grant(self):  # the step that builds the sign-in address
        if scope := self._scope():
            self.context.client_metadata.scope = scope
        return await super()._perform_authorization_code_grant()

    async def _refresh_token(self):
        """A refresh asks for the scopes wanted now, so an account that was made read only gets a read only key back."""
        request = await super()._refresh_token()
        scope = self._scope()
        if not scope:
            return request
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        form["scope"] = scope
        headers = {key: value for key, value in request.headers.items() if key.lower() not in ("content-length",)}
        return httpx2.Request("POST", request.url, data=form, headers=headers)


class McpSignIn:
    """Mixin: the sign-in with a service's page. See the module's note for what the class needs."""

    callback_url: str
    status: str
    detail: str | None
    metadata_url: str | None = None  # a client ID metadata document to name June by, for a service that takes one
    _state_at: float = 0.0  # when the sign-in's state was made (monotonic), for ``Connectors.take_code``
    _sign_in: asyncio.Task | None = None
    _code: asyncio.Future | None = None
    _state: str | None = None
    wider = False  # the service's last answer granted more than June asked for: Setup says so until the next sign-in

    def wider_key(self, extra: list[str], refresh: bool) -> None:
        """The service granted more than June asked for (issue 610). The key was never kept; the owner signs in again."""
        self.wider = True
        self.status, self.detail = "error", f"{self.settings.name} gave June a key that can do more than you allowed. Sign in again"

    async def _asked_to_sign_in(self, _url: str) -> None:
        """A call needed a new sign-in and nobody is there to do it: the call fails."""
        raise RuntimeError("signed out")

    async def _nobody_to_sign_in(self) -> AuthorizationCodeResult:
        raise RuntimeError("signed out")  # the SDK wants a handler for the code too, even when the page was never opened

    def sign_in_scope(self) -> str | None:
        """The scopes to ask for, or None to leave it to the service."""
        return None

    def _oauth(self, redirect=None, callback=None) -> OAuthClientProvider:
        metadata = OAuthClientMetadata(
            client_name="June", redirect_uris=[self.callback_url], grant_types=["authorization_code", "refresh_token"],
            response_types=["code"], token_endpoint_auth_method="none", scope=self.sign_in_scope(),
        )
        provider = _Provider(
            self.settings.url, metadata, self.tokens, redirect or self._asked_to_sign_in, callback or self._nobody_to_sign_in,
            client_metadata_url=self.metadata_url,
        )
        provider.wanted_now = self.sign_in_scope
        provider.on_wider = self.wider_key
        return provider

    async def begin_sign_in(self) -> ConnectResult:
        """Start the sign-in and answer with the service's page to open, or ``done`` if the tokens June
        already had still work."""
        await asyncio.to_thread(self.tokens.forget_client_unless, self.callback_url)
        loop = asyncio.get_running_loop()
        address: asyncio.Future[str] = loop.create_future()
        self._code = loop.create_future()

        async def redirect(url: str) -> None:
            self._state = httpx2.URL(url).params.get("state")
            self._state_at = time.monotonic()
            if not address.done():
                address.set_result(url)

        async def callback() -> AuthorizationCodeResult:
            return await asyncio.wait_for(asyncio.shield(self._code), SIGN_IN_PATIENCE)

        async def sign_in() -> None:
            async with httpx2.AsyncClient(auth=self._oauth(redirect, callback), timeout=30, event_hooks=only_public(self.settings.url)) as http:
                async with Client(streamable_http_client(self.settings.url, http_client=http)):
                    pass

        if self._sign_in:
            self._sign_in.cancel()
        self._sign_in = asyncio.create_task(sign_in())
        self.status, self.detail, self.wider = "connecting", None, False
        done, _ = await asyncio.wait({self._sign_in, address}, timeout=SIGN_IN_WAIT, return_when=asyncio.FIRST_COMPLETED)
        if address.done():
            if not openable(address.result()):
                # The page's address came from the service: the phone only opens a web page, never another kind of link.
                self._sign_in.cancel()
                self.status, self.detail = "error", f"{self.settings.name}'s sign-in page isn't one June can open"
                raise ApiError(503, "unavailable", self.detail)
            self._sign_in.add_done_callback(self._signed_in)
            return ConnectResult(next="open_url", url=address.result())
        if self._sign_in in done and self._sign_in.exception() is None:
            self.status = "on"  # the tokens June already had still work
            return ConnectResult(next="done")
        self._sign_in.cancel()
        self.status, self.detail = "error", f"Couldn't reach {self.settings.name}"
        raise ApiError(503, "unavailable", f"Couldn't reach {self.settings.name}'s sign-in")

    def _signed_in(self, task: asyncio.Task) -> None:
        if task is not self._sign_in:
            return  # started again, or cancelled on purpose: whoever did that has said how things stand
        if task.cancelled() or task.exception() is not None:
            if not self.wider:  # a key granting more than was asked for has said so already
                self.status, self.detail = "error", "Sign-in didn't finish"
        else:
            self.status, self.detail = "on", None

    def finish_sign_in(self, code: str, state: str | None) -> bool:
        """The code the service's page sent back. Only for the sign-in this server started: the state has to match."""
        if self._code is None or self._code.done() or not self._state or state != self._state:
            return False
        self._code.set_result(AuthorizationCodeResult(code=code, state=state))
        return True

    def cancel_sign_in(self) -> None:
        task, self._sign_in = self._sign_in, None
        if task is not None:
            task.cancel()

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
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from .config import same_address
from .errors import ApiError
from .models import ConnectResult

SIGN_IN_WAIT = 15.0  # seconds until the service's sign-in page address is known
SIGN_IN_PATIENCE = 600  # seconds the owner has to sign in on the service's page


def openable(url: str) -> bool:
    """A sign-in page the phone may be sent to: https, or http on this machine (for development)."""
    address = urlsplit(url)
    return bool(address.hostname) and (address.scheme == "https" or (address.scheme == "http" and address.hostname in ("127.0.0.1", "localhost", "::1")))


class PrivateAddress(Exception):
    """A service's sign-in documents pointed June at an address inside the home network."""


def only_public(own_url: str) -> dict:
    """Event hooks for a client that talks to a service: a request goes only to a public address, or to the
    service's own host. The sign-in documents a service sends name other addresses (where to register, where to swap
    a code for tokens), and a service must not be able to aim June at a machine at home."""
    own = (urlsplit(own_url).hostname or "").lower()

    async def check(request: httpx2.Request) -> None:
        host = (request.url.host or "").lower()
        if not host or host == own:
            return
        try:
            found = await asyncio.get_running_loop().getaddrinfo(host, request.url.port or 443, type=socket.SOCK_STREAM)
        except OSError:
            return  # it can't be found, so the request fails by itself
        for info in found:
            if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
                raise PrivateAddress("a sign-in address inside the home network")

    return {"request": [check]}


def write_private(path: Path, text: str) -> None:
    """Write a file only the server's user can read, all at once (its folder too)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = path.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        handle.write(text)
    os.replace(partial, path)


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
        if self.url and saved.get("url") and not same_address(str(saved["url"]), self.url):
            return {}  # signed in to a service at another address: never send its tokens to this one
        return saved

    def _write(self, key: str, value: dict) -> None:
        write_private(self.path, json.dumps(self._read() | {key: value} | ({"url": self.url} if self.url else {})))

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._write("tokens", tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read().get("client")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write("client", client_info.model_dump(mode="json", exclude_none=True))

    def signed_in(self) -> bool:
        return bool(self._read().get("tokens"))

    def approved(self) -> bool:
        """Whether the owner said yes to June using this sign-in (``mcp.connect``). Kept with the tokens, so it goes when they do."""
        return bool(self._read().get("approved")) and self.signed_in()

    def approve(self) -> None:
        self._write("approved", True)  # type: ignore[arg-type]

    def forget_client_unless(self, redirect_uri: str) -> None:
        """June registered with the service for one return address. If the phone now reaches the server at
        another one, the service would turn the old registration down: register again."""
        saved = self._read()
        client = saved.get("client")
        if client and [str(uri) for uri in client.get("redirect_uris") or []] != [redirect_uri]:
            saved.pop("client", None)
            write_private(self.path, json.dumps(saved))

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


class McpSignIn:
    """Mixin: the sign-in with a service's page. See the module's note for what the class needs."""

    callback_url: str
    status: str
    detail: str | None
    _sign_in: asyncio.Task | None = None
    _code: asyncio.Future | None = None
    _state: str | None = None

    async def _asked_to_sign_in(self, _url: str) -> None:
        """A call needed a new sign-in and nobody is there to do it: the call fails."""
        raise RuntimeError("signed out")

    async def _nobody_to_sign_in(self) -> AuthorizationCodeResult:
        raise RuntimeError("signed out")  # the SDK wants a handler for the code too, even when the page was never opened

    def _oauth(self, redirect=None, callback=None) -> OAuthClientProvider:
        metadata = OAuthClientMetadata(
            client_name="June", redirect_uris=[self.callback_url], grant_types=["authorization_code", "refresh_token"],
            response_types=["code"], token_endpoint_auth_method="none",
        )
        return OAuthClientProvider(
            self.settings.url, metadata, self.tokens, redirect or self._asked_to_sign_in, callback or self._nobody_to_sign_in
        )

    async def begin_sign_in(self) -> ConnectResult:
        """Start the sign-in and answer with the service's page to open, or ``done`` if the tokens June
        already had still work."""
        await asyncio.to_thread(self.tokens.forget_client_unless, self.callback_url)
        loop = asyncio.get_running_loop()
        address: asyncio.Future[str] = loop.create_future()
        self._code = loop.create_future()

        async def redirect(url: str) -> None:
            self._state = httpx2.URL(url).params.get("state")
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
        self.status, self.detail = "connecting", None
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

"""Microsoft's sign-in and Graph, from Core, for when Keys is off: the same rules as Keys, over ``httpx2``.

The rules (hosts, redirect, scopes, what an answer must hold, which Graph paths may be read) are in
``june_keys.microsoft``, which Keys uses too, so they are written once. A request goes to ``login.microsoftonline.com``
or ``graph.microsoft.com`` and nowhere else (``only_hosts``), so no answer of Microsoft's can aim June, or a token, at
another address.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, field

import httpx2

from june_keys.microsoft import (
    GRAPH_HOST,
    GRAPH_SCOPES,
    LOGIN_HOST,
    REDIRECT,
    SCOPES,
    TIMEOUT,
    Granted,
    MicrosoftError,
    authority,
    code_form,
    graph_path,
    granted,
    refresh_form,
    refuses,
)
from june_keys.microsoft import authorize_url as _authorize_url

__all__ = [
    "GRAPH_HOST", "GRAPH_SCOPES", "LOGIN_HOST", "REDIRECT", "SCOPES", "Challenge", "ForeignHost", "Granted", "MicrosoftError",
    "TokenClient", "authorize_url", "graph_path", "only_hosts", "refuses",
]


class ForeignHost(Exception):
    """A request for a host June doesn't send this account's requests to."""


def only_hosts(hosts: Iterable[str]) -> dict:
    """Event hooks that let a request go to these hosts only, over https on 443."""
    allowed = frozenset(host.lower() for host in hosts)

    async def check(request: httpx2.Request) -> None:
        if request.url.scheme != "https" or (request.url.host or "").lower() not in allowed or request.url.port not in (None, 443):
            raise ForeignHost("not a host this account's requests go to")

    return {"request": [check]}


@dataclass(frozen=True)
class Challenge:
    """A PKCE pair: the verifier stays on the server (or goes to Keys), the challenge goes in the address."""

    verifier: str = field(repr=False)

    @classmethod
    def new(cls) -> Challenge:
        return cls(secrets.token_urlsafe(64))

    @property
    def challenge(self) -> str:
        return base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()


def authorize_url(client_id: str, tenant: str | None, state: str, challenge: Challenge) -> str:
    return _authorize_url(client_id, tenant, state, challenge.challenge)


class TokenClient:
    """Trades a code, or a refresh token, at the token endpoint. A public client: there is no secret, ever."""

    def __init__(self, client_id: str, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self.client_id = client_id
        self.transport = transport  # tests put the fake Microsoft here

    async def _post(self, tenant: str | None, form: dict) -> Granted:
        try:
            async with httpx2.AsyncClient(
                transport=self.transport, timeout=TIMEOUT, follow_redirects=False, event_hooks=only_hosts([LOGIN_HOST])
            ) as http:
                response = await http.post(f"{authority(tenant)}/token", data=form)
        except ForeignHost:
            raise MicrosoftError("refused", "host") from None
        except httpx2.HTTPError as problem:
            raise MicrosoftError("later", type(problem).__name__) from None
        return granted(response.status_code, response.content, form["grant_type"])

    async def trade_code(self, tenant: str | None, code: str, challenge: Challenge) -> Granted:
        return await self._post(tenant, code_form(self.client_id, code, challenge.verifier))

    async def refresh(self, tenant: str, refresh_token: str) -> Granted:
        return await self._post(tenant, refresh_form(self.client_id, refresh_token))

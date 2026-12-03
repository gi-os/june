"""Microsoft's sign-in, for a work account, read only: the authorize address, and trading a code or a refresh token.

Everything here is fixed in code, with no discovery: the sign-in host, the redirect and the scopes. A request goes to
``login.microsoftonline.com`` and nowhere else (``only_hosts``), so no answer of Microsoft's can aim June, or a token,
at another address.

What can be said about a failure is the error's kind and its ``AADSTS`` number, never Microsoft's description: that
text can name the tenant, the user or a trace id, and none of those goes in a log or on a screen.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx2

LOGIN_HOST = "login.microsoftonline.com"
GRAPH_HOST = "graph.microsoft.com"
REDIRECT = "june://oauth/callback"  # a "Mobile and desktop" redirect: the app's sign-in sheet catches it, a public client
FIRST_AUTHORITY = "organizations"  # work and school accounts only, until the tenant is pinned
# What June asks for, and all it asks for: reading mail, calendars and contacts, who is signed in, and a refresh token.
SCOPES = ("openid", "offline_access", "User.Read", "Mail.Read", "Calendars.Read", "Contacts.Read")
# What the answer's ``scope`` must hold for Graph, exactly. OpenID's own scopes may come back or not: they aren't Graph's.
GRAPH_SCOPES = frozenset({"user.read", "mail.read", "calendars.read", "contacts.read"})
OPENID_SCOPES = frozenset({"openid", "offline_access", "profile", "email"})
TIMEOUT = 30.0

# The errors after which only the owner can help, by signing in again.
_SIGN_IN_AGAIN = frozenset({"invalid_grant", "interaction_required", "consent_required", "login_required", "unauthorized_client", "invalid_client"})
_CODE = re.compile(r"AADSTS(\d{4,6})")


class MicrosoftError(Exception):
    """A sign-in or refresh that didn't work. ``kind`` is ``sign_in`` (the owner has to sign in again), ``later`` (try
    again later: Microsoft or the network), or ``refused`` (an answer June won't take: other scopes, another tenant or
    user). ``code`` is Microsoft's error word and, where it gave one, its AADSTS number. Nothing else is kept."""

    def __init__(self, kind: str, code: str = "") -> None:
        super().__init__(f"{kind}: {code}" if code else kind)
        self.kind = kind
        self.code = code


class ForeignHost(Exception):
    """A request for a host June doesn't send this account's requests to."""


def only_hosts(hosts: Iterable[str]) -> dict:
    """Event hooks that let a request go to these hosts only, over https on 443."""
    allowed = frozenset(host.lower() for host in hosts)

    async def check(request: httpx2.Request) -> None:
        if request.url.scheme != "https" or (request.url.host or "").lower() not in allowed or request.url.port not in (None, 443):
            raise ForeignHost("not a host this account's requests go to")

    return {"request": [check]}


def authority(tenant: str | None) -> str:
    return f"https://{LOGIN_HOST}/{tenant or FIRST_AUTHORITY}/oauth2/v2.0"


@dataclass(frozen=True)
class Challenge:
    """A PKCE pair: the verifier stays on the server, the challenge goes in the address."""

    verifier: str = field(repr=False)

    @classmethod
    def new(cls) -> Challenge:
        return cls(secrets.token_urlsafe(64))

    @property
    def challenge(self) -> str:
        return base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()


def authorize_url(client_id: str, tenant: str | None, state: str, challenge: Challenge) -> str:
    query = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT,
        "response_mode": "query",
        "scope": " ".join(SCOPES),
        "state": state,
        "code_challenge": challenge.challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{authority(tenant)}/authorize?{urlencode(query)}"


@dataclass(frozen=True)
class Granted:
    """What a token answer gave. The tokens are never in ``repr``."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)  # empty when a refresh didn't rotate it: the one June has stays
    expires_in: float
    scopes: frozenset[str]
    tenant: str | None = field(default=None, repr=False)  # from the ID token, when there is one: ``tid``
    user: str | None = field(default=None, repr=False)  # ``sub``


def graph_scopes(scope: str) -> frozenset[str]:
    """The Graph scopes in an answer's ``scope``, short and lower-case (``https://graph.microsoft.com/Mail.Read`` is ``mail.read``)."""
    found = set()
    for word in (scope or "").split():
        word = word.lower().removeprefix(f"https://{GRAPH_HOST}/")
        if word not in OPENID_SCOPES:
            found.add(word)
    return frozenset(found)


def _claims(id_token: str | None) -> dict:
    """The ID token's claims. Its signature isn't checked: it came straight from the token endpoint over TLS, which OpenID
    Connect allows. June only reads the tenant (``tid``) and the user (``sub``) from it, to pin the account."""
    if not isinstance(id_token, str) or id_token.count(".") != 2:
        return {}
    payload = id_token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _failure(response: httpx2.Response) -> MicrosoftError:
    try:
        body = response.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    word = str(body.get("error") or "")[:40]
    if not re.fullmatch(r"[a-z_]*", word):
        word = ""
    numbers = body.get("error_codes")
    number = str(numbers[0]) if isinstance(numbers, list) and numbers and isinstance(numbers[0], int) else ""
    if not number and (found := _CODE.search(str(body.get("error_description") or ""))):
        number = found.group(1)
    code = ":".join(part for part in (word, f"AADSTS{number}" if number else "") if part)
    if response.status_code >= 500 or word == "temporarily_unavailable":
        return MicrosoftError("later", code)
    if word in _SIGN_IN_AGAIN or response.status_code in (400, 401):
        return MicrosoftError("sign_in", code)
    return MicrosoftError("later", code)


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
                response = await http.post(f"{authority(tenant)}/token", data={"client_id": self.client_id, **form})
        except ForeignHost:
            raise MicrosoftError("refused", "host") from None
        except httpx2.HTTPError as problem:
            raise MicrosoftError("later", type(problem).__name__) from None
        if response.status_code != 200:
            raise _failure(response)
        try:
            body = response.json()
        except ValueError:
            raise MicrosoftError("later", "not_json") from None
        if not isinstance(body, dict) or not isinstance(body.get("access_token"), str) or not body["access_token"]:
            raise MicrosoftError("later", "no_tokens")
        if form["grant_type"] == "authorization_code" and not (isinstance(body.get("refresh_token"), str) and body["refresh_token"]):
            raise MicrosoftError("refused", "no_refresh_token")  # offline_access wasn't granted: June couldn't read without you
        claims = _claims(body.get("id_token"))
        try:
            expires = float(body.get("expires_in") or 0)
        except (TypeError, ValueError):
            expires = 0.0
        return Granted(
            access_token=body["access_token"], refresh_token=str(body.get("refresh_token") or ""), expires_in=max(expires, 0.0),
            scopes=graph_scopes(str(body.get("scope") or "")),
            tenant=str(claims["tid"]).lower() if isinstance(claims.get("tid"), str) else None,
            # The user is ``sub``, which comes with ``openid``: stable for one user and this client id (the tokens are kept
            # for one client id). ``oid`` would need the ``profile`` scope, which June doesn't ask for.
            user=str(claims["sub"]) if isinstance(claims.get("sub"), str) and claims["sub"] else None,
        )

    async def trade_code(self, tenant: str | None, code: str, challenge: Challenge) -> Granted:
        return await self._post(tenant, {
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": challenge.verifier,
            "scope": " ".join(SCOPES),
        })

    async def refresh(self, tenant: str, refresh_token: str) -> Granted:
        return await self._post(tenant, {"grant_type": "refresh_token", "refresh_token": refresh_token, "scope": " ".join(SCOPES)})

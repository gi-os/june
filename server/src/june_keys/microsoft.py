"""Microsoft's rules for a work account read by June (issue 391), with the standard library alone.

Keys trades the sign-in code, keeps the tokens, refreshes them and forwards Graph reads (``june_keys.outlook``). Core
does the same itself when Keys is off (``june_server.outlook``). Both take their rules from here, so what an answer
must hold to be taken is written once:

- the hosts, the redirect and the scopes are fixed: no discovery, nothing taken from an answer;
- an answer is taken only with exactly the four Graph read scopes, an ID token for June's own client id (``aud``), and
  a tenant (``tid``) and user (``sub``) that match the pinned ones;
- a failure is said as Microsoft's error word and AADSTS number, never its description, which can name the tenant,
  the user or a trace id;
- Graph is read with ``GET`` on a few paths under ``/v1.0/me`` and nothing else (``graph_path``).
"""

from __future__ import annotations

import base64
import http.client
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import unquote, urlencode, urlsplit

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
# Where a Graph read may go: the account itself, its mail folders and messages, its calendar and its contacts.
ME = "/v1.0/me"  # this path alone: what is under it is only what READ_PATHS lists
READ_PATHS = ("/v1.0/me/mailFolders", "/v1.0/me/messages", "/v1.0/me/calendarView", "/v1.0/me/contacts")
_SEGMENT = re.compile(r"[A-Za-z0-9_\-=.$()']+")

# The errors after which only the owner can help, by signing in again.
_SIGN_IN_AGAIN = frozenset({"invalid_grant", "interaction_required", "consent_required", "login_required", "unauthorized_client", "invalid_client"})
_CODE = re.compile(r"AADSTS(\d{4,6})")


class MicrosoftError(Exception):
    """A sign-in or refresh that didn't work. ``kind`` is ``sign_in`` (the owner has to sign in again), ``later`` (try
    again later: Microsoft or the network), or ``refused`` (an answer June won't take: other scopes, another tenant or
    user, another client). ``code`` is Microsoft's error word and, where it gave one, its AADSTS number, or June's own
    word for a refusal. Nothing else is kept."""

    def __init__(self, kind: str, code: str = "") -> None:
        super().__init__(f"{kind}: {code}" if code else kind)
        self.kind = kind
        self.code = code


def authority(tenant: str | None) -> str:
    return f"https://{LOGIN_HOST}/{tenant or FIRST_AUTHORITY}/oauth2/v2.0"


def token_path(tenant: str | None) -> str:
    return f"/{tenant or FIRST_AUTHORITY}/oauth2/v2.0/token"


def authorize_url(client_id: str, tenant: str | None, state: str, challenge: str) -> str:
    query = {
        "client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT, "response_mode": "query",
        "scope": " ".join(SCOPES), "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{authority(tenant)}/authorize?{urlencode(query)}"


def code_form(client_id: str, code: str, verifier: str) -> dict:
    return {
        "client_id": client_id, "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
        "code_verifier": verifier, "scope": " ".join(SCOPES),
    }


def refresh_form(client_id: str, refresh_token: str) -> dict:
    return {"client_id": client_id, "grant_type": "refresh_token", "refresh_token": refresh_token, "scope": " ".join(SCOPES)}


@dataclass(frozen=True)
class Granted:
    """What a token answer gave. The tokens are never in ``repr``."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)  # empty when a refresh didn't rotate it: the one June has stays
    expires_in: float
    scopes: frozenset[str]
    tenant: str | None = field(default=None, repr=False)  # the ID token's ``tid``, when there is one
    user: str | None = field(default=None, repr=False)  # its ``sub``
    audience: str | None = field(default=None, repr=False)  # its ``aud``: the client id it was made for
    id_token: bool = False  # whether the answer had one


def graph_scopes(scope: str) -> frozenset[str]:
    """The Graph scopes in an answer's ``scope``, short and lower-case (``https://graph.microsoft.com/Mail.Read`` is ``mail.read``)."""
    found = set()
    for word in (scope or "").split():
        word = word.lower().removeprefix(f"https://{GRAPH_HOST}/")
        if word not in OPENID_SCOPES:
            found.add(word)
    return frozenset(found)


def claims(id_token: object) -> dict:
    """The ID token's claims. Its signature isn't checked: it came straight from the token endpoint over TLS, which OpenID
    Connect allows. June reads the tenant (``tid``), the user (``sub``) and who it was made for (``aud``)."""
    if not isinstance(id_token, str) or id_token.count(".") != 2:
        return {}
    payload = id_token.split(".")[1]
    try:
        found = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


def failure(status: int, raw: bytes) -> MicrosoftError:
    """What an answer that isn't 200 says, in Microsoft's error word and number alone."""
    try:
        body = json.loads(raw or b"{}")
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
    if status >= 500 or word == "temporarily_unavailable":
        return MicrosoftError("later", code)
    if word in _SIGN_IN_AGAIN or status in (400, 401):
        return MicrosoftError("sign_in", code)
    return MicrosoftError("later", code)


def granted(status: int, raw: bytes, grant_type: str) -> Granted:
    """A token answer, read. Raises ``MicrosoftError`` for one that didn't work or has no tokens."""
    if status != 200:
        raise failure(status, raw)
    try:
        body = json.loads(raw)
    except ValueError:
        raise MicrosoftError("later", "not_json") from None
    if not isinstance(body, dict) or not isinstance(body.get("access_token"), str) or not body["access_token"]:
        raise MicrosoftError("later", "no_tokens")
    if grant_type == "authorization_code" and not (isinstance(body.get("refresh_token"), str) and body["refresh_token"]):
        raise MicrosoftError("refused", "no_refresh_token")  # offline_access wasn't granted: June couldn't read without you
    said = claims(body.get("id_token"))
    try:
        expires = float(body.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires = 0.0
    return Granted(
        access_token=body["access_token"], refresh_token=str(body.get("refresh_token") or ""), expires_in=max(expires, 0.0),
        scopes=graph_scopes(str(body.get("scope") or "")),
        tenant=str(said["tid"]).lower() if isinstance(said.get("tid"), str) else None,
        # The user is ``sub``, which comes with ``openid``: stable for one user and this client id (the tokens are kept
        # for one client id). ``oid`` would need the ``profile`` scope, which June doesn't ask for.
        user=str(said["sub"]) if isinstance(said.get("sub"), str) and said["sub"] else None,
        audience=str(said["aud"]).lower() if isinstance(said.get("aud"), str) else None,
        id_token=bool(said),
    )


def refuses(found: Granted, client_id: str, *, tenant: str = "", pin: tuple[str, str] | None = None, first: bool = True) -> str | None:
    """Why a token answer isn't this account's, as a short word, or None when it is. ``tenant`` is the one the server's
    config names, ``pin`` the tenant and user kept from the first sign-in. ``first``: a code was traded, so the answer
    must say who signed in; a refresh may come without an ID token, and then only its scopes are checked."""
    if found.scopes != GRAPH_SCOPES:
        return "scopes"
    if found.id_token and found.audience != client_id.lower():
        return "audience"
    if first and (not found.id_token or not found.tenant or not found.user):
        return "who"
    if tenant and found.tenant and found.tenant != tenant:
        return "tenant"
    if pin is not None and ((found.tenant and found.tenant != pin[0]) or (found.user and found.user != pin[1])):
        return "account"
    return None


def graph_path(target: str) -> str | None:
    """The path and query of a Graph read June may make, or None. Only under the read paths, no dot segments, nothing
    encoded that could turn into one, and no other host."""
    if not target or any(not 0x21 <= ord(ch) <= 0x7E for ch in target):
        return None  # a space, a tab, a CR or LF, anything not plain printable ASCII: anywhere, the query too
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or parts.fragment or not target.startswith("/"):
        return None
    path = parts.path
    if unquote(path) != path or "//" in path:
        return None
    if path != ME and not any(path == base or path.startswith(base + "/") for base in READ_PATHS):
        return None
    if not all(_SEGMENT.fullmatch(segment) and segment not in (".", "..") for segment in path.strip("/").split("/")):
        return None
    return target


def https_to(host: str) -> http.client.HTTPConnection:
    import ssl

    return http.client.HTTPSConnection(host, 443, timeout=TIMEOUT, context=ssl.create_default_context())


def post_token(form: dict, tenant: str | None, connect: Callable[[str], http.client.HTTPConnection] = https_to) -> Granted:
    """Trade a code or a refresh token at Microsoft's token endpoint, over a connection to its sign-in host alone."""
    connection = connect(LOGIN_HOST)
    try:
        connection.request(
            "POST", token_path(tenant), body=urlencode(form).encode(),
            headers={"content-type": "application/x-www-form-urlencoded", "accept": "application/json"},
        )
        response = connection.getresponse()
        raw = response.read(1_000_000)
        return granted(response.status, raw, form.get("grant_type", ""))
    except (OSError, http.client.HTTPException) as problem:
        raise MicrosoftError("later", type(problem).__name__) from None
    finally:
        connection.close()

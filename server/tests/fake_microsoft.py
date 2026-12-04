"""A stand-in for Microsoft's sign-in, in this process: no sockets, no real hosts (issue 391).

It answers through ``httpx2.MockTransport``: hand ``ms.transport`` to June's token client. Only the token endpoint is
reached over it. The sign-in page is never fetched: a test reads the address June built and "signs in" with
``ms.sign_in(url)``, which gives back what the phone's sheet would catch at ``june://oauth/callback``.

Everything here is invented: the client id, the tenants, the users and the tokens. Microsoft's error descriptions here
name the tenant and the user on purpose, as real ones can, so a test can check that none of it reaches a log.

    ms = FakeMicrosoft()
    back = ms.sign_in(url)            # {"state": ..., "code": ...} or {"state": ..., "error": ...}
    ms.fail_next("invalid_grant", 700082)
    ms.hits                           # every request: (method, host, path, sorted form keys)
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx2

from june_keys.microsoft import GRAPH_HOST

CLIENT_ID = "0e0e0e0e-1111-4222-8333-444455556666"
TENANT = "7a7a7a7a-0000-4000-8000-000000000001"
OTHER_TENANT = "7a7a7a7a-0000-4000-8000-000000000002"
USER = "5b5b5b5b-0000-4000-8000-000000000001"
OTHER_USER = "5b5b5b5b-0000-4000-8000-000000000002"
REDIRECT = "june://oauth/callback"
LOGIN = "login.microsoftonline.com"
# What Microsoft answers for June's scopes: OpenID's own, and Graph's in their long form.
GRANTED = "openid profile email offline_access " + " ".join(
    f"https://graph.microsoft.com/{scope}" for scope in ("User.Read", "Mail.Read", "Calendars.Read", "Contacts.Read")
)
CODE_SECONDS = 600


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def subject(user: str) -> str:
    """The ``sub`` Microsoft gives a user for one client id: the same each time, and another for another client."""
    return _b64(hashlib.sha256(f"{CLIENT_ID}:{user}".encode()).digest())


def id_token(tenant: str, user: str, scope: str = "", audience: str = CLIENT_ID) -> str:
    """An unsigned ID token, as June reads one: header, claims, signature. As Microsoft documents it, ``oid`` (and the
    names) come only with the ``profile`` scope; ``tid`` and ``sub`` always do."""
    claims = {"aud": audience, "iss": f"https://{LOGIN}/{tenant}/v2.0", "tid": tenant, "sub": subject(user), "ver": "2.0"}
    if "profile" in scope.split():
        claims |= {"oid": user, "name": "Sam Example", "preferred_username": "sam"}
    return ".".join((_b64(b'{"alg":"none"}'), _b64(json.dumps(claims).encode()), _b64(b"sig")))


class FakeMicrosoft:
    def __init__(self) -> None:
        self.consent = "user"  # "user": the owner may accept; "admin_required": Microsoft wants an admin; "declined"
        self.tenant, self.user = TENANT, USER  # who signs in on the page
        self.grant_scopes = GRANTED
        self.expires_in = 3600
        self.rotate = True  # a refresh gives a new refresh token, and the old one stops working
        self.audience = CLIENT_ID  # whom the ID tokens are made for
        self.access: set[str] = set()  # access tokens Graph takes
        self.graph: list[tuple[str, str, bool]] = []  # every Graph request: (method, path and query, had a token Graph takes)
        self.reject_next_token = False  # Graph turns down the next token once (401), as after a revoke
        self.graph_answer: tuple | None = None  # (status, json, headers): what Graph answers for /v1.0/me instead
        self.big = b"From: someone\r\nSubject: big\r\n\r\n" + b"x" * 100_000
        self.mailbox: dict[str, list[tuple[str, dt.datetime, bytes]]] = {}  # folder -> (immutable id, received, MIME)
        self.page_size = 50  # what a mail listing answers at most, before its @odata.nextLink
        self.next_host = GRAPH_HOST  # the host a @odata.nextLink names (another one: June must not follow it)
        self.throttle = 0  # mail requests answered 429 with Retry-After first
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: dict[str, tuple[str, str]] = {}  # still good -> (tenant, user)
        self.issued: list[str] = []  # every token handed out: none may reach a log
        self.failures: list[tuple[int, str, int]] = []
        self.hits: list[tuple[str, str, str, list[str]]] = []
        self.forms: list[dict] = []
        self.authorized: list[dict] = []  # the sign-in addresses June built, read
        self.refreshes = 0
        self.gate: threading.Event | None = None  # for Keys: set it, and a request to Microsoft waits for it
        self.parked = threading.Event()  # set when a request is waiting on ``gate``
        self.code_holds: dict[str, object] = {}  # a code's own hold: its trade waits on it (asyncio.Event, or threading.Event for Keys)
        self.hold: asyncio.Event | None = None  # set it, and the token endpoint waits for it before answering
        self.waiting: asyncio.Event | None = None  # set by the fake when a request is waiting on ``hold``
        self.transport = httpx2.MockTransport(self.answer)

    def code_of(self, content: bytes) -> str:
        return (parse_qs(content.decode(errors="replace")).get("code") or [""])[0]

    async def answer(self, request: httpx2.Request) -> httpx2.Response:
        if (held := self.code_holds.get(self.code_of(request.content))) is not None:
            await held.wait()
        if self.hold is not None:
            if self.waiting is not None:
                self.waiting.set()
            await self.hold.wait()
        return self.handle(request)

    # --- the page ---

    def sign_in(self, url: str) -> dict:
        """Open the sign-in address as the phone would, and say where Microsoft sends you back."""
        parts = urlsplit(url)
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        assert parts.scheme == "https" and parts.hostname == LOGIN, "June sent the phone somewhere else"
        assert query["client_id"] == CLIENT_ID and query["redirect_uri"] == REDIRECT
        assert query["code_challenge_method"] == "S256" and query["response_type"] == "code"
        self.authorized.append({"path": parts.path, **query})
        if self.consent != "user":
            return {"state": query["state"], "error": "access_denied"}
        code = "code-" + secrets.token_hex(8)
        self.codes[code] = {
            "challenge": query["code_challenge"], "client_id": query["client_id"], "redirect": query["redirect_uri"],
            "tenant": self.tenant, "user": self.user, "at": time.monotonic(), "used": False, "scope": query.get("scope", ""),
        }
        return {"state": query["state"], "code": code}

    def fail_next(self, error: str, number: int = 0, status: int = 400) -> None:
        self.failures.append((status, error, number))

    # --- the token endpoint ---

    def _error(self, status: int, error: str, number: int = 0, tenant: str = TENANT, user: str = USER) -> httpx2.Response:
        described = f"AADSTS{number}: it didn't work for user {user} in tenant {tenant}. Trace ID: {secrets.token_hex(8)}"
        return httpx2.Response(status, json={"error": error, "error_description": described, "error_codes": [number] if number else []})

    def _tokens(self, tenant: str, user: str, scope: str = "") -> httpx2.Response:
        access, refresh = "at-" + secrets.token_hex(12), "rt-" + secrets.token_hex(12)
        self.issued += [access, refresh]
        self.access.add(access)
        self.refresh_tokens[refresh] = (tenant, user)
        return httpx2.Response(200, json={
            "token_type": "Bearer", "scope": self.grant_scopes, "expires_in": self.expires_in, "ext_expires_in": self.expires_in,
            "access_token": access, "refresh_token": refresh, "id_token": id_token(tenant, user, scope, self.audience),
        })

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "graph.microsoft.com":
            return self.read(request)
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        self.hits.append((request.method, request.url.host, request.url.path, sorted(form)))
        self.forms.append(form)
        segments = request.url.path.strip("/").split("/")
        if request.url.host != LOGIN or request.method != "POST" or segments[1:] != ["oauth2", "v2.0", "token"]:
            return httpx2.Response(404)
        if "client_secret" in form or "client_assertion" in form:
            return self._error(401, "invalid_client", 700025)  # a public client has no secret
        if form.get("client_id") != CLIENT_ID:
            return self._error(400, "unauthorized_client", 700016)
        if self.failures:
            status, error, number = self.failures.pop(0)
            return self._error(status, error, number)
        if form.get("grant_type") == "authorization_code":
            found = self.codes.get(form.get("code", ""))
            if found is None or found["used"] or time.monotonic() - found["at"] > CODE_SECONDS:
                return self._error(400, "invalid_grant", 54005)
            found["used"] = True
            verifier = form.get("code_verifier", "")
            if _b64(hashlib.sha256(verifier.encode()).digest()) != found["challenge"] or form.get("redirect_uri") != found["redirect"]:
                return self._error(400, "invalid_grant", 501481)
            return self._tokens(found["tenant"], found["user"], found["scope"])
        if form.get("grant_type") == "refresh_token":
            who = self.refresh_tokens.get(form.get("refresh_token", ""))
            if who is None:
                return self._error(400, "invalid_grant", 70008)
            tenant = segments[0]
            if tenant not in ("organizations", who[0]):
                return self._error(400, "invalid_grant", 50020, tenant=who[0], user=who[1])
            self.refreshes += 1
            if self.rotate:
                del self.refresh_tokens[form["refresh_token"]]
                return self._tokens(*who, form.get("scope", ""))
            access = "at-" + secrets.token_hex(12)
            self.issued.append(access)
            self.access.add(access)
            return httpx2.Response(200, json={
                "token_type": "Bearer", "scope": self.grant_scopes, "expires_in": self.expires_in, "access_token": access,
            })
        return self._error(400, "unsupported_grant_type", 70003)

    # --- Graph ---

    def read(self, request: httpx2.Request) -> httpx2.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        target = request.url.raw_path.decode()
        good = token in self.access
        self.graph.append((request.method, target, good))
        if request.method != "GET":
            return httpx2.Response(405)
        if not good or self.reject_next_token:
            self.reject_next_token = False
            return httpx2.Response(401, json={"error": {"code": "InvalidAuthenticationToken", "message": "Access token is empty."}})
        path = request.url.path
        if path == "/v1.0/me":
            if self.graph_answer is not None:
                status, body, headers = self.graph_answer
                return httpx2.Response(status, json=body, headers=headers)
            return httpx2.Response(200, json={"id": "me", "displayName": "Sam Example"})
        if self.throttle and path.startswith(("/v1.0/me/mailFolders/", "/v1.0/me/messages/")):
            self.throttle -= 1
            return httpx2.Response(429, json={"error": {"code": "TooManyRequests"}}, headers={"retry-after": "2"})
        if path.startswith("/v1.0/me/mailFolders/") and path.endswith("/messages"):
            return self._listing(request)
        if path.startswith("/v1.0/me/messages/") and path.endswith("/$value"):
            wanted = path.removeprefix("/v1.0/me/messages/").removesuffix("/$value")
            for kept in self.mailbox.values():
                for message_id, _, raw in kept:
                    if message_id == wanted:
                        return httpx2.Response(200, content=raw, headers={"content-type": "message/rfc822"})
            if self.mailbox:
                return httpx2.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
            return httpx2.Response(200, content=self.big, headers={"content-type": "message/rfc822"})
        return httpx2.Response(404, json={"error": {"code": "ResourceNotFound"}})


    def _listing(self, request: httpx2.Request) -> httpx2.Response:
        """A folder's messages received in the window ``$filter`` names, ``page_size`` at a time, newest first."""
        folder = request.url.path.split("/")[4]
        params = dict(request.url.params)
        found = re.findall(r"receivedDateTime (ge|lt) (\S+)", params.get("$filter", ""))
        since = before = None
        for op, value in found:
            at = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            since, before = (at, before) if op == "ge" else (since, at)
        items = [
            (i, at) for i, at, _ in self.mailbox.get(folder, [])
            if (since is None or at >= since) and (before is None or at < before)
        ]
        items.sort(key=lambda item: item[1], reverse=True)
        skip = int(params.get("$skip", "0"))
        page = items[skip : skip + self.page_size]
        body: dict = {"value": [{"id": i, "receivedDateTime": at.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")} for i, at in page]}
        if skip + self.page_size < len(items):
            raw = request.url.raw_path.decode().split("?", 1)
            query = "&".join(part for part in raw[1].split("&") if not part.startswith("$skip=")) if len(raw) > 1 else ""
            body["@odata.nextLink"] = f"https://{self.next_host}{raw[0]}?{query}&$skip={skip + self.page_size}"
        return httpx2.Response(200, json=body)

    def put(self, folder: str, message_id: str, received: dt.datetime, raw: bytes) -> None:
        self.mailbox.setdefault(folder, []).append((message_id, received, raw))


class FakeConnection:
    """What Keys gets for a host instead of an ``HTTPSConnection``: the same few calls, answered by the fake."""

    def __init__(self, ms: FakeMicrosoft, host: str) -> None:
        self.ms, self.host = ms, host
        self.answer: httpx2.Response | None = None

    def request(self, method, url, body=None, headers=None) -> None:
        if (held := self.ms.code_holds.get(self.ms.code_of(body or b""))) is not None:
            held.wait(10)
        if self.ms.gate is not None:
            self.ms.parked.set()
            self.ms.gate.wait(10)
        self.answer = self.ms.handle(httpx2.Request(method, f"https://{self.host}{url}", content=body or b"", headers=headers or {}))
        self._left = self.answer.content

    def getresponse(self):
        return self

    @property
    def status(self) -> int:
        return self.answer.status_code

    def getheader(self, name, default=None):
        return self.answer.headers.get(name, default)

    def getheaders(self):
        return list(self.answer.headers.items())

    def read(self, most=None) -> bytes:
        taken, self._left = (self._left, b"") if most is None else (self._left[:most], self._left[most:])
        return taken

    read1 = read

    def close(self) -> None:
        pass

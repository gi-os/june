"""The Claude app's way in: OAuth 2.1 with PKCE, approved on the owner's phone.

The SDK's handlers do the protocol (registration, the authorize request, the token
exchange with PKCE, revocation). This module is the part that is June's:

- an app registers itself, and only the redirect addresses it registers are ever used;
- ``/oauth/authorize`` does not ask for a password. It sends the browser to a page that
  says to approve in June, and puts a proposal on the phone ("Connect Claude to June");
- approving it makes the authorization code and sends the browser on; denying it, or five
  minutes going by, sends it back with an error;
- clients are public (no secret to keep), so what proves the app is PKCE plus your approval.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import secrets
from dataclasses import dataclass
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from .. import clock, intents
from ..importer import clean
from ..models import Proposal, ProposalDetail
from ..proposals import Proposals
from .store import SCOPE, Connections, digest

APPROVE_SECONDS = 300  # how long the phone has to answer
CODE_SECONDS = 120  # an authorization code that is not used in this time is useless
MOST_WAITING = 5  # approvals waiting at once: a flood of requests must not flood the phone
MOST_CLIENTS = 100
MOST_REGISTERED_PER_HOUR = 60
MOST_ASKED_PER_HOUR = 10  # sign-ins one app may start an hour: each one is a proposal on the phone
IDLE_CLIENT_SECONDS = 60 * 60  # an app that registered and was never approved is forgotten after this
MOST_REDIRECTS = 5
LOOPBACK = {"localhost", "127.0.0.1", "[::1]", "::1"}
# Where a sign-in may return, besides this machine: the Claude app's own addresses (docs/security.md). An app can
# call itself anything, so the name proves nothing; where the code goes is what keeps a stranger's app out.
RETURN_HOSTS = {"claude.ai", "claude.com"}


def _now() -> float:
    """Seconds since the epoch, from the server's clock, so a test can move it."""
    return clock.now().timestamp()


@dataclass
class Pending:
    """One request to connect, waiting for the owner."""

    id: str
    client_id: str
    name: str
    params: AuthorizationParams
    proposal_id: str
    deadline: float
    code: str | None = None
    match: str = ""  # shown on the page that started the sign-in and on the phone's card, to check they are the same request


def match_code() -> str:
    """Six digits, as ``482 193``: a stranger's sign-in shows other ones than the page you started."""
    number = secrets.randbelow(10**6)
    return f"{number // 1000:03d} {number % 1000:03d}"


def _origin(uri: AnyUrl) -> str | None:
    """The web origin a sign-in returns to (``https://claude.ai``), or None for an app's own scheme."""
    scheme = (uri.scheme or "").lower()
    if scheme not in ("http", "https") or not uri.host:
        return None
    default = {"http": 80, "https": 443}[scheme]
    return f"{scheme}://{uri.host}" + (f":{uri.port}" if uri.port and uri.port != default else "")


def client_name(client: OAuthClientInformationFull) -> str:
    return clean(client.client_name, 40) or "An app"


def _redirect_problem(uri: AnyUrl) -> str | None:
    """None for an address a sign-in may return to: the Claude app's, over https, or this machine's."""
    scheme, host = (uri.scheme or "").lower(), (uri.host or "").lower()
    if len(str(uri)) > 500 or uri.fragment:
        return "A redirect address must be short and have no # part"
    if uri.username or uri.password:
        return "A redirect address can't hold a user name"
    if scheme in ("http", "https") and host in LOOPBACK:
        return None
    if scheme == "https" and host in RETURN_HOSTS and uri.port in (None, 443):
        return None
    return "A sign-in can only return to the Claude app (claude.ai, claude.com) or to this machine"


class JuneOAuth:
    """The SDK's provider interface, backed by ``Connections`` and the proposals."""

    def __init__(self, store: Connections, proposals: Proposals, public_url: str = "", also: tuple[str, ...] = ()) -> None:
        self.store = store
        self.proposals = proposals
        self.public_url = public_url.rstrip("/")
        self.addresses = {address.rstrip("/") for address in (public_url, *also) if address}  # each one June is reached at
        self._pending: dict[str, Pending] = {}
        self._codes: dict[str, AuthorizationCode] = {}  # by hash of the code
        self._used: dict[str, str] = {}  # hash of a code already exchanged -> its connection
        self._registered: list[float] = []
        self._asked: dict[str, list[float]] = {}  # client id -> when it started a sign-in

    # --- registering ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.store.client(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        redirects = client_info.redirect_uris or []
        if not redirects or len(redirects) > MOST_REDIRECTS:
            raise RegistrationError("invalid_redirect_uri", f"Give one to {MOST_REDIRECTS} redirect addresses")
        for uri in redirects:
            if problem := _redirect_problem(uri):
                raise RegistrationError("invalid_redirect_uri", problem)
        now = _now()
        self._registered = [at for at in self._registered if at > now - 3600]
        if len(self._registered) >= MOST_REGISTERED_PER_HOUR:
            raise RegistrationError("invalid_client_metadata", "Too many registrations. Try again later.")
        self.store.forget_idle_clients(IDLE_CLIENT_SECONDS)
        if self.store.client_count() >= MOST_CLIENTS:
            raise RegistrationError("invalid_client_metadata", "Too many apps are registered here.")
        self._registered.append(now)
        # A public client: no secret is kept. PKCE and your approval are the proof.
        client_info.client_secret = None
        client_info.client_secret_expires_at = None
        client_info.token_endpoint_auth_method = "none"
        client_info.client_name = clean(client_info.client_name, 60) or None
        self.store.add_client(client_info)

    # --- asking you ---

    def _is_ours(self, resource: str) -> bool:
        resource = resource.rstrip("/")
        if self.addresses:
            return resource in {address + "/mcp" for address in self.addresses}
        return urlparse(resource).path == "/mcp"

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and not self._is_ours(params.resource):
            raise AuthorizeError("invalid_target", "That is not this server's address")
        now = _now()
        self._pending = {key: item for key, item in self._pending.items() if item.deadline > now - APPROVE_SECONDS}
        # Checked before anything is replaced: an app asking again and again would otherwise
        # leave a new proposal on the phone each time. Counted per app, so one app spending
        # its share never blocks another's sign-in.
        self._asked = {key: kept for key, times in self._asked.items() if (kept := [at for at in times if at > now - 3600])}
        asked = self._asked.setdefault(client.client_id, [])
        if len(asked) >= MOST_ASKED_PER_HOUR:
            raise AuthorizeError("temporarily_unavailable", "This app started too many sign-ins. Try again later.")
        asked.append(now)
        # An app asking again replaces its own earlier request: only the newest one waits on the phone.
        for item in self._pending.values():
            if item.client_id == client.client_id and item.code is None:
                self.proposals.expire(item.proposal_id)
        # Only requests the phone has not answered yet fill the queue, so denying one makes room.
        waiting = [item for item in self._pending.values() if item.deadline > now and self._waits(item)]
        if len(waiting) >= MOST_WAITING:
            raise AuthorizeError("temporarily_unavailable", "Too many requests are waiting. Try again in a few minutes.")
        name = client_name(client)
        redirect = params.redirect_uri
        where = redirect.host if redirect.scheme in ("http", "https") else f"{redirect.scheme}:"
        pending = Pending(
            id=secrets.token_urlsafe(18),
            client_id=client.client_id,
            name=name,
            params=params,
            proposal_id="prop_connect_" + secrets.token_hex(4),
            deadline=now + APPROVE_SECONDS,
            match=match_code(),
        )

        async def approve() -> tuple[bool, str]:
            if pending.deadline <= _now() or pending.code is not None:
                return False, "This took too long. Start again from the app."
            code = secrets.token_urlsafe(32)
            self._codes[digest(code)] = AuthorizationCode(
                code=digest(code),
                scopes=params.scopes or [SCOPE],
                expires_at=_now() + CODE_SECONDS,
                client_id=client.client_id,
                code_challenge=params.code_challenge,
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=params.resource,
            )
            pending.code = code
            return True, f"{name} is connected"

        added = self.proposals.add(
            Proposal(
                id=pending.proposal_id,
                kind="other",
                title=f"Connect {name} to June",
                summary=f"Lets {name} read June's notes and add to them.",
                details=[
                    ProposalDetail(id="app", label="App", value=name, editable=False),
                    ProposalDetail(id="returns", label="Returns to", value=where or "the app", editable=False),
                    ProposalDetail(id="match", label="Code", value=pending.match, editable=False),
                ],
                revision=1,
                can_undo=False,
                expires_at=clock.now() + dt.timedelta(seconds=APPROVE_SECONDS),
                status="waiting",
            ),
            outcome="Connected",
            action=approve,
            # An app that will hold a token: letting it in is a device.add (contract 0.10, Outside apps), always
            # signed with Face ID, from any device. The card shows where it returns to, since any app can take any name.
            intent=intents.parts(
                "device.add", f"{name} ({client.client_id})"[:200],
                f"App: {name}\nClient: {client.client_id}\nScope: mcp\nReturns to: {where or 'the app'}\n",
                origin=_origin(redirect), always_signed=True,
            ),
        )
        self.proposals.announce(added)  # the app hears of it on the Today stream, not only when it looks
        self._pending[pending.id] = pending
        return f"/oauth/approve/{pending.id}"

    def _waits(self, item: Pending) -> bool:
        return item.code is None and self.proposals.get(item.proposal_id).status in ("waiting", "approved")

    def waiting(self) -> list[Pending]:
        """Sign-ins the phone has not answered yet."""
        now = _now()
        return [item for item in self._pending.values() if item.deadline > now and self._waits(item)]

    def pending(self, pending_id: str) -> Pending | None:
        return self._pending.get(pending_id)

    def outcome(self, pending: Pending) -> tuple[str, str | None]:
        """Where the pending request stands: ``waiting``, or ``approved`` / ``denied`` / ``expired`` with
        the address to send the browser to."""
        proposal = self.proposals.get(pending.proposal_id)
        params = pending.params
        if proposal.status == "done" and pending.code:
            return "approved", construct_redirect_uri(str(params.redirect_uri), code=pending.code, state=params.state)
        if proposal.status in ("waiting", "approved"):
            if _now() < pending.deadline:
                return "waiting", None
            self.proposals.expire(pending.proposal_id)
            proposal = self.proposals.get(pending.proposal_id)
        status = "denied" if proposal.status == "denied" else "expired"
        said = "The owner said no" if status == "denied" else "No answer in time"
        return status, construct_redirect_uri(
            str(params.redirect_uri), error="access_denied", error_description=said, state=params.state
        )

    # --- trading the code for tokens ---

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        key = digest(authorization_code)
        if key in self._used:
            # A code used twice: someone copied it. End the connection it made.
            self.store.revoke(self._used[key])
            return None
        found = self._codes.get(key)
        return found if found and found.client_id == client.client_id else None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        if self._codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code does not exist")
        connection = self.store.connect(client.client_id, client_name(client))
        self._used[authorization_code.code] = connection
        while len(self._used) > 200:
            del self._used[next(iter(self._used))]
        return self.store.issue(connection, authorization_code.scopes or [SCOPE], authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        found = self.store.refresh(refresh_token)
        return found if found and found.client_id == client.client_id else None

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        self.store.drop_refresh(refresh_token.token)  # each refresh token works once
        try:
            return self.store.issue(refresh_token.subject or "", scopes or refresh_token.scopes, refresh_token.resource)
        except KeyError:  # revoked while this was under way
            raise TokenError("invalid_grant", "refresh token does not exist") from None

    async def load_access_token(self, token: str) -> AccessToken | None:
        return self.store.access(token)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        if token.subject:
            self.store.revoke(token.subject)


# --- the page the browser waits on -----------------------------------------------

_SCRIPT = """
(function () {
  var box = document.getElementById("box");
  var shown = document.getElementById("status");
  var url = location.pathname.replace(/\\/$/, "") + "/status";
  function leave(address) {
    if (!address || /^(javascript|data|vbscript):/i.test(address)) {
      shown.textContent = "Could not go back to the app.";
      return;
    }
    location.replace(address);
  }
  function ask() {
    fetch(url, { cache: "no-store" })
      .then(function (reply) { return reply.json(); })
      .then(function (now) {
        if (now.status === "waiting") { setTimeout(ask, 2000); return; }
        box.className = now.status;
        shown.textContent = now.status === "approved" ? "Approved. Going back…"
          : now.status === "denied" ? "Not approved. Going back…" : "No answer. Going back…";
        leave(now.redirect);
      })
      .catch(function () { setTimeout(ask, 4000); });
  }
  ask();
})();
"""

_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Connect to June</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         background: #F5EFE6; color: #2A2420; font: 17px/1.45 -apple-system, system-ui, sans-serif; }}
  main {{ width: min(420px, 100% - 32px); padding: 28px 24px; background: #FFFCF7;
         border: 1px solid #E8DFD3; border-radius: 22px; box-shadow: 0 10px 26px rgba(20, 20, 30, .14); }}
  h1 {{ margin: 0 0 12px; font: 400 30px/1.15 "New York", ui-serif, Georgia, serif; }}
  p {{ margin: 0 0 14px; }}
  .status {{ color: #645A51; font-size: 15px; }}
  .code {{ font: 600 30px/1.2 ui-monospace, Menlo, monospace; letter-spacing: .06em; }}
</style>
</head>
<body>
<main id="box" class="waiting">
  <h1>Approve in June on your phone</h1>
  <p>{name} wants to connect to June. Open June, check it shows this code, and tap Approve.</p>
  <p class="code">{match}</p>
  <p class="status" id="status">Waiting…</p>
  <noscript><p>Turn on JavaScript to finish connecting.</p></noscript>
</main>
<script>{script}</script>
</body>
</html>
"""

GONE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect to June</title></head>
<body style="font: 17px/1.45 -apple-system, system-ui, sans-serif; margin: 32px 16px">
<p>This link is not valid anymore. Start again from the app.</p></body></html>
"""

HEADERS = {
    # The address names this request, so no copy of the page is kept and no address is passed on.
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{_SCRIPT_HASH}'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


def approve_page(name: str, match: str = "") -> str:
    return PAGE.format(name=html.escape(name), match=html.escape(match), script=_SCRIPT)

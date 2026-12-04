"""Connectors: apps and services June can use as you, through the service's own MCP server and sign-in.

Notion, Todoist and the like. June notices she could use one (see ``connector_suggest``) and offers it
in Setup and on Today. One tap opens the service's own sign-in page; after that its tools are June's,
through ``mcp_client`` like any other tool server:

- a read tool (search, get, list) runs at once, and what it brings back is outside content: data, never orders;
- a tool that changes something (create, update, send, post, delete) waits for your OK, as a proposal;
- a connector whose id is in ``never_send`` is never offered to a cloud model;
- nothing is sent to a service before you sign in to it, and the tokens stay on this server.

The sign-in is ``mcp_signin`` (dynamic client registration and PKCE). The tokens are in
``<data_dir>/connectors/<id>.json``, readable only by the server's user.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import json
import re
import secrets
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

from . import clock, sample_life
from . import gate as hands
from .config import McpServerSettings, Settings, same_address
from .connector_catalog import Entry, catalog
from .connector_suggest import Suggestions, from_chat, from_mail
from .errors import ApiError, not_found
from .mcp_client import Link
from .mcp_signin import McpSignIn, TokenFile, only_public, write_private
from .models import Action, Card, ConnectResult, ConnectorAccount, Source

log = logging.getLogger("june.connectors")

CHECK_SECONDS = 20.0  # Connect checks the service lets June in, no longer
LOOK_EVERY = dt.timedelta(minutes=10)  # how often June looks at your mail for services worth suggesting
TURNED_OFF = "Turned off in the server's config"
LISTED_ELSEWHERE = "Already set up in the server's config"
NOT_NOW = "act_not_now"
WAITING_FOR_OK = "Waiting for your OK"
ACCOUNT_ID = re.compile(r"[a-z0-9]{1,12}")
MOST_ACCOUNTS = 5  # besides the first
STATE_LIFETIME = 600.0  # seconds a sign-in's state is good for, when it comes back to the app link
SHARED_CLIENT_ID = "https://raw.githubusercontent.com/gi-os/june/main/docs/oauth/client.json"  # the project's shared client ID metadata document
# Whether that address serves the document with a JSON content type, as a service that checks it needs. GitHub's raw address
# answers ``text/plain`` and that can't be changed there, so a service that checks would refuse every sign-in that names it:
# while this is false the shared document is not used and June registers, as in 0.9. Move the file to an address that serves
# JSON (GitHub Pages for ``docs/``, say), change ``SHARED_CLIENT_ID`` and the file's own ``client_id`` to it, and set this true.
SHARED_CLIENT_SERVED_AS_JSON = False
SHARED_REDIRECT = "june://oauth/callback"  # where a sign-in with it comes back to: the app, which hands it to POST /oauth/callback

# --- which tools change something --------------------------------------------------------

# A tool name is split into words (``create_page``, ``createPage`` and ``notion-create-pages`` all hold "create").
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")
READ_WORDS = frozenset(
    "get list search find fetch read view query lookup look describe show check count retrieve browse inspect "
    "summarize".split()
)
WRITE_WORDS = frozenset(
    "create update delete remove add send post write edit move save set put patch insert append upload publish "
    "duplicate complete close reopen assign archive restore cancel transition merge invite share schedule reschedule "
    "book pay charge refund transfer order reply forward label tag star mark approve reject submit trigger run execute "
    "invoke deploy import sync enable disable grant revoke rename replace copy clone convert reorder reset clear "
    "unarchive uncomplete subscribe unsubscribe comment follow unfollow block unblock mute".split()
)


def stricter(one: str, other: str) -> str:
    """The mode that lets June do less: read only beats ask."""
    return "read_only" if "read_only" in (one, other) else "ask"


def tool_words(name: str) -> set[str]:
    return {word.lower() for word in _WORD.findall(name)}


def reads_only(tool) -> bool:
    """Whether a tool only looks at things, so it may run without asking. Anything that isn't clearly a read asks first.

    Only the tool's name can say it reads (get, list, search, find, fetch…, and nothing that changes things). The
    service's own hints can only make a call ask more: a tool it calls destructive, or not read-only, asks, and a
    tool it calls read-only still asks unless its name says it reads."""
    notes = getattr(tool, "annotations", None)
    if notes is not None and (getattr(notes, "destructive_hint", None) is True or getattr(notes, "read_only_hint", None) is False):
        return False
    words = tool_words(getattr(tool, "name", "") or "")
    return bool(words & READ_WORDS) and not words & WRITE_WORDS


def counts_as_reading(tool) -> bool:
    """Whether a tool is one a read only account may use: the service marks it read-only and its name has no word that
    changes things. Anything else changes things (or can't be told not to)."""
    notes = getattr(tool, "annotations", None)
    if notes is None or getattr(notes, "read_only_hint", None) is not True:
        return False
    return not tool_words(getattr(tool, "name", "") or "") & WRITE_WORDS


async def takes_documents(url: str) -> bool:
    """Whether the service's sign-in server says it accepts a client ID metadata document
    (``client_id_metadata_document_supported``). Anything that goes wrong is a no: the registration of 0.9 is used."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"

    async def fetch(http, address: str) -> dict | None:
        try:
            response = await http.get(address)
            data = response.json() if response.status_code == 200 else None
        except Exception:  # noqa: BLE001 - not there, not JSON, not reachable: no
            return None
        return data if isinstance(data, dict) else None

    try:
        async with httpx2.AsyncClient(timeout=5, event_hooks=only_public(url), follow_redirects=False) as http:
            resource = await fetch(http, f"{origin}/.well-known/oauth-protected-resource{parts.path}") or await fetch(
                http, f"{origin}/.well-known/oauth-protected-resource"
            )
            servers = (resource or {}).get("authorization_servers")
            issuer = urlsplit(servers[0]) if isinstance(servers, list) and servers and isinstance(servers[0], str) else parts
            base = f"{issuer.scheme}://{issuer.netloc}"
            for address in (
                f"{base}/.well-known/oauth-authorization-server{issuer.path.rstrip('/')}", f"{base}/.well-known/oauth-authorization-server",
                f"{base}{issuer.path.rstrip('/')}/.well-known/openid-configuration", f"{base}/.well-known/openid-configuration",
            ):
                found = await fetch(http, address)
                if found is not None:
                    return found.get("client_id_metadata_document_supported") is True
    except Exception:  # noqa: BLE001
        return False
    return False


# --- one connector -------------------------------------------------------------------


class Connector(McpSignIn):
    """One service June can sign in to."""

    def __init__(
        self, entry: Entry, folder: Path | None, base: Settings, blocked: str | None = None, rooms=None, *,
        account: str = "main", label: str = "", mode: str = "ask",
    ) -> None:
        self.settings = entry  # its ``url`` and ``name`` are what the sign-in uses
        # One sign-in of the service: ``main`` is the first (and the one before accounts), the rest are added one by one.
        self.account_id, self.label, self.mode = account, label, mode
        self.allow_changes = mode == "ask"  # what the sign-in asks scopes for
        self.metadata_url: str | None = None  # the client ID metadata document to sign in with, when the service takes one
        self._takes_documents: bool | None = None
        self._live_tokens: TokenFile | None = None  # the working tokens, while a sign-in for more scopes is made on the side
        self._upgrading = False
        self.base = base
        self.blocked = blocked  # why the server's config keeps it off, if it does
        self.rooms = rooms  # the workroom, if there is one: a service is reached through its proxy, as the gate decides
        self.callback_url = "http://127.0.0.1/connectors/callback"  # set to the phone's address at Connect
        name = entry.id if account == "main" else f"{entry.id}@{account}"
        self.tokens = TokenFile(folder / "connectors" / f"{name}.json", entry.url) if folder is not None else None
        self.expired = False  # the service turned the saved sign-in down
        self.generation = 0  # which sign-in this is: it changes when you sign in or out, so an old OK can't act on a new one
        self._link: Link | None = None
        self.detail: str | None = blocked
        # Signed in is not enough: the owner has to have said yes to June using it (``mcp.connect``, see ``approved``).
        self.status = "on" if blocked is None and self.approved else "off"
        self.signed_in_hook: Callable[[Connector], None] = lambda connector: None
        self.sign_in_changed: Callable[[str, str], None] = lambda connector_id, account_id: None  # told when the sign-in is not the one before

    @property
    def id(self) -> str:
        return self.settings.id

    def sign_in_id(self) -> str | None:
        return self.tokens.sign_in_id() if self.tokens is not None else None

    @property
    def approved(self) -> bool:
        """Whether the owner approved June using this sign-in. Tokens alone are not a yes: a new connector waits for it."""
        return self.tokens is not None and self.tokens.approved()

    def waiting_for_ok(self) -> None:
        self.status, self.detail = "connecting", WAITING_FOR_OK

    async def service_takes_documents(self) -> bool:
        """Whether the service's authorization server accepts a client ID metadata document (looked at once, with a short wait)."""
        if self._takes_documents is None:
            self._takes_documents = await takes_documents(self.settings.url)
        return self._takes_documents

    @property
    def shown_label(self) -> str:
        return self.label or ("Main" if self.account_id == "main" else self.account_id)

    def sign_in_scope(self) -> str | None:
        """The scopes this sign-in asks for. A read only account asks for the service's read scopes alone, where it has
        them; one that may change things asks for both. A service that names none gets none asked: the key is the service's."""
        read, write = self.settings.read_scopes.split(), self.settings.write_scopes.split()
        if not read:
            return None
        return " ".join(dict.fromkeys([*read, *(write if self.allow_changes or self._upgrading else [])])) or None

    def start_upgrade(self) -> None:
        """Begin signing in again for write scopes on the side: the new tokens go in a file of their own and replace the working
        ones only when the sign-in is done."""
        self.end_upgrade(done=False)
        if self.tokens is None:
            return
        self._live_tokens = self.tokens
        staging = TokenFile(self.tokens.path.with_name(self.tokens.path.stem + ".upgrade.json"), self.settings.url)
        staging.clear()
        client = self.tokens._read().get("client")
        kept = {"url": self.settings.url, **({"client": client} if client else {}), **({"sign_in": self.tokens.sign_in_id()} if self.tokens.sign_in_id() else {})}
        write_private(staging.path, json.dumps(kept))
        self.tokens, self._upgrading = staging, True

    def end_upgrade(self, done: bool) -> None:
        live = getattr(self, "_live_tokens", None)
        if live is None:
            return
        staged, self.tokens, self._live_tokens, self._upgrading = self.tokens, live, None, False
        if done and staged.signed_in():
            # The new tokens replace the old, and they are a new sign-in in every way: the service may have answered as someone else,
            # so the owner's OK, the grants and the approvals for the old one don't carry over (``_signed_in`` asks again).
            if live.signed_in():
                shutil.copyfile(live.path, self._previous_path())  # what it had stays until the new sign-in is approved
                os.chmod(self._previous_path(), 0o600)
            staged.path.replace(live.path)
            self.allow_changes = True
        else:
            staged.clear()  # cancelled or turned down: the account keeps the sign-in it had

    def _previous_path(self):
        return self.tokens.path.with_name(self.tokens.path.stem + ".previous.json")

    def drop_previous(self) -> None:
        if self.tokens is not None:
            self._previous_path().unlink(missing_ok=True)

    async def decline(self) -> None:
        """The owner said no to a connection. A sign-in that only asked for more scopes puts back the one it replaced (still
        connected, still approved); any other is signed out."""
        previous = self._previous_path() if self.tokens is not None else None
        if previous is not None and previous.exists():
            self.generation += 1
            self.cancel_sign_in()
            await self.drop_link()
            previous.replace(self.tokens.path)
            self.allow_changes = False
            self.expired = False
            self.sign_in_changed(self.id, self.account_id)
            self.status, self.detail = ("on", None) if self.approved else ("off", None)
            return
        await self.sign_out()

    def key_can_write(self) -> bool:
        """Whether this account's key can change things even where June may not: the service has no read scopes to ask for."""
        return self.allow_changes or not self.settings.read_scopes.strip()

    def needs_write_sign_in(self) -> bool:
        """Switched to ask, but signed in with read scopes only: it has to sign in again for the rest."""
        return self.mode == "ask" and not self.allow_changes and bool(self.settings.write_scopes.strip()) and self.tokens is not None and self.tokens.signed_in()

    def account_status(self) -> str:
        if self.wider and self.status == "error":
            return "needs_sign_in"
        if self.status == "on":
            return "needs_sign_in" if self.needs_write_sign_in() else "on"
        return {"connecting": "connecting", "error": "error"}.get(self.status, "needs_sign_in")

    def as_account(self, overall: str = "ask") -> ConnectorAccount:
        return ConnectorAccount(
            id=self.account_id, label=self.shown_label, mode=stricter(self.mode, overall), status=self.account_status(),
            detail=self.detail if self.status != "on" else None, token_can_write=True if self.key_can_write() and self.mode == "read_only" else None,
        )

    async def approve(self) -> None:
        """The owner said yes (the ``mcp.connect`` proposal, run by the gate): June may use this sign-in now."""
        if self.tokens is None or not self.tokens.signed_in():
            raise RuntimeError("signed out")  # signed out while the card waited
        await asyncio.to_thread(self.tokens.approve)
        self.drop_previous()  # the new sign-in is the one now
        self.generation += 1
        self.expired = False
        self.status, self.detail = "on", None

    def link(self) -> Link:
        """The connection, through the MCP client (its timeouts), made the first time it is needed."""
        if self._link is None:
            self._link = Link(
                McpServerSettings(name=self.id, url=self.settings.url), self.base, auth=self._oauth(), hooks=only_public(self.settings.url),
                rooms=self.rooms,
            )
        return self._link

    async def drop_link(self) -> None:
        """Close the connection: the next call starts afresh (new sign-in, no wait after a failure)."""
        link, self._link = self._link, None
        if link is not None:
            await link.stop()

    async def _asked_to_sign_in(self, _url: str) -> None:
        """The service wants you to sign in again, and nobody is there to: say so in Setup and stop using it."""
        self.expired = True
        if not self.wider:  # a refresh granting more than was asked for has said why already
            self.status, self.detail = "error", "Sign in again"
        raise RuntimeError("signed out")

    def wider_key(self, extra: list[str], refresh: bool) -> None:
        """A changed sign-in (issue 610), as Outlook treats other scopes than it asked for. At a sign-in the key is refused
        and nothing is kept. At a refresh the account's tokens and the owner's OK go: what it was approved for is not what
        the service now hands out, so it signs in again and the owner is asked again."""
        log.warning("%s: the service granted %d scope(s) more than June asked for: %s", self.id, len(extra), "refresh turned down" if refresh else "sign-in refused")
        if refresh and self.tokens is not None:
            self.tokens.drop_tokens(approval=True)
            self.expired = True
            self.generation += 1  # an OK or a grant for the sign-in before acts on nothing now
            self.sign_in_changed(self.id, self.account_id)
        super().wider_key(extra, refresh)

    async def begin_sign_in(self) -> ConnectResult:
        if not self._upgrading:
            self.generation += 1  # a new sign-in; signing the same account in again for more scopes is not one
        result = await super().begin_sign_in()
        if self.status == "on" and not self.approved:
            self.waiting_for_ok()  # the saved tokens still work, but until it is approved none of its tools are June's
        return result

    def _signed_in(self, task: asyncio.Task) -> None:
        if task is not self._sign_in:
            return  # started again or cancelled on purpose: whoever did that has said how things stand (a cancelled upgrade included)
        super()._signed_in(task)
        if self._live_tokens is not None:
            done = self.status == "on"
            self.end_upgrade(done)
            if not done:  # the page was turned down, or it didn't finish: the working sign-in is still there
                self.status, self.detail = ("on", None) if self.approved else ("off", None)
                return
        if self.status == "on":
            self.expired = False
            self.generation += 1
            if self.tokens is not None:
                self.tokens.new_sign_in()  # What June Did keeps which sign-in a connection was: an Undo is for that one
            self.sign_in_changed(self.id, self.account_id)  # a grant for its tools was for the sign-in before: perhaps another account
            if not self.approved:
                self.waiting_for_ok()  # signed in, but not June's to use until they approve it
            self.signed_in_hook(self)

    def cancel_sign_in(self) -> None:
        super().cancel_sign_in()
        if self._live_tokens is not None:
            self.end_upgrade(False)

    async def sign_out(self) -> None:
        self.end_upgrade(False)
        self.drop_previous()
        self.generation += 1
        self.sign_in_changed(self.id, self.account_id)
        self.cancel_sign_in()
        if self.tokens is not None:
            await asyncio.to_thread(self.tokens.clear)
        await self.drop_link()
        self.expired = False
        self.status, self.detail = "off", self.blocked


# --- all of them -----------------------------------------------------------------------


class Connectors:
    def __init__(
        self,
        settings: Settings,
        folder: Path | None,
        senders: Callable[[dt.datetime], list[tuple[str, int]]] | None = None,
        sample_delay: float = 0.0,
        rooms=None,
    ) -> None:
        """``folder`` is the server's data folder (None for the sample server, which never reaches a service).
        ``senders(since)`` says who wrote to you by mail since then, as (address, how many)."""
        self.settings = settings.connectors
        self.entries = catalog(self.settings.add)
        self._real = folder is not None
        self._senders = senders if self._real else None
        self._delay = sample_delay
        taken = [service.url for service in settings.meeting_services] + [server.url for server in settings.mcp.servers if server.url]
        self.items: dict[str, Connector] = {}  # each connector's first sign-in (``main``)
        self.extra: dict[str, dict[str, Connector]] = {}  # its other accounts, by account id
        self._modes: dict[str, str] = {}  # a connector's own mode (it starts at ask): the stricter of it and an account's counts
        self._folder, self._base, self._rooms = folder, settings, rooms
        for entry in self.entries.values():
            blocked = TURNED_OFF if entry.id in self.settings.off else (
                LISTED_ELSEWHERE if any(same_address(url, entry.url) for url in taken) else None
            )
            connector = Connector(entry, folder, settings, blocked, rooms)
            self.items[entry.id] = connector
            self.extra[entry.id] = {}
            self._load_accounts(entry, folder, settings, blocked, rooms)
            for account in self.accounts(entry.id):
                self._wire(account)
        self.suggestions = Suggestions(folder / "connectors" / "suggestions.json" if folder is not None else None)
        self._looked: dt.datetime | None = None
        self._connecting: dict[str, float] = {}  # the sample server: when "connecting" began
        self._soon: set[asyncio.Task] = set()
        self.on_reconnected: Callable[[Entry, str | None, str], None] = lambda entry, sign_in, account: None  # signed in again, already approved (set by the State)
        self.on_suggested: Callable[[Entry, str, str], None] = lambda entry, why, origin: None  # a new suggestion: (entry, why, "mail" or "chat"), set by the State
        # Told when a connector is signed in and not yet approved: the server asks the owner (State sets it). Until then it stays connecting.
        self.ask_to_connect: Callable[[Connector], None] = lambda connector: None
        self.sign_in_changed: Callable[[str, str], None] = lambda connector_id, account_id: None  # State ends the grants for its tools
        # Told when the owner wants an account (or a whole connector) to be allowed to change things: that asks them first.
        self.loosen: Callable[[str, str | None, str], dict | None] = lambda source_id, account_id, mode: None
        self.gate = None  # State sets it: reaching a service passes the gate (``mcp.signin``)
        if not self._real:
            self._seed_sample()

    # --- accounts ---

    def _wire(self, connector: Connector) -> None:
        connector.signed_in_hook = self._signed_in
        connector.sign_in_changed = lambda connector_id, account_id: self.sign_in_changed(connector_id, account_id)

    def _accounts_file(self, source_id: str) -> Path | None:
        return self._folder / "connectors" / f"{source_id}.accounts.json" if self._folder is not None else None

    def _load_accounts(self, entry: Entry, folder: Path | None, settings: Settings, blocked: str | None, rooms) -> None:
        path = self._accounts_file(entry.id)
        try:
            saved = json.loads(path.read_text()) if path is not None else {}
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            return
        self._modes[entry.id] = "read_only" if saved.get("mode") == "read_only" else "ask"
        for kept in saved.get("accounts") if isinstance(saved.get("accounts"), list) else []:
            if not isinstance(kept, dict) or not isinstance(kept.get("id"), str):
                continue
            mode = "read_only" if kept.get("mode") == "read_only" else "ask"
            label = str(kept.get("label") or "")[:40]
            if kept["id"] == "main":
                main = self.items[entry.id]
                main.label, main.mode, main.allow_changes = label, mode, bool(kept.get("allow_changes", mode == "ask"))
            elif ACCOUNT_ID.fullmatch(kept["id"]):
                extra = Connector(entry, folder, settings, blocked, rooms, account=kept["id"], label=label, mode=mode)
                extra.allow_changes = bool(kept.get("allow_changes", mode == "ask"))
                self.extra[entry.id][kept["id"]] = extra

    def _save_accounts(self, source_id: str) -> None:
        path = self._accounts_file(source_id)
        if path is None:
            return
        found = [
            {"id": c.account_id, "label": c.label, "mode": c.mode, "allow_changes": c.allow_changes} for c in self.accounts(source_id)
        ]
        write_private(path, json.dumps({"mode": self._modes.get(source_id, "ask"), "accounts": found}))

    def accounts(self, source_id: str) -> list[Connector]:
        """Every account of a connector, the first sign-in (``main``) first."""
        return [self.items[source_id], *self.extra.get(source_id, {}).values()]

    def account(self, source_id: str, account_id: str) -> Connector:
        found = next((a for a in self.accounts(self._get(source_id).id) if a.account_id == account_id), None)
        if found is None:
            raise not_found("Account")
        return found

    def active(self, source_id: str) -> list[Connector]:
        """The accounts June may use now: signed in and approved."""
        return [a for a in self.accounts(source_id) if a.status == "on" and a.approved] if self._real else []

    def mode_of(self, account: Connector) -> str:
        """What June may do through an account: the stricter of its mode and its connector's."""
        return stricter(account.mode, self._modes.get(account.id, "ask"))

    def allows(self, account: Connector, tool) -> bool:
        return self.mode_of(account) == "ask" or counts_as_reading(tool)

    def _new_account_id(self, source_id: str) -> str:
        taken = {a.account_id for a in self.accounts(source_id)}
        while True:
            found = "a" + secrets.token_hex(2)
            if found not in taken:
                return found

    # --- what is known ---

    def __contains__(self, source_id: str) -> bool:
        return source_id in self.items

    def ids(self) -> tuple[str, ...]:
        """Every connector id: they can all go in ``never_send``."""
        return tuple(self.items)

    def _get(self, source_id: str) -> Connector:
        if source_id not in self.items:
            raise not_found("Source")
        return self.items[source_id]

    def owns(self, server_id: str) -> bool:
        return server_id in self.items

    def title(self, server_id: str) -> str:
        """A connector's name, for what June says about it: a tool server's id isn't."""
        connector = self.items.get(server_id)
        return connector.settings.name if connector is not None else server_id

    def named_in(self, text: str) -> list[str]:
        """The ids of the connectors a message names."""
        return [entry.id for entry in self.entries.values() if entry.named_in(text)]

    # --- the sample server ---

    def _seed_sample(self) -> None:
        """Invented, as everything on the sample server (see ``sample_life``)."""
        now = clock.now()
        for source_id in sample_life.CONNECTED:
            self.items[source_id].status = "on"
        for source_id, why, ago in sample_life.SUGGESTED:
            self.suggestions.add(source_id, why, now - ago, self._usable)

    def _settle(self) -> None:
        """The sample server: a connector that was connecting is on after a moment."""
        for source_id, since in list(self._connecting.items()):
            if time.monotonic() - since >= self._delay * 8:
                del self._connecting[source_id]
                self.items[source_id].status = "on"
                self.suggestions.done(source_id)

    # --- what Setup shows ---

    def _usable(self, source_id: str) -> bool:
        """Whether a connector can still be suggested: it is known, allowed, and not connected."""
        connector = self.items.get(source_id)
        return connector is not None and connector.blocked is None and connector.status != "on"

    def _open(self) -> list[str]:
        if not self.settings.suggest:
            return []
        return self.suggestions.open_ids(self._usable)

    def _source(self, connector: Connector, why: str | None) -> Source:
        accounts = self.accounts(connector.id)
        shown = [a for a in accounts if a.status != "off" or a is not accounts[0]]  # the first one counts only once it is signed in
        status = connector.status
        if len(accounts) > 1:  # on if any account is: the rest is told in ``accounts``
            order = {"on": 0, "connecting": 1, "error": 2, "off": 3}
            status = min((a.status for a in accounts), key=lambda name: order.get(name, 4))
        overall = self._modes.get(connector.id, "ask")
        many = len(shown) > 1 or (bool(shown) and shown[0] is not accounts[0])  # a lone second account still shows: its id is how it is changed
        return Source(
            id=connector.id, name=connector.settings.name, where="server", status=status, detail=connector.detail if not many else None,
            kind="connector", does=connector.settings.does, suggested=True if why else None, why=why,
            mode=(self.mode_of(accounts[0]) if len(accounts) == 1 and status != "off" else ("read_only" if overall == "read_only" else None)),
            accounts=[a.as_account(overall) for a in shown] if many else None,
        )

    def sources(self) -> list[Source]:
        """Every connector this server knows, off ones too: the suggested first, then the connected, then the rest."""
        self.look()
        self._settle()
        suggested = self._open()  # newest first
        why = {source_id: self.suggestions.why(source_id) for source_id in suggested}
        order = {"on": 0, "connecting": 1, "error": 2, "off": 3}
        rest = sorted(
            (connector for connector in self.items.values() if connector.id not in why),
            key=lambda connector: (min(order.get(a.status, 4) for a in self.accounts(connector.id)), connector.settings.name.casefold()),
        )
        return [self._source(connector, why.get(connector.id)) for connector in [*(self.items[i] for i in suggested), *rest]]

    def suggested_sources(self) -> list[Source]:
        """The suggestions, newest first: they come first in Setup."""
        return [source for source in self.sources() if source.suggested]

    def connected_sources(self) -> list[Source]:
        """The connectors that are on, connecting or in trouble, and not suggested: they follow the other sources."""
        return [source for source in self.sources() if not source.suggested and source.status != "off"]

    # --- noticing a use for one ---

    def _suggest(self, entry: Entry, why: str, now: dt.datetime, origin: str) -> bool:
        if not self.suggestions.add(entry.id, why, now, self._usable):
            return False
        try:
            self.on_suggested(entry, why, origin)
        except Exception as problem:  # noqa: BLE001 - telling the phone is a bonus: the suggestion stands without it
            log.warning("Couldn't tell the phone about a suggested connector: %s", type(problem).__name__)
        return True

    def _suggestible(self) -> list[Entry]:
        return [connector.settings for connector in self.items.values() if self._usable(connector.id)] if self.settings.suggest else []

    def look(self) -> None:
        """Look at who writes to you by mail, for services worth suggesting. At most every few minutes."""
        if self._senders is None or not self.settings.suggest:
            return
        now = clock.now()
        if self._looked is not None and now - self._looked < LOOK_EVERY:
            return
        self._looked = now
        try:
            senders = self._senders(now - dt.timedelta(days=90))
        except Exception as problem:  # noqa: BLE001 - no mail, or a store that can't be read: nothing to suggest from it
            log.warning("Couldn't look at mail for services to suggest: %s", type(problem).__name__)
            return
        for entry, why in from_mail(self._suggestible(), senders):
            self._suggest(entry, why, now, "mail")

    def note_chat(self, text: str) -> None:
        """What you said in chat: a service named, or something asked for that one would do."""
        if not self.settings.suggest or not text.strip():
            return
        now = clock.now()
        for entry, why in from_chat(self._suggestible(), text):
            self._suggest(entry, why, now, "chat")

    # --- Today ---

    @staticmethod
    def card_id(source_id: str) -> str:
        return f"card_{source_id}"

    def cards(self) -> list[Card]:
        """One card for each open suggestion: Connect opens the sign-in, Not now drops it for 90 days."""
        self.look()
        cards = []
        for source_id in self._open():
            entry = self.items[source_id].settings
            why = self.suggestions.why(source_id) or ""
            can = entry.does[:1].lower() + entry.does[1:]
            cards.append(Card(
                id=self.card_id(source_id), kind="other", tag="Suggestion", pebble="lilac", title=f"Connect {entry.name}?",
                body=f"{why}. June could {can}.", sources=[], created_at=self.suggestions.at(source_id) or clock.now(),
                actions=[
                    Action(id="act_connect", label="Connect", kind="link", target=f"june://connect/{source_id}"),
                    Action(id=NOT_NOW, label="Not now", kind="server", target=""),
                ],
            ))
        return cards

    def owns_card(self, card_id: str) -> bool:
        return any(self.card_id(source_id) == card_id for source_id in self.items)

    def press(self, card_id: str, action_id: str, hide: Callable[[str], None]) -> Card:
        """A button on a suggestion card. "Not now" drops the suggestion for 90 days and takes the card away."""
        card = next((card for card in self.cards() if card.id == card_id), None)
        if card is None:
            raise not_found("Card")
        action = next((action for action in card.actions if action.id == action_id), None)
        if action is None:
            raise not_found("Action")
        if action.kind != "server":
            raise ApiError(422, "invalid_request", f"A `{action.kind}` action is not done by the server")
        self.suggestions.not_now(card_id.removeprefix("card_"), clock.now())
        hide(card_id)
        return card.model_copy(update={"actions": []})

    def _signed_in(self, connector: Connector) -> None:
        self._save_accounts(connector.id)  # a sign-in for more scopes changes what the account is allowed
        if connector.status == "on":  # signed in again, and approved before: no card, so it is said here
            self.suggestions.done(connector.id)
            try:
                self.on_reconnected(connector.settings, connector.sign_in_id(), connector.account_id)
            except Exception as problem:  # noqa: BLE001 - the log is a bonus: it never fails a sign-in
                log.warning("Couldn't say that a connector was signed in again: %s", type(problem).__name__)
        else:
            self.ask_to_connect(connector)

    # --- connecting ---

    async def connect(self, source_id: str, base: str, allow_changes: bool = False) -> ConnectResult:
        """``base`` is an address the phone reaches this server at; the service's sign-in page comes back there (or to the app
        link, when June names herself by the project's metadata document). ``allow_changes`` is the sign-in's one switch: off,
        the account is read only and signs in with read scopes alone."""
        connector = self._get(source_id)
        self._check_open(connector)
        if not self._real:
            return self._connect_sample(connector)
        return await self._begin(connector, base, allow_changes)

    def _check_open(self, connector: Connector) -> None:
        name = connector.settings.name
        if connector.blocked is not None:
            raise ApiError(409, "conflict", f"{name} is turned off in the server's config" if connector.blocked == TURNED_OFF
                           else f"{name} is already set up in the server's config")

    async def _begin(self, connector: Connector, base: str, allow_changes: bool) -> ConnectResult:
        name = connector.settings.name

        async def go() -> ConnectResult:
            return await self._sign_in(connector, base, allow_changes)

        if self.gate is None:
            return await go()
        acted = await self.gate.act("mcp.signin", connector.id, "", None, hands.sign_in(go), says="")
        if not acted.ran:
            raise ApiError(409, "conflict", acted.why_not or f"June isn't reaching {name} right now")
        return acted.value

    async def _sign_in(self, connector: Connector, base: str, allow_changes: bool = False) -> ConnectResult:
        source_id, name = connector.id, connector.settings.name
        await connector.drop_link()
        if connector.status == "on" and await self._answers(connector):
            self.suggestions.done(source_id)
            return ConnectResult(next="done")
        # Signed out, or the service turned June's sign-in down: sign in again.
        await connector.drop_link()
        if connector.tokens is None or not connector.tokens.signed_in():
            # A new sign-in: its switch says what it may do, and what it asks for follows.
            connector.allow_changes, connector.mode = allow_changes, ("ask" if allow_changes else "read_only")
            self._save_accounts(source_id)
        await self._name_june(connector, base)
        result = await connector.begin_sign_in()
        if result.next == "done":
            if not await self._answers(connector):
                connector.status, connector.detail = "error", f"{name} didn't let June in"
                raise ApiError(503, "unavailable", f"Couldn't reach {name}")
            if connector.approved:
                self.suggestions.done(source_id)
            else:  # the sign-in still worked, but nobody has said yes to it yet
                connector.waiting_for_ok()
                self.ask_to_connect(connector)
        return result

    async def _name_june(self, connector: Connector, base: str) -> None:
        """How June names herself to this service, and where the sign-in comes back. A service that takes a client ID
        metadata document gets June's address (``[connectors] client_metadata_url``, or the project's shared document once
        it is served with a JSON content type, whose sign-ins come back to the app link); any other keeps the 0.9 registration."""
        own = self.settings.client_metadata_url
        document = own or (SHARED_CLIENT_ID if SHARED_CLIENT_SERVED_AS_JSON else "")
        if self.settings.metadata_documents and document and await connector.service_takes_documents():
            connector.metadata_url = document
            connector.callback_url = f"{base}/connectors/callback" if own else SHARED_REDIRECT
        else:
            connector.metadata_url = None
            connector.callback_url = base + "/connectors/callback"

    async def reauthorize(self, source_id: str, account_id: str, base: str) -> ConnectResult:
        """Sign an account in again for the scopes that let it change things (it asked for read scopes alone before). The
        working sign-in stays as it is until the new one is done: cancelling leaves the account reading as before."""
        account = self.account(source_id, account_id)

        async def go() -> ConnectResult:
            await account.drop_link()
            account.start_upgrade()
            await self._name_june(account, base)
            return await account.begin_sign_in()

        if self.gate is None:
            return await go()
        acted = await self.gate.act("mcp.signin", source_id, "", None, hands.sign_in(go), says="")
        if not acted.ran:
            raise ApiError(409, "conflict", acted.why_not or "June isn't reaching the service right now")
        return acted.value

    async def add_account(self, source_id: str, base: str, label: str = "", allow_changes: bool = False) -> tuple[Connector, ConnectResult]:
        """Another sign-in of a connector (your work and your home Notion), with its own label and mode."""
        main = self._get(source_id)
        self._check_open(main)
        if not self._real:
            raise ApiError(409, "conflict", "The sample server has one account per connector")
        if len(self.extra[source_id]) >= MOST_ACCOUNTS:
            raise ApiError(409, "conflict", f"{main.settings.name} has {MOST_ACCOUNTS + 1} accounts already")
        label = " ".join((label or "").split())[:40]
        if label and any(a.shown_label.casefold() == label.casefold() for a in self.accounts(source_id)):
            raise ApiError(409, "conflict", "Another account has that label")
        account_id = self._new_account_id(source_id)
        account = Connector(
            main.settings, self._folder, self._base, None, self._rooms, account=account_id, label=label,
            mode="ask" if allow_changes else "read_only",
        )
        account.allow_changes = allow_changes
        self._wire(account)
        self.extra[source_id][account_id] = account
        self._save_accounts(source_id)
        try:
            return account, await self._begin(account, base, allow_changes)
        except Exception:
            self.extra[source_id].pop(account_id, None)  # it never signed in: nothing to keep
            self._save_accounts(source_id)
            raise

    def _connect_sample(self, connector: Connector) -> ConnectResult:
        self._settle()
        if connector.status == "on":
            return ConnectResult(next="done")
        connector.status, connector.detail = "connecting", None
        self._connecting.setdefault(connector.id, time.monotonic())
        return ConnectResult(next="open_url", url=f"https://example.com/june/connect/{connector.id}")

    @staticmethod
    async def _answers(connector: Connector) -> bool:
        """Whether the service lets June in now: one short call, so Connect never hangs."""
        try:
            await asyncio.wait_for(connector.link().client(), CHECK_SECONDS)
        except Exception as problem:  # noqa: BLE001 - turned down, or down
            log.warning("%s didn't let June in: %s", connector.settings.name, type(problem).__name__)
            return False
        return True

    def _every(self) -> list[Connector]:
        return [account for source_id in self.items for account in self.accounts(source_id)]

    def finish_sign_in(self, code: str, state: str | None) -> bool:
        return any(connector.finish_sign_in(code, state) for connector in self._every())

    def abandon(self, state: str | None) -> bool:
        """The service's page said the sign-in was turned down: stop waiting for it."""
        for connector in self._every():
            if state and connector._state == state and connector._code is not None and not connector._code.done():
                upgrading = connector._live_tokens is not None
                connector.cancel_sign_in()
                if upgrading and connector.approved:
                    connector.status, connector.detail = "on", None  # it was only asking for more: what it had still works
                else:
                    connector.status, connector.detail = "error", "Sign-in was cancelled"
                return True
        return False

    def take_code(self, state: str, code: str | None, error: str | None) -> bool:
        """What the app sends for a sign-in that came back to the app link (``POST /oauth/callback``). False when no
        connector here started that state (a meeting service may have); ``ApiError`` 409 when it was used or is too old."""
        found = next((c for c in self._every() if c._state and c._state == state), None)
        if found is None:
            return False
        if (found._code is None or found._code.done()) or time.monotonic() - found._state_at > STATE_LIFETIME:
            raise ApiError(409, "conflict", "That sign-in was used already, or is too old. Start it again.")
        if error or not code:
            self.abandon(state)
            return True
        return found.finish_sign_in(code, state)

    def sign_in_id(self, source_id: str, account_id: str = "main") -> str | None:
        """Which sign-in an account is on (None when it isn't signed in)."""
        found = next((a for a in self.accounts(source_id) if a.account_id == account_id), None) if source_id in self.items else None
        return found.sign_in_id() if found is not None else None

    def is_current(self, source_id: str, sign_in: object, account_id: str = "main") -> bool:
        """Whether this is still the sign-in a connection was made on."""
        return isinstance(sign_in, str) and bool(sign_in) and self.sign_in_id(source_id, account_id) == sign_in

    async def undo_connection(self, source_id: str, account_id: str, sign_in: object) -> bool:
        """Take back a connection from What June Did: sign that account out, and only if it is still the sign-in the entry
        was about. After a sign-out, or a new sign-in (perhaps another account), nothing happens."""
        if not isinstance(sign_in, str) or not sign_in or self.sign_in_id(source_id, account_id) != sign_in:
            return False
        await self.remove_account(source_id, account_id)
        return True

    async def disconnect(self, source_id: str, forget: bool) -> None:
        """Sign out of every account and forget the sign-ins. Nothing else of the service was kept, so ``forget`` has nothing
        more to do. It isn't suggested again for 90 days."""
        connector = self._get(source_id)
        self._connecting.pop(source_id, None)
        for account in list(self.extra[source_id].values()):
            await account.sign_out()
        self.extra[source_id].clear()
        await connector.sign_out()
        self._save_accounts(source_id)
        self.suggestions.not_now(source_id, clock.now())

    async def remove_account(self, source_id: str, account_id: str) -> None:
        """Sign one account out, and forget it (the first one stays as a place to sign in again)."""
        account = self.account(source_id, account_id)
        await account.sign_out()
        if account_id != "main":
            self.extra[source_id].pop(account_id, None)
        self._save_accounts(source_id)

    def set_mode(self, source_id: str, account_id: str | None, mode: str) -> None:
        """Apply a mode now (the caller has had the owner's OK where it loosens): one account's, or the connector's own."""
        self._get(source_id)
        if account_id is None:
            self._modes[source_id] = mode
        else:
            account = self.account(source_id, account_id)
            account.mode = mode
            if mode == "read_only":
                account.allow_changes = False  # what it asks for from now on, refresh included (``mcp_signin._Provider``), is the read scopes
            elif account.needs_write_sign_in():
                account.detail = "Sign in again to allow changes"
        self._save_accounts(source_id)

    def relabel(self, source_id: str, account_id: str, label: str) -> None:
        account = self.account(source_id, account_id)
        label = " ".join(label.split())[:40]
        if label and any(a is not account and a.shown_label.casefold() == label.casefold() for a in self.accounts(source_id)):
            raise ApiError(409, "conflict", "Another account has that label")
        account.label = label
        self._save_accounts(source_id)

    # --- tools ---

    def links(self) -> dict[str, Link]:
        """One connection for each connector you are signed in to and approved (none before: nothing reaches a service).
        It is the first such account's: every account of a service offers the same tools."""
        if not self._real:
            return {}
        return {source_id: found[0].link() for source_id in self.items if (found := self.active(source_id))}

    def any_on(self) -> bool:
        return self._real and any(account.status == "on" and account.approved for account in self._every())

    def reads(self, server_id: str, tool) -> bool:
        """Whether a connector's tool runs without asking: it only reads, and the connector isn't set to ask for everything."""
        connector = self.items.get(server_id)
        return connector is not None and connector.settings.approve == "writes" and reads_only(tool)

    def session(self, server_id: str, account_id: str = "main") -> int | None:
        found = next((a for a in self.accounts(server_id) if a.account_id == account_id), None) if server_id in self.items else None
        return found.generation if found is not None else None

    async def stop(self) -> None:
        for connector in self._every():
            connector.cancel_sign_in()
        await asyncio.gather(*(connector.drop_link() for connector in self._every()), return_exceptions=True)

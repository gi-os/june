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
import re
import time
from collections.abc import Callable
from pathlib import Path

from . import clock, sample_life
from . import gate as hands
from .config import McpServerSettings, Settings, same_address
from .connector_catalog import Entry, catalog
from .connector_suggest import Suggestions, from_chat, from_mail
from .errors import ApiError, not_found
from .mcp_client import Link
from .mcp_signin import McpSignIn, TokenFile, only_public
from .models import Action, Card, ConnectResult, Source

log = logging.getLogger("june.connectors")

CHECK_SECONDS = 20.0  # Connect checks the service lets June in, no longer
LOOK_EVERY = dt.timedelta(minutes=10)  # how often June looks at your mail for services worth suggesting
TURNED_OFF = "Turned off in the server's config"
LISTED_ELSEWHERE = "Already set up in the server's config"
NOT_NOW = "act_not_now"
WAITING_FOR_OK = "Waiting for your OK"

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


# --- one connector -------------------------------------------------------------------


class Connector(McpSignIn):
    """One service June can sign in to."""

    def __init__(self, entry: Entry, folder: Path | None, base: Settings, blocked: str | None = None, rooms=None) -> None:
        self.settings = entry  # its ``url`` and ``name`` are what the sign-in uses
        self.base = base
        self.blocked = blocked  # why the server's config keeps it off, if it does
        self.rooms = rooms  # the workroom, if there is one: a service is reached through its proxy, as the gate decides
        self.callback_url = "http://127.0.0.1/connectors/callback"  # set to the phone's address at Connect
        self.tokens = TokenFile(folder / "connectors" / f"{entry.id}.json", entry.url) if folder is not None else None
        self.expired = False  # the service turned the saved sign-in down
        self.generation = 0  # which sign-in this is: it changes when you sign in or out, so an old OK can't act on a new one
        self._link: Link | None = None
        self.detail: str | None = blocked
        # Signed in is not enough: the owner has to have said yes to June using it (``mcp.connect``, see ``approved``).
        self.status = "on" if blocked is None and self.approved else "off"
        self.signed_in_hook: Callable[[Connector], None] = lambda connector: None
        self.sign_in_changed: Callable[[str], None] = lambda connector_id: None  # told when the sign-in is not the one before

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

    async def approve(self) -> None:
        """The owner said yes (the ``mcp.connect`` proposal, run by the gate): June may use this sign-in now."""
        if self.tokens is None or not self.tokens.signed_in():
            raise RuntimeError("signed out")  # signed out while the card waited
        await asyncio.to_thread(self.tokens.approve)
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
        self.status, self.detail = "error", "Sign in again"
        raise RuntimeError("signed out")

    async def begin_sign_in(self) -> ConnectResult:
        self.generation += 1
        result = await super().begin_sign_in()
        if self.status == "on" and not self.approved:
            self.waiting_for_ok()  # the saved tokens still work, but until it is approved none of its tools are June's
        return result

    def _signed_in(self, task: asyncio.Task) -> None:
        super()._signed_in(task)
        if self.status == "on":
            self.expired = False
            self.generation += 1
            if self.tokens is not None:
                self.tokens.new_sign_in()  # What June Did keeps which sign-in a connection was: an Undo is for that one
            self.sign_in_changed(self.id)  # a grant for its tools was for the sign-in before: perhaps another account
            if not self.approved:
                self.waiting_for_ok()  # signed in, but not June's to use until they approve it
            self.signed_in_hook(self)

    async def sign_out(self) -> None:
        self.generation += 1
        self.sign_in_changed(self.id)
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
        self.items: dict[str, Connector] = {}
        for entry in self.entries.values():
            blocked = TURNED_OFF if entry.id in self.settings.off else (
                LISTED_ELSEWHERE if any(same_address(url, entry.url) for url in taken) else None
            )
            connector = Connector(entry, folder, settings, blocked, rooms)
            connector.signed_in_hook = self._signed_in
            connector.sign_in_changed = lambda connector_id: self.sign_in_changed(connector_id)
            self.items[entry.id] = connector
        self.suggestions = Suggestions(folder / "connectors" / "suggestions.json" if folder is not None else None)
        self._looked: dt.datetime | None = None
        self._connecting: dict[str, float] = {}  # the sample server: when "connecting" began
        self._soon: set[asyncio.Task] = set()
        self.on_reconnected: Callable[[Entry, str | None], None] = lambda entry, sign_in: None  # signed in again, already approved (set by the State)
        self.on_suggested: Callable[[Entry, str, str], None] = lambda entry, why, origin: None  # a new suggestion: (entry, why, "mail" or "chat"), set by the State
        # Told when a connector is signed in and not yet approved: the server asks the owner (State sets it). Until then it stays connecting.
        self.ask_to_connect: Callable[[Connector], None] = lambda connector: None
        self.sign_in_changed: Callable[[str], None] = lambda connector_id: None  # State ends the grants for its tools
        self.gate = None  # State sets it: reaching a service passes the gate (``mcp.signin``)
        if not self._real:
            self._seed_sample()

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
        return Source(
            id=connector.id, name=connector.settings.name, where="server", status=connector.status, detail=connector.detail,
            kind="connector", does=connector.settings.does, suggested=True if why else None, why=why,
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
            key=lambda connector: (order.get(connector.status, 4), connector.settings.name.casefold()),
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
        if connector.status == "on":  # signed in again, and approved before: no card, so it is said here
            self.suggestions.done(connector.id)
            try:
                self.on_reconnected(connector.settings, connector.sign_in_id())
            except Exception as problem:  # noqa: BLE001 - the log is a bonus: it never fails a sign-in
                log.warning("Couldn't say that a connector was signed in again: %s", type(problem).__name__)
        else:
            self.ask_to_connect(connector)

    # --- connecting ---

    async def connect(self, source_id: str, base: str) -> ConnectResult:
        """``base`` is an address the phone reaches this server at; the service's sign-in page comes back there."""
        connector = self._get(source_id)
        name = connector.settings.name
        if connector.blocked is not None:
            raise ApiError(409, "conflict", f"{name} is turned off in the server's config" if connector.blocked == TURNED_OFF
                           else f"{name} is already set up in the server's config")
        if not self._real:
            return self._connect_sample(connector)
        connector.callback_url = base + "/connectors/callback"

        async def go() -> ConnectResult:
            return await self._sign_in(connector, source_id, name)

        if self.gate is None:
            return await go()
        acted = await self.gate.act("mcp.signin", source_id, "", None, hands.sign_in(go), says="")
        if not acted.ran:
            raise ApiError(409, "conflict", acted.why_not or f"June isn't reaching {name} right now")
        return acted.value

    async def _sign_in(self, connector: Connector, source_id: str, name: str) -> ConnectResult:
        await connector.drop_link()
        if connector.status == "on" and await self._answers(connector):
            self.suggestions.done(source_id)
            return ConnectResult(next="done")
        # Signed out, or the service turned June's sign-in down: sign in again.
        await connector.drop_link()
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

    def finish_sign_in(self, code: str, state: str | None) -> bool:
        return any(connector.finish_sign_in(code, state) for connector in self.items.values())

    def abandon(self, state: str | None) -> bool:
        """The service's page said the sign-in was turned down: stop waiting for it."""
        for connector in self.items.values():
            if state and connector._state == state and connector._code is not None and not connector._code.done():
                connector.cancel_sign_in()
                connector.status, connector.detail = "error", "Sign-in was cancelled"
                return True
        return False

    def sign_in_id(self, source_id: str) -> str | None:
        """Which sign-in a connector is on (None when it isn't signed in)."""
        connector = self.items.get(source_id)
        return connector.sign_in_id() if connector is not None else None

    def is_current(self, source_id: str, sign_in: object) -> bool:
        """Whether this is still the sign-in a connection was made on."""
        return isinstance(sign_in, str) and bool(sign_in) and self.sign_in_id(source_id) == sign_in

    async def undo_connection(self, source_id: str, sign_in: object) -> bool:
        """Take back a connection from What June Did: sign out, but only of the sign-in the entry was about. After a
        sign-out, or a new sign-in (perhaps another account), it is not the one, and nothing happens."""
        if not isinstance(sign_in, str) or not sign_in or self.sign_in_id(source_id) != sign_in:
            return False
        await self.disconnect(source_id, False)
        return True

    async def disconnect(self, source_id: str, forget: bool) -> None:
        """Sign out and forget the sign-in. Nothing else of the service was kept, so ``forget`` has nothing more to do.
        It isn't suggested again for 90 days."""
        connector = self._get(source_id)
        self._connecting.pop(source_id, None)
        await connector.sign_out()
        self.suggestions.not_now(source_id, clock.now())

    # --- tools ---

    def links(self) -> dict[str, Link]:
        """The connections of the connectors you are signed in to (none before you sign in: nothing reaches a service)."""
        if not self._real:
            return {}
        return {connector.id: connector.link() for connector in self.items.values() if connector.status == "on"}

    def any_on(self) -> bool:
        return self._real and any(connector.status == "on" for connector in self.items.values())

    def reads(self, server_id: str, tool) -> bool:
        """Whether a connector's tool runs without asking: it only reads, and the connector isn't set to ask for everything."""
        connector = self.items.get(server_id)
        return connector is not None and connector.settings.approve == "writes" and reads_only(tool)

    def session(self, server_id: str) -> int | None:
        connector = self.items.get(server_id)
        return connector.generation if connector is not None else None

    async def stop(self) -> None:
        for connector in self.items.values():
            connector.cancel_sign_in()
        await asyncio.gather(*(connector.drop_link() for connector in self.items.values()), return_exceptions=True)

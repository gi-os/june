"""The ``con_outlook`` connector: one work Microsoft 365 account, read only, signed in with Microsoft's own page.

It is a connector the way Setup and the contract see one (``kind: connector``, an id that can go in ``never_send``, the
``mcp.connect`` OK), but it has no MCP server and no tools of its own. This piece signs in, keeps the tokens (or has
Keys keep them) and makes Graph reads (``get``); reading mail, calendar and contacts comes later. The design is issue 391.

- **Read only for good.** The scopes read and nothing else (``microsoft.SCOPES``). ``allow_changes`` and the ``ask``
  mode are refused.
- **The sign-in.** Code with PKCE, back to the app link ``june://oauth/callback``. The ``state`` is used once, lasts ten
  minutes, and belongs to the paired device that called connect: the same state from another device is refused, and
  the sign-in stays open for the right one.
- **The tenant is pinned.** The first sign-in goes to ``organizations`` (or the tenant in ``[outlook] tenant``); the
  tenant and user it comes back with are kept, and every later sign-in and refresh goes to that tenant's own
  authority. A sign-in as anyone else is refused and changes nothing: disconnect first to change accounts.
- **Kept home.** A new sign-in puts ``con_outlook`` in ``never_send`` before anything can be read. Taking it out is the
  owner's choice, a ``policy.change`` like any loosening.
- **Logs.** The connector's id, and Microsoft's error word and AADSTS number. Never a token, a tenant or a user id.
- **Where the tokens are.** With Keys on (``[zones] keys_socket``) in Keys (``june_keys.outlook``): Core hands it the
  code and the verifier, and asks it for Graph reads, so Core never holds a token. With Keys off, in
  ``<data_dir>/secrets/outlook.json`` (``vault.Vault``). Either way that file keeps the pinned tenant and user, which
  sign-in this is, the owner's OK and the label; with Keys on it holds no token.
- **Graph.** ``GET`` on the read paths alone (``june_keys.microsoft.graph_path``), to ``graph.microsoft.com`` alone.

**The rule for the order things land in.** Sign-ins, callbacks, disconnects, refreshes and reads can overlap, so one rule
decides, and every path follows it:

1. **One lifecycle lock.** Starting a sign-in (Connect), taking a callback (from the trade at Microsoft or Keys to saving
   the account and asking for the OK), the OK itself, and signing out or disconnecting each run under one lock in Core,
   one at a time. Every call they make to Microsoft or Keys is bounded by a timeout (``LIMIT``), so a disconnect waits
   for a sign-in in progress at most that long, and nothing lands in the middle of another. **Each names what it is
   about, and reads the state again once it holds the lock, doing nothing if that isn't what is saved any more:** a
   callback names its sign-in's epoch, the OK, No on the card and Undo name the sign-in the card or entry was about,
   and Connect reads what is saved when its turn comes. The owner's disconnect is about the connector, not one
   sign-in: it turns off whatever is saved when its turn comes.
2. **The epoch.** One number, kept on disk, moves forward when a sign-in starts and when the account is signed out. It
   never goes back (it is at least the clock in nanoseconds, so a restart doesn't reuse one). A callback that waited
   for the lock is taken only if its sign-in's epoch is still the current one; otherwise a newer sign-in or a
   disconnect came first, and it is dropped without a trace.
3. **Reads and refreshes don't take the lock** (they can be long). They carry the epoch and the sign-in they started
   under, and save a token or mark the account "Sign in again" only if both are still current.
4. **Keys' floor, for what outlives a timeout.** A request to Keys that Core gave up on can still land later. So a
   clear carries the epoch of the disconnect (or abandoned sign-in) that asked for it, raises Keys' floor to it, and
   removes the tokens only if they were kept at that epoch or older, never newer ones. Keys refuses a trade at or below
   its floor, or older than the tokens it holds. When Keys doesn't answer a trade in time and no account is saved,
   Core clears at that sign-in's epoch, so a trade that lands late can't leave tokens with no account.
5. **The pin.** The OK belongs to the saved account, whose pin is the client id, the tenant and ``sub`` together.
   While an account is saved, a sign-in for another pin is refused and changes nothing, so the OK is never carried to
   another pin. To change accounts, disconnect first. A record kept for another client id isn't this server's account.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from .. import gate as hands
from ..config import Settings
from ..errors import ApiError, not_found
from ..models import ConnectorAccount, ConnectResult, Source
import httpx2

from june_keys.client import KeysClient, KeysError

from .microsoft import (
    GRAPH_HOST, GRAPH_SCOPES, Challenge, ForeignHost, Granted, MicrosoftError, TokenClient, authorize_url, graph_path, only_hosts, refuses,
)
from ..mcp_signin import write_private
from .vault import Saved, Vault

log = logging.getLogger("june.outlook")

ID = "con_outlook"
NAME = "Outlook"
# What this release does, in the Setup row and after "June could" on the OK card. Reading comes with the mail reader.
DOES = "Read your work mail. Calendar and contacts come later"
# What an OK covers. It goes up whenever ``DOES`` gains power, and an OK for less asks again before the new power is used:
# 0 was 0.7.0's ("keep your work account signed in"), 1 reads the mail.
COVERS = 1
STATE_LIFETIME = 600.0  # seconds a sign-in's state is good for
LIMIT = 70.0  # seconds any one call to Microsoft or Keys may take under the lifecycle lock (rule 1)
REFRESH_BEFORE = 300.0  # seconds before an access token runs out that it is refreshed
WORK_OFF = "Work accounts are off in the server's config"
READ_ONLY = "Outlook is read only: June can't change anything there"
WAITING_FOR_OK = "Waiting for your OK"
SIGN_IN_AGAIN = "Sign in again"
TOO_LONG = "Sign-in took too long. Start it again."
REMOVING = "Removing Outlook's tokens from June's keys"
OWED_RETRY = (30.0, 600.0)  # seconds between tries of a clear Keys owes: the first wait, and the longest
MOST_READ = 8_000_000  # bytes of one Graph answer
# What a refused answer means, in words for Setup (``june_keys.microsoft.refuses``).
REFUSED = {
    "scopes": "Microsoft gave other permissions than June asked for",
    "audience": "Microsoft's answer wasn't made for June",
    "who": f"{NAME} didn't say which account this is",
    "tenant": "That account isn't in the tenant the server's config names",
    "account": f"That's another account. Disconnect {NAME} first to change accounts",
}


def _covered(saved) -> bool:
    """Approved, by an OK for what June does now (``COVERS``)."""
    return saved is not None and saved.approved and saved.covers >= COVERS


class SignedOut(Exception):
    """There is no token June may use: not signed in, not approved, or Microsoft wants the owner to sign in again."""


class Unavailable(Exception):
    """Microsoft, or the way to it, didn't answer. Try again later: this is not a sign-out."""


@dataclass(frozen=True)
class _Info:
    """What the ``mcp.connect`` card reads as a connector's ``settings``."""

    name: str
    does: str


@dataclass
class _Pending:
    state: str = field(repr=False)
    challenge: Challenge
    device: str | None
    at: float
    tenant: str | None  # the authority the sign-in went to: None for ``organizations``
    epoch: int  # the epoch it started under (rule 2)
    ended: bool = False  # too old, and Setup was told (it stays, so a late callback still hears "too old")


class Outlook:
    """The Outlook connector. Listed only when the server's config has a client id (and on a real server)."""

    id = ID
    account_id = "main"
    mode = "read_only"

    def __init__(
        self, settings: Settings, folder: Path | None, *, keys: KeysClient | None = None, transport=None,
        now: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
    ) -> None:
        self.cfg = settings.outlook
        self.configured = bool(self.cfg.client_id) and folder is not None
        self.settings = _Info(NAME, DOES)
        self.vault = Vault(folder / "secrets" / "outlook.json", self.cfg.client_id) if self.configured else None
        self.blocked = WORK_OFF if not settings.privacy.work_accounts else None
        self.keys = keys  # Keys holds the tokens (zones on), or None: they are in ``vault``
        self.client = TokenClient(self.cfg.client_id, transport)
        self._now, self._wall = now, wall
        self._pending: _Pending | None = None
        self._lock: asyncio.Lock | None = None
        self._locks: dict = {}  # the lifecycle lock (rule 1), one for each event loop that uses this connector
        self.generation = 0  # which sign-in this is: an old OK can't act on a new one
        self._epoch_file = folder / "secrets" / "outlook.epoch" if self.configured else None
        self._epoch = self._read_epoch()
        # A clear Keys didn't answer: Core forgot the account, but Keys may still hold its tokens. Kept here (the highest
        # epoch owed) and tried again at start, before the next sign-in, and every so often until Keys answers.
        self._owed_file = folder / "secrets" / "outlook.owed" if self.configured else None
        self._retrying: asyncio.Task | None = None
        saved = self._saved()
        moved = self._move_out(saved)
        self.status: str = "on" if _covered(saved) and self.blocked is None else "off"
        self.detail: str | None = None if self.status == "on" else self.blocked
        # An OK from before this release was for less than June does now: asked again (``ask_again``) before anything is read.
        self.ask_again = saved is not None and saved.approved and not _covered(saved) and self.blocked is None
        if self.ask_again:
            self.status, self.detail = "connecting", WAITING_FOR_OK
        if self.status == "on" and (moved or (self.keys is None and not saved.refresh_token)):
            self.status, self.detail = "error", SIGN_IN_AGAIN  # its tokens are where June no longer looks: sign in once more
        # Set by the State.
        self.gate = None  # reaching Microsoft for a sign-in passes the gate (``mcp.signin``)
        self.ask_to_connect: Callable[[Outlook], None] = lambda outlook: None  # the ``mcp.connect`` OK
        self.keep_home: Callable[[str], None] = lambda category: None  # puts a category in never_send
        self.sign_in_changed: Callable[[str, str], None] = lambda connector_id, account_id: None
        self.forget_read: Callable[[], None] = lambda: None  # drops the mail read from the account (``Inbox.forget_outlook``)

    # --- the lifecycle lock and the epoch (rules 1 and 2) ---

    def _life(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if loop not in self._locks:
            self._locks = {loop: asyncio.Lock()}  # a new loop (a restart, or a test): the old lock is of no use there
        return self._locks[loop]

    @staticmethod
    async def _bounded(work):
        """One call to Microsoft or Keys under the lock, given up on after ``LIMIT`` (rule 1). A Keys request given up on
        may still land; Keys' floor keeps that harmless (rule 4)."""
        try:
            return await asyncio.wait_for(work, LIMIT)
        except TimeoutError:
            raise KeysError("timed out") from None

    def _read_epoch(self) -> int:
        try:
            return int(json.loads(self._epoch_file.read_text())["epoch"]) if self._epoch_file is not None else 0
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def _advance(self) -> int:
        """Move the epoch forward, and keep it: everything started under the old one is dropped where it would act."""
        self._epoch = max(self._epoch + 1, time.time_ns())
        if self._epoch_file is not None:
            write_private(self._epoch_file, json.dumps({"epoch": self._epoch}))
        return self._epoch

    def _current(self, epoch: int) -> bool:
        return epoch == self._epoch

    def _move_out(self, saved: Saved | None) -> bool:
        """Keys was turned on after a sign-in made without it: the tokens in this file go now, so Core holds none. The pin,
        the OK and the label stay, and signing the same account in again puts the tokens in Keys. Says whether it did."""
        if saved is None or self.keys is None or not (saved.refresh_token or saved.access_token):
            return False
        self.vault.update(refresh_token="", access_token="", expires_at=0.0)
        log.info("%s: Keys is on, so the tokens kept here were deleted", ID)
        return True

    @property
    def transport(self):
        return self.client.transport

    @transport.setter
    def transport(self, value) -> None:
        self.client.transport = value

    def _saved(self) -> Saved | None:
        return self.vault.load() if self.vault is not None else None

    # --- what Setup shows ---

    def __contains__(self, source_id: str) -> bool:
        return self.configured and source_id == ID

    def ids(self) -> tuple[str, ...]:
        """What can go in never_send: this connector's id, when it is set up."""
        return (ID,) if self.configured else ()

    def _expire(self) -> None:
        """A sign-in nobody finished ends on its own once its state is too old, and says so (issue 594). Whatever reads the
        status asks this first, so it never stays "connecting" for good. A working account stays as it was."""
        pending = self._pending
        if pending is not None and not pending.ended and self._now() - pending.at > STATE_LIFETIME:
            pending.ended = True
            self._failed(TOO_LONG)
            log.info("%s sign-in wasn't finished in time: ended", ID)

    def source(self) -> Source:
        self._expire()  # first: it may end a sign-in nobody finished, which the detail below then shows
        detail = REMOVING if self.status == "off" and self._owed() is not None else self.detail
        return Source(
            id=ID, name=NAME, where="server", status=self.status, detail=detail, kind="connector", does=DOES, mode="read_only",
        )

    def sources(self) -> list[Source]:
        return [self.source()] if self.configured else []

    def as_account(self) -> ConnectorAccount:
        self._expire()
        status = {"on": "on", "connecting": "connecting", "error": "needs_sign_in" if self.detail == SIGN_IN_AGAIN else "error"}
        saved = self._saved()
        return ConnectorAccount(
            id="main", label=(saved.label if saved is not None else "") or "Work", mode="read_only",
            status=status.get(self.status, "needs_sign_in"), detail=self.detail if self.status != "on" else None,
        )

    # --- what the ``mcp.connect`` card needs of a connector ---

    def key_can_write(self) -> bool:
        return False  # the scopes read and nothing else

    def sign_in_id(self) -> str | None:
        saved = self._saved()
        return saved.sign_in if saved is not None else None

    @property
    def approved(self) -> bool:
        saved = self._saved()
        return _covered(saved)

    async def approve(self, about: str | None = None) -> None:
        """The owner said yes (the ``mcp.connect`` proposal, run by the gate). ``about`` is the sign-in the card asked
        about: once this holds the lock, the OK goes to that sign-in or to nothing (rule 1)."""
        async with self._life():
            saved = self._saved()
            if saved is None or (about is not None and saved.sign_in != about):
                raise RuntimeError("signed out")  # signed out, or signed in again, while the card waited
            if self.vault.update(approved=True, covers=COVERS) is None:
                raise RuntimeError("signed out")
            self.generation += 1
            self.status, self.detail = "on", None

    async def sign_out(self, about: str | None = None) -> str | None:
        """Forget the sign-in: the tokens, the pinned tenant and user, and the OK. Microsoft keeps June's consent until the
        owner removes June in their work account's My Apps. June never signs them out anywhere else.

        ``about`` names the sign-in this is for (an Undo, or No on its card): once this holds the lock it acts only if
        that is still the one saved, and does nothing otherwise (rule 1). Without it, it is the owner's disconnect, which
        is about the connector and turns off whatever is saved when its turn comes. Says which sign-in it removed."""
        async with self._life():  # after a sign-in in progress, never in its middle (rule 1)
            saved = self._saved()
            if about is not None and (saved is None or saved.sign_in != about):
                log.info("%s: a sign-out for an earlier sign-in, which is gone: nothing done", ID)
                return None
            epoch = self._advance()  # reads and refreshes under way save nothing (rule 3)
            self.generation += 1
            self._pending = None
            if self.vault is not None:
                self.vault.clear()
            self.status, self.detail = "off", self.blocked
            self.sign_in_changed(ID, "main")
            self.forget_read()  # what was read from this account goes with its sign-in: the next one may be another account
            log.info("%s signed out", ID)
            if self.keys is not None:
                await self._clear_keys(epoch)  # what Keys holds at this epoch or older, never anything newer (rule 4)
            return saved.sign_in if saved is not None else None

    async def _clear_keys(self, epoch: int) -> None:
        """Ask Keys to clear at this epoch. If it doesn't answer, the clear is owed: Core has already stopped, and the
        clear is tried again until Keys answers (``_owe``), whatever asked for it (Setup, Undo, No on the card)."""
        try:
            await self._bounded(asyncio.to_thread(self.keys.outlook_clear, epoch))
        except KeysError:
            log.warning("%s: Keys didn't answer; its tokens will be cleared when it does", ID)
            self._owe(epoch)

    # --- a clear Keys owes ---

    def _owed(self) -> int | None:
        try:
            value = json.loads(self._owed_file.read_text()).get("epoch") if self._owed_file is not None else None
        except (OSError, ValueError, AttributeError):
            return None
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _owe(self, epoch: int) -> None:
        write_private(self._owed_file, json.dumps({"epoch": max(epoch, self._owed() or 0)}))
        self._retry()

    async def _settle(self) -> bool:
        """Try the clear Keys owes, under the lifecycle lock. True when nothing is owed any more."""
        owed = self._owed()
        if owed is None or self.keys is None:
            return True
        try:
            await self._bounded(asyncio.to_thread(self.keys.outlook_clear, owed))
        except KeysError:
            return False
        if self._owed() == owed:  # nothing newer was owed meanwhile
            self._owed_file.unlink(missing_ok=True)
        log.info("%s: Keys cleared the tokens it was owed", ID)
        return self._owed() is None

    def _retry(self) -> None:
        """Keep trying the owed clear in the background until Keys answers. No new action from the owner is needed."""
        if self._retrying is not None and not self._retrying.done():
            return
        try:
            self._retrying = asyncio.get_running_loop().create_task(self._retry_loop())
        except RuntimeError:
            return  # no loop yet: ``start`` begins it

    async def _retry_loop(self) -> None:
        wait = OWED_RETRY[0]
        while self._owed() is not None:
            async with self._life():
                if await self._settle():
                    return
            await asyncio.sleep(wait)
            wait = min(wait * 2, OWED_RETRY[1])

    def start(self) -> None:
        """At server start: a clear owed from before is tried again at once."""
        if self._owed() is not None:
            self._retry()

    async def decline(self, about: str | None = None) -> None:
        await self.sign_out(about)

    async def disconnect(self, forget: bool) -> None:  # noqa: ARG002 - a sign-out always forgets what was read (sign_out)
        await self.sign_out()

    def set_label(self, label: str) -> None:
        if self.vault is None or self.vault.update(label=" ".join(label.split())[:40]) is None:
            raise ApiError(409, "conflict", "Sign in to Outlook first")

    # --- signing in ---

    def _check_open(self, allow_changes: bool) -> None:
        if not self.configured:
            raise not_found("Source")
        if self.blocked is not None:
            raise ApiError(409, "conflict", self.blocked)
        if allow_changes:
            raise ApiError(409, "conflict", READ_ONLY)

    async def connect(self, device: str | None, allow_changes: bool = False) -> ConnectResult:
        """Start a sign-in on Microsoft's page, which comes back to the app link. ``device`` is the paired device asking:
        only it can finish the sign-in. Answers ``done`` when the saved sign-in still works."""
        self._check_open(allow_changes)
        if device is None:  # no paired device to bind the sign-in to: two such callers would look like the same one
            raise ApiError(403, "forbidden", "Connect Outlook from a paired device")

        async def go() -> ConnectResult:
            return await self._begin(device)

        if self.gate is None:
            return await go()
        acted = await self.gate.act("mcp.signin", ID, "", None, hands.sign_in(go), says="")
        if not acted.ran:
            raise ApiError(409, "conflict", acted.why_not or f"June isn't reaching {NAME} right now")
        return acted.value

    async def _begin(self, device: str | None) -> ConnectResult:
        async with self._life():
            return await self._begin_locked(device)

    async def _begin_locked(self, device: str | None) -> ConnectResult:
        await self._settle()  # a clear owed from a disconnect goes first, before a new sign-in
        saved = self._saved()
        if self.status == "on" and _covered(saved):
            try:
                await self.check()
                return ConnectResult(next="done")
            except SignedOut:
                pass  # sign in again, below
            except Unavailable:
                raise ApiError(503, "unavailable", f"Couldn't reach {NAME}") from None
        tenant = saved.tenant if saved is not None else (self.cfg.tenant or None)
        challenge = Challenge.new()
        # A new sign-in: the epoch moves (rule 2), and this one replaces any still open (one sign-in at a time).
        self._pending = _Pending(secrets.token_urlsafe(32), challenge, device, self._now(), tenant, self._advance())
        if self.status != "on":
            self.status, self.detail = "connecting", None
        return ConnectResult(next="open_url", url=authorize_url(self.cfg.client_id, tenant, self._pending.state, challenge))

    def _failed(self, detail: str, code: str = "") -> None:
        """A sign-in that didn't work leaves a working account as it was, and anything else in ``error``."""
        if code:
            log.warning("%s sign-in didn't work: %s", ID, code)
        if self.status != "on":
            self.status, self.detail = "error", detail

    async def take_code(self, state: str, code: str | None, error: str | None, device: str | None) -> bool:
        """What the app sends for a sign-in that came back to the app link (``POST /oauth/callback``). False when the state
        isn't this connector's; ``ApiError`` 409 when it was used, is too old, or was started on another device."""
        pending = self._pending
        if pending is None or not secrets.compare_digest(pending.state.encode(), state.encode()):
            return False
        if self._now() - pending.at > STATE_LIFETIME:
            self._pending = None
            self._failed(TOO_LONG)
            raise ApiError(409, "conflict", "That sign-in was used already, or is too old. Start it again.")
        if device is None or pending.device is None or pending.device != device:
            log.warning("%s sign-in came back from another device: refused", ID)
            raise ApiError(409, "conflict", "That sign-in was started on another device. Finish it there.")
        self._pending = None  # used once
        if error or not code:
            self._failed("Sign-in was cancelled, or needs an admin's approval")
            log.info("%s sign-in didn't finish", ID)
            return True
        async with self._life():  # one at a time with every other sign-in, callback, OK and disconnect (rule 1)
            if not self._current(pending.epoch):
                log.info("%s sign-in was replaced or disconnected before its turn: dropped", ID)  # rule 2
                return True
            saved = self._saved()
            pin = (saved.tenant, saved.user) if saved is not None else None
            try:
                granted = await self._trade(pending, code, pin)
            except MicrosoftError as problem:
                words = REFUSED.get(problem.code) if problem.kind == "refused" else None
                self._failed(words or f"{NAME} didn't let June in", problem.code or problem.kind)
                if problem.code == "keys" and saved is None:
                    await self._abandon(pending.epoch)
                return True
            self._signed_in(granted)
        return True

    async def _abandon(self, epoch: int) -> None:
        """Keys didn't answer a trade in time, and no account is saved: if that trade lands later, it must not leave tokens
        with no account. A clear at its epoch removes them, or makes Keys refuse them (rule 4). If Keys doesn't answer
        that either, the clear is owed and tried again."""
        await self._clear_keys(epoch)

    async def _trade(self, pending: _Pending, code: str, pin: tuple[str, str] | None) -> Granted:
        """Trade the code for tokens, here or in Keys, and check the answer is this account's. With Keys the tokens stay
        there and what comes back has none."""
        if self.keys is None:
            try:
                found = await asyncio.wait_for(self.client.trade_code(pending.tenant, code, pending.challenge), LIMIT)
            except TimeoutError:
                raise MicrosoftError("later", "timeout") from None
            if why := refuses(found, self.cfg.client_id, tenant=self.cfg.tenant, pin=pin, first=True):
                raise MicrosoftError("refused", why)
            return found
        try:
            who = await self._bounded(asyncio.to_thread(
                self.keys.outlook_trade, self.cfg.client_id, pending.tenant, code, pending.challenge.verifier, self.cfg.tenant, pin, pending.epoch,
            ))
        except KeysError as problem:
            raise MicrosoftError(problem.kind or "later", problem.code or "keys") from None
        tenant, user = who.get("tenant"), who.get("user")
        if not isinstance(tenant, str) or not isinstance(user, str) or not tenant or not user:
            raise MicrosoftError("refused", "who")
        return Granted(access_token="", refresh_token="", expires_in=0.0, scopes=GRAPH_SCOPES, tenant=tenant, user=user, id_token=True)

    def _signed_in(self, granted: Granted) -> None:
        saved = self._saved()
        if saved is not None and (saved.tenant, saved.user) != (granted.tenant, granted.user):
            self._failed(REFUSED["account"], "refused:account")  # never saved under another pin's OK (rule 5)
            return
        fresh = saved is None
        approved = _covered(saved)  # an OK is for one account (the same tenant and user, checked above) and for what June does now
        self.vault.save(Saved(
            refresh_token=granted.refresh_token, access_token=granted.access_token, expires_at=self._wall() + granted.expires_in,
            tenant=granted.tenant, user=granted.user, sign_in=Vault.new_sign_in(), approved=approved, covers=saved.covers if approved else 0,
            label=saved.label if saved is not None else "",
        ))
        self.generation += 1
        self.sign_in_changed(ID, "main")
        if fresh:
            self.keep_home(ID)  # before anything can be read: kept home until the owner says otherwise
        log.info("%s signed in", ID)
        if approved:
            self.status, self.detail = "on", None  # the same account, signed in again: it was approved before
        else:
            self.status, self.detail = "connecting", WAITING_FOR_OK
            self.ask_to_connect(self)

    # --- reading ---

    def _usable(self) -> Saved:
        saved = self._saved()
        if not _covered(saved) or self.status != "on":
            raise SignedOut()
        return saved

    async def check(self) -> None:
        """That there is a working token, refreshed if it had to be. ``SignedOut`` or ``Unavailable`` if not."""
        if self.keys is None:
            await self.access_token()
            return
        saved, epoch = self._usable(), self._epoch
        try:
            await asyncio.to_thread(self.keys.outlook_check)
        except KeysError as problem:
            self._from_keys(problem, epoch, saved)

    def _from_keys(self, problem: KeysError, epoch: int, saved: Saved) -> None:
        """What Keys said no with, as ``SignedOut`` or ``Unavailable``."""
        if problem.kind in ("sign_in", "refused"):
            if self._same(epoch, saved) is not None:
                self._sign_in_again(problem.code or problem.kind)
            raise SignedOut() from None
        raise Unavailable() from None

    async def get(self, target: str, headers: dict | None = None, most: int = MOST_READ) -> tuple[int, dict, bytes]:
        """One Graph read: ``GET`` of a path and query under the read paths, with the account's token on (here, or in
        Keys). Answers (status, headers, at most ``most`` bytes). ``SignedOut`` when the owner has to sign in (again),
        ``Unavailable`` when Microsoft or Keys didn't answer. A sign-out while it waited drops the answer."""
        if graph_path(target) is None:
            raise ValueError("not a Graph read June may make")
        wanted = {k.lower(): v for k, v in (headers or {}).items() if k.lower() in ("accept", "prefer")}
        saved, epoch = self._usable(), self._epoch
        if self.keys is not None:
            try:
                answer = await asyncio.to_thread(self.keys.outlook_get, target, wanted, most)
            except KeysError as problem:
                self._from_keys(problem, epoch, saved)
        else:
            answer = await self._get_here(target, wanted, most)
        if self._same(epoch, saved) is None:
            raise SignedOut()  # rule 3: signed out, or a new sign-in started, while it waited
        if answer[0] == 401:  # Graph turned down a token that was just refreshed: only a new sign-in helps
            self._sign_in_again("graph_401")
            raise SignedOut()
        return answer

    async def _get_here(self, target: str, headers: dict, most: int) -> tuple[int, dict, bytes]:
        for fresh in (False, True):  # a token Graph turns down is refreshed once
            if fresh:
                self.vault.update(access_token="", expires_at=0.0)
            token = await self.access_token()
            try:
                async with httpx2.AsyncClient(
                    transport=self.transport, timeout=60, follow_redirects=False, event_hooks=only_hosts([GRAPH_HOST]),
                ) as http:
                    async with http.stream("GET", f"https://{GRAPH_HOST}{target}", headers={**headers, "authorization": f"Bearer {token}"}) as response:
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body += chunk
                            if len(body) >= most:
                                break
                        answer = (response.status_code, {k.lower(): v for k, v in response.headers.items() if k.lower() in ("content-type", "retry-after", "www-authenticate")}, bytes(body[:most]))
            except (ForeignHost, httpx2.InvalidURL):  # InvalidURL isn't an HTTPError: an address httpx2 won't even build
                raise ValueError("not a Graph read June may make") from None
            except httpx2.HTTPError:
                raise Unavailable() from None
            if answer[0] != 401:
                return answer
        return answer

    async def access_token(self) -> str:
        """A working access token, when Keys is off, refreshed when it has less than five minutes left. One refresh at a
        time; the new refresh token is saved before the new access token is used."""
        if self.keys is not None:
            raise RuntimeError("Keys holds the tokens: ask it with get()")
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            saved = self._saved()
            if not _covered(saved) or self.status != "on":
                raise SignedOut()
            if saved.access_token and saved.expires_at - self._wall() > REFRESH_BEFORE:
                return saved.access_token
            epoch = self._epoch
            try:
                granted = await self.client.refresh(saved.tenant, saved.refresh_token)
            except MicrosoftError as problem:
                if problem.kind == "later" and self._same(epoch, saved) is not None:
                    log.warning("%s refresh will be tried again: %s", ID, problem.code or problem.kind)
                    raise Unavailable() from None
                if self._same(epoch, saved) is not None:
                    self._sign_in_again(problem.code or problem.kind)
                raise SignedOut() from None
            # What is saved now, read again after the wait (rule 3): nothing is written over a sign-out, a new sign-in, or a
            # label changed in the meantime.
            current = self._same(epoch, saved)
            if current is None:
                raise SignedOut()
            if why := refuses(granted, self.cfg.client_id, pin=(saved.tenant, saved.user), first=False):
                self._sign_in_again(f"refused:{why}")
                raise SignedOut()
            self.vault.save(replace(
                current, refresh_token=granted.refresh_token or current.refresh_token, access_token=granted.access_token,
                expires_at=self._wall() + granted.expires_in,
            ))
            return granted.access_token

    def _same(self, epoch: int, before: Saved) -> Saved | None:
        """The saved sign-in, if it is still the one some work started from: the same epoch, and the same sign-in saved."""
        if not self._current(epoch):
            return None
        current = self._saved()
        return current if current is not None and current.sign_in == before.sign_in else None

    def _sign_in_again(self, code: str) -> None:
        log.warning("%s needs a new sign-in: %s", ID, code)
        self.vault.update(access_token="", expires_at=0.0)
        self.status, self.detail = "error", SIGN_IN_AGAIN

    async def stop(self) -> None:
        self._pending = None
        if self._retrying is not None:
            self._retrying.cancel()

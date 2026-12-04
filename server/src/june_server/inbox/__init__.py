"""Mail and Messages: June reads them, the way a personal assistant would.

What it knows afterwards: who is waiting on you, what is coming up, and what was promised.

- **Mail** (source ``mail``, read by the server). IMAP accounts with app passwords, added on a
  page on the home server (``mailpage.py``) that a one-time link opens. Read-only. The last 90
  days first, older mail in the background, then new mail every few minutes.
- **Messages** (source ``messages``, read on the Mac). ``chat.db``, read-only, which macOS
  keeps behind Full Disk Access (``chatdb.py``). Same stages.

Both end up the same way (``learn.py``): the local model reads each thread and the wiki gets a
few short facts, each with its source (kind ``mail`` or ``message``), so forgetting the source
or deleting a message takes them out again. Today gets a few cards (``cards.py``). Nothing is
sent anywhere, and nothing is ever sent as you: replies are drafts you approve, a later step.

The pieces: ``store`` keeps what was read, ``imap`` and ``chatdb`` read it, ``names`` says who a
number is, ``hidden`` tells a cloud path which facts to leave out.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
from functools import partial
import hashlib
import imaplib
import json
import re
import logging
import threading
import time
from pathlib import Path

from .. import clock
from ..activity import MAIL_ORDERS
from ..brain import ModelError
from ..importer import clean
from ..memory.held import HeldFacts, held_path
from ..memory.pagefile import Source as PageSource
from ..models import Card, ConnectResult
from . import cards as card_builder
from . import chatdb, learn, mailparse
from .accounts import Account, Links, MailAccounts
from .imap import Fetched, MailError, batches, sign_in, tls_connection
from .mailpage import make_router
from .names import Names
from .redact import redact_all
from .settings import InboxSettings
from .store import Entry, InboxStore, Thread, is_outlook, stamp

log = logging.getLogger("june.inbox")
_MASKS = re.compile(r"\((?:[a-z -]+ removed|number|message withheld[^)]*)\)|\[(?:[a-z -]+ removed|number|message withheld[^\]]*)\]")  # the marks a masked text holds
_READABLE = re.compile(r"\w")

SOURCES = ("mail", "messages")
LEAVES = {"mail": "mail", "messages": "message"}
STEP = dt.timedelta(days=30)  # how far back one step of the history goes
ASK_SECONDS = 60  # between tries after the model could not be reached
LOOK_SECONDS = 25  # most a chat tool waits on a mail server or the Messages database to read a thread again
LOOK_SOCKET = 10.0  # most one call waits for the mail server in such a read: under LOOK_SECONDS, so it ends by itself
CHECK_SOCKET = 10.0  # most one call waits for the mail server when the sign-in page checks an account: a server that says nothing (a mistyped name) fails in seconds
LOOK_AT_ONCE = 2  # threads read again at one time: a server that hangs can't pile up more
LOOK_AT = 12  # messages of a mail thread read again: the newest
LOOK_BACK = dt.timedelta(days=14)  # how far back from its last text a chat is read again
OUTLOOK_ID = "con_outlook"  # the work account (outlook/): its mail is kept in a store of its own
OUTLOOK_FILE = "outlook.sqlite"
OUTLOOK_KEY = "outlook"
OUTLOOK_HISTORY_DAYS = 90  # the owner's answer (2a): 90 days, unless [outlook] history_days says otherwise


@functools.lru_cache(maxsize=1)
def program_for_access() -> str:
    return chatdb.responsible_program()


def access_detail() -> str:
    """What the owner has to do, in a few plain words."""
    name = Path(program_for_access()).name or "the program that starts June"
    return f"Needs Full Disk Access. In System Settings, Privacy & Security, add {name}, then restart June."


class _Stale(Exception):
    """The source was turned off or forgotten while this work ran: what it found is dropped."""


class Inbox:
    def __init__(self, state) -> None:
        self.state = state
        settings = state.settings
        self.cfg = InboxSettings.load(settings.source)
        self.folder = settings.server.data_dir / "inbox"
        self.accounts = MailAccounts(settings.server.data_dir)
        self.links = Links()
        self.held = HeldFacts(held_path(settings.server.data_dir / "mine"))  # facts from first-time senders, waiting for you
        self.connect_mail = tls_connection  # replaced in tests
        self._store: InboxStore | None = None
        self._names: Names | None = None
        self._flags = self.folder / "state.json"
        self._errors: dict[str, str] = {}
        self._blocked: set[str] = set()  # accounts the server refused: not tried again until the owner signs in again
        self._phase: dict[str, str | None] = {"mail": None, "messages": None}
        self._year: dict[str, int | None] = {"mail": None, "messages": None}
        self._next_poll: dict[str, float] = {}
        self._learning: asyncio.Lock | None = None  # made in start(), where there is a loop
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._model_down_until = 0.0
        self._looking = 0  # threads being read again for a chat tool (see ``open``)
        # Turning a source off or forgetting it must win over work already under way (a poll in a thread, a
        # thread being read by the model). Each source has a number that goes up when that happens; work
        # that started under an older number is dropped, and checking the number and writing are one step.
        self._guard = threading.RLock()
        self._gen = {"mail": 0, "messages": 0, "outlook": 0}
        # The work account (``con_outlook``): its own store, which nothing that learns reads (rule R4).
        self._outlook_store: InboxStore | None = None
        self._outlook_phase: str | None = None
        self._outlook_error: str | None = None
        self._rewound: set[str] = set()  # accounts whose history was sent back to the start while a window ran

    # --- the store, made when first needed ---

    @property
    def store(self) -> InboxStore:
        store = self._store
        if store is None:
            # Made once, under the lock: the request thread behind /setup and the thread that reads a new account both
            # ask at once, and two stores on one file make the second one's CREATE TABLE fail. ``stop`` swaps it under
            # the same lock, so a store is never made while another is being closed.
            with self._guard:
                if self._store is None:
                    self._store = InboxStore(self.folder / "inbox.sqlite")
                store = self._store
        return store

    @property
    def outlook_store(self) -> InboxStore:
        """The work account's mail, apart from the rest: learning, Today, suggestions and style never read this file."""
        store = self._outlook_store
        if store is None:
            with self._guard:
                if self._outlook_store is None:
                    self._outlook_store = InboxStore(self.folder / OUTLOOK_FILE)
                store = self._outlook_store
        return store

    def router(self):
        return make_router(self)

    # --- what the owner wants ---

    def _flag(self, name: str) -> bool:
        try:
            return bool(json.loads(self._flags.read_text()).get(name))
        except (OSError, ValueError, AttributeError):
            return False

    def _set_flag(self, name: str, value: bool) -> None:
        try:
            saved = json.loads(self._flags.read_text())
        except (OSError, ValueError):
            saved = {}
        saved[name] = value
        self.folder.mkdir(parents=True, exist_ok=True)
        self._flags.write_text(json.dumps(saved))

    def _allowed(self, source: str) -> bool:
        return bool(getattr(self.state.settings.privacy, source))

    def mail_on(self) -> bool:
        return self._allowed("mail") and bool(self.accounts.all())

    def messages_on(self) -> bool:
        return self._allowed("messages") and self._flag("messages")

    def on(self) -> set[str]:
        return ({"mail"} if self.mail_on() else set()) | ({"messages"} if self.messages_on() and "messages" not in self._errors else set())

    # --- what onboarding asks (see onboarding.Onboarding) ---

    def connect(self, source_id: str, base: str = "") -> ConnectResult:
        if source_id == "mail":
            base = base.rstrip("/") or self.state.settings.server.public_url.rstrip("/")
            return ConnectResult(next="open_url", url=f"{base}/connect/mail#t={self.links.mint()}")
        self._set_flag("messages", True)
        self._check_messages()
        self.wake()
        return ConnectResult(next="on_mac")

    def disconnect(self, source_id: str) -> None:
        with self._guard:
            if source_id in self._gen:
                self._gen[source_id] += 1
            self._errors.pop(source_id, None)
            if source_id == "mail":
                self.accounts.remove_all()
                self.links.clear()
                self._blocked.clear()
            else:
                self._set_flag("messages", False)
            self._phase[source_id] = None

    def _commit(self, source: str, gen: int, work):
        """Do ``work`` only if the source has not been turned off or forgotten since ``gen``. One step with the check."""
        with self._guard:
            if self._gen[source] != gen:
                raise _Stale
            return work()

    def view(self, source_id: str) -> tuple[str, str | None, int | None]:
        """(status, detail, items) for ``GET /setup``."""
        if source_id == "mail":
            if not self.accounts.all():
                return ("connecting", None, None) if self.links.active() else ("off", None, None)
            count = self.store.count("mail")
            if "mail" in self._errors:
                return "error", self._errors["mail"], count or None
            return "on", self._reading("mail") or self._unreadable(), count
        if not self._flag("messages"):
            return "off", None, None
        if "messages" in self._errors:
            return "error", self._errors["messages"], None
        if self._phase["messages"] is None:
            return "connecting", None, None
        return "on", self._reading("messages"), self.store.count("messages")

    def _unreadable(self) -> str | None:
        """What Setup says about mail that could not be read, in plain words, when there is any."""
        count = self.store.unreadable_count()
        return f"Could not read {count} message{'s' if count != 1 else ''}" if count else None

    def _reading(self, source: str) -> str | None:
        if self._phase[source] == "recent":
            return f"Reading the last {self.cfg.recent_days} days"
        if self._phase[source] == "history":
            return f"Reading {self._year[source]}" if self._year[source] else "Reading older history"
        return None

    def phase(self) -> str | None:
        """Where the reading is, for the setup screen: recent, history, or None."""
        phases = {self._phase[s] for s in self.on() if s in self._phase}
        return "recent" if "recent" in phases else "history" if "history" in phases else None

    def forget(self, source_id: str) -> None:
        """Drop what was kept of a source: its threads and cards. The facts are taken out by ``Importer.forget``."""
        with self._guard:
            if source_id in self._gen:
                self._gen[source_id] += 1
            if source_id in SOURCES:
                self.held.drop(prefix=f"{source_id}:")
            if source_id in SOURCES and (self._store is not None or (self.folder / "inbox.sqlite").exists()):
                self.store.forget(source_id)
            self._errors.pop(source_id, None)

    # --- adding a mail account ---

    def _check(self, account: Account) -> None:
        connect = partial(tls_connection, timeout=CHECK_SOCKET) if self.connect_mail is tls_connection else self.connect_mail
        sign_in(account, connect, CHECK_SOCKET).close()

    async def check_and_add(self, account: Account, token: str) -> str:
        """Sign in once to be sure it works, then keep the account. Returns the link to add another with.
        Raises ``MailError`` (safe to show). If the link was taken back while this ran, nothing is kept."""
        if not self._allowed("mail"):
            raise MailError("Mail is turned off in the server's config.")
        gen = self._gen["mail"]
        await asyncio.to_thread(self._check, account)

        def keep() -> str | None:
            fresh = self.links.spend(token)  # None if the link was taken back or ran out while we signed in
            if fresh is not None:
                self.accounts.add(account)
            return fresh

        try:
            fresh = await asyncio.to_thread(self._commit, "mail", gen, keep)
        except _Stale:
            fresh = None
        if fresh is None:
            raise MailError("This link has run out. Open mail again from June.", "link")
        self._blocked.discard(account.id)
        self._errors.pop("mail", None)
        self.wake()
        return fresh

    # --- the check for Full Disk Access ---

    def _check_messages(self) -> None:
        state = chatdb.probe(self.cfg.chat_db_path)
        if state == "no_access":
            self._errors["messages"] = access_detail()
        elif state == "missing":
            self._errors["messages"] = "Messages isn't set up on this Mac."
        else:
            self._errors.pop("messages", None)

    # --- running ---

    def start(self) -> None:
        """Begin reading in the background. Needs a running event loop."""
        self._learning = asyncio.Lock()
        self._wake = asyncio.Event()
        self._mask_unsafe_held()
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run(), name="june-inbox")

    def _mask_unsafe_held(self) -> None:
        """Facts waiting for the owner were made under older, narrower rules: the ones the rules now mask are kept with the mask in them
        (the words, the page title and the source's label), so what the owner is asked about never holds a code or a password and nothing
        is lost to a rule that masks too much. A fact with nothing safe left to keep goes. Cheap, and the same on every start."""
        from ..importer import clean, take_out_secrets

        def mask(text: str) -> str | None:
            if learn._clean_of_secrets(text) and take_out_secrets(text) == text:
                return None  # as it is
            def look(words: str) -> str:
                return learn._LONG_NUMBER.sub("(number)", clean(words, 300))  # a long number is not a secret to the cleaner: the learner's check refuses it

            masked = look(text)
            for _ in range(3):  # a mask can change how the words around it read: go on until a second look changes nothing
                again = look(masked)
                if again == masked:
                    break
                masked = again
            else:
                return ""  # still changing after three looks: not safe to keep
            if not _READABLE.search(_MASKS.sub("", masked)):
                return ""  # nothing readable left
            return None if masked == text else masked  # already as cleaned: nothing to do on the next start

        try:
            masked, gone = self.held.mask_unsafe(mask)
        except OSError as problem:
            log.warning("Couldn't check the facts waiting for you (%s)", type(problem).__name__)
            return
        if masked or gone:
            log.info("Masked %s waiting facts under the current rules, and removed %s with nothing left to read", masked, gone)
            # The owner is told once, with a count and nothing of the words: the facts are still on the list they review.
            plural = lambda n: f"{n} fact{'s' if n != 1 else ''}"  # noqa: E731
            if masked:
                title, detail = f"Masked {plural(masked)} waiting for your review", "A code or a password in them was hidden; the rest is still there."
                if gone:
                    detail += f" {plural(gone)} had nothing safe left to keep and {'was' if gone == 1 else 'were'} removed."
            else:
                title, detail = f"Removed {plural(gone)} waiting for your review", "Nothing safe was left to keep of them."
            self.state.record_change("changed", title, detail=detail, on_her_own=True)

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        with self._guard:  # nothing reads or writes the store after this; it is opened again if something asks
            store, self._store = self._store, None
            if store is not None:
                store.close()
            outlook, self._outlook_store = self._outlook_store, None
            if outlook is not None:
                outlook.close()

    def wake(self) -> None:
        if (task := self._task) is not None and self._wake is not None:
            task.get_loop().call_soon_threadsafe(self._wake.set)

    async def _run(self) -> None:
        while True:
            busy = False
            try:
                busy = await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception as problem:  # one bad round must not end the reading
                log.warning("Reading mail and Messages hit a problem (%s)", type(problem).__name__)
            pause = 5.0 if busy else float(min(self.cfg.poll_seconds, 60) if self._model_down_until > time.monotonic() else self.cfg.poll_seconds)
            try:
                await asyncio.wait_for(self._wake.wait(), pause)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def cycle(self) -> bool:
        """One round: look for new mail and messages, a step of history, and read some threads.
        Returns True when there is more to do straight away."""
        more = False
        if self.mail_on():
            more |= await self._read_mail()
        if self.outlook_on():
            more |= await self._read_outlook()
        if self.messages_on():
            more |= await self._read_messages()
        learned = await self.learn_some()
        return more or learned > 0 and self.store.has_pending(self.on())

    # --- mail ---

    def _due(self, key: str) -> bool:
        return time.monotonic() >= self._next_poll.get(key, 0.0)

    async def _read_mail(self) -> bool:
        more = False
        for account in self.accounts.all():
            if account.id in self._blocked:
                continue
            try:
                more |= await asyncio.to_thread(self._mail_step, account)
            except _Stale:
                return False  # mail was turned off or forgotten while it was being read
            except (MailError, OSError, imaplib.IMAP4.error) as problem:
                if isinstance(problem, MailError) and problem.kind == "sign_in":
                    self._blocked.add(account.id)
                    self._errors["mail"] = f"Can't sign in to {account.name}. Check the app password."
                else:
                    self._errors["mail"] = f"Can't reach {account.name}. Trying again soon."
                self._phase["mail"] = self._phase["mail"] or "ongoing"
                continue
            if "mail" in self._errors and not self._blocked:
                self._errors.pop("mail", None)
        return more

    def _mail_step(self, account: Account) -> bool:
        """The next piece of one account's reading, in a thread. True if more is waiting."""
        gen = self._gen["mail"]
        today = clock.today()
        key = f"mail:{account.id}"
        recent_since = today - dt.timedelta(days=self.cfg.recent_days)
        if self.store.cursor(f"{key}:recent") is None or self._due(key):  # each account has its own clock
            if self.store.cursor(f"{key}:recent") is None:
                self._phase["mail"] = "recent"
            self._mail_window(account, recent_since, None, gen)

            def done() -> None:
                self.store.set_cursor(f"{key}:recent", stamp(clock.now()))
                if self.store.cursor(f"{key}:history") is None:
                    self.store.set_cursor(f"{key}:history", recent_since.isoformat())

            self._commit("mail", gen, done)
            self._rewound.discard(account.id)  # the walk back starts from here anyway
            self._next_poll[key] = time.monotonic() + self.cfg.poll_seconds
        edge = dt.date.fromisoformat(self.store.cursor(f"{key}:history") or recent_since.isoformat())
        floor = today - dt.timedelta(days=365 * self.cfg.history_years)
        if edge > floor:
            earlier = max(edge - STEP, floor)
            self._phase["mail"], self._year["mail"] = "history", earlier.year
            self._mail_window(account, earlier, edge, gen)
            if account.id in self._rewound:
                # This window sent the history back to the start (see _promote): keep that, don't move on from it.
                self._rewound.discard(account.id)
                return True
            self._commit("mail", gen, lambda: self.store.set_cursor(f"{key}:history", earlier.isoformat()))
            if earlier > floor:
                return True
        self._phase["mail"], self._year["mail"] = "ongoing", None
        return False

    def _mail_window(self, account: Account, since: dt.date, before: dt.date | None, gen: int) -> None:
        session = sign_in(account, self.connect_mail)
        try:
            for folder in session.folders():
                validity = session.open(folder.name)
                uids = session.search(since, before)
                prefix = f"mail:{account.id}:{folder.name}:{validity}:"
                known = self.store.known_ids("mail", account.id, folder.name)
                present = {prefix + str(uid) for uid in uids}
                # What the server searches by is its own date for each message; so is the check for what was deleted.
                low, high = since.isoformat(), before.isoformat() if before else None
                gone = [
                    i for i, (_, day) in known.items()
                    if i not in present and day and low <= day and (high is None or day < high)
                ]  # fmt: skip
                if gone:
                    self._commit("mail", gen, lambda: self._drop(*self.store.drop(gone)))
                unread = self.store.unreadable(account.id, folder.name)
                lost = [i for i, day in unread.items() if i not in present and day and low <= day and (high is None or day < high)]
                if lost:  # deleted since: no longer counted
                    self._commit("mail", gen, lambda: self.store.drop_unreadable(lost))
                new = [uid for uid in uids if prefix + str(uid) not in known and prefix + str(uid) not in unread]
                for batch in batches(new):
                    entries, sent_to, unreadable = [], [], {}
                    for fetched in session.fetch(batch):
                        mail = mailparse.parse(fetched.raw)
                        if mail is None:
                            # No one sender in its From header (two mailboxes, a group, nobody): not read, so not kept, but not
                            # lost without a word. One log line without an address or a word of it, and it is counted in Setup.
                            log.info("A mail was not read: its From header is not one mailbox")
                            unreadable[prefix + str(fetched.uid)] = fetched.day.isoformat()
                            continue
                        entry = self._mail_entry(account, folder, prefix, fetched, mail)
                        entries.append(entry)
                        if entry.me and folder.role == "sent":  # not mail that only says it is from the owner
                            sent_to += mail.to

                    def keep() -> None:
                        if sent_to:
                            self.store.note_wrote_to(sent_to)
                        self.store.add(entries)
                        if unreadable:
                            self.store.note_unreadable(unreadable)

                    self._commit("mail", gen, keep)
                if folder.role == "sent":
                    self._commit("mail", gen, self._promote)
        finally:
            session.close()

    def _promote(self) -> None:
        """Having written to a sender can make an earlier newsletter of theirs worth reading. Its text was never
        kept, so the thread is dropped and read from the server again, every window of it."""
        if self.store.rekind():
            for account in self.accounts.all():
                self.store.set_cursor(f"mail:{account.id}:history", (clock.today() - dt.timedelta(days=self.cfg.recent_days)).isoformat())
                self._next_poll.pop(f"mail:{account.id}", None)
                self._rewound.add(account.id)

    def _mail_entry(self, account: Account, folder, prefix: str, fetched: Fetched, mail: mailparse.Mail) -> Entry:
        me = folder.role == "sent" or mail.from_addr == account.user.lower()
        root = mailparse.thread_root(mail) or "s:" + mail.subject.casefold()
        others = [name or addr.split("@")[0] for name, addr in zip(mail.to_names, mail.to) if addr != account.user.lower()]
        return Entry(
            id=prefix + str(fetched.uid),
            source="mail",
            account=account.id,
            folder=folder.name,
            thread=f"mail:{account.id}:{root}",
            title=mail.subject,
            at=fetched.arrived,
            sender="You" if me else (mail.from_name or mail.from_addr.split("@")[0]),
            me=me,
            flag="person" if me else mail.flag,
            addr=", ".join(a for a in mail.to if a != account.user.lower()) if me else mail.from_addr,  # the other side's address(es)
            people=others if me else [],
            body=mail.text,
            idate=fetched.day.isoformat(),
        )

    # --- the work account's mail (con_outlook), through Microsoft Graph ---

    def outlook_on(self) -> bool:
        """Read while the Outlook connector is signed in and approved, and mail is allowed in the config."""
        outlook = getattr(self.state, "outlook", None)
        return bool(outlook is not None and outlook.configured and outlook.status == "on" and outlook.approved and self._allowed("mail"))

    def outlook_history_days(self) -> int:
        """How far back the work account is read: ``[outlook] history_days`` (90), never past the inbox's ``history_years``."""
        wanted = getattr(getattr(self.state.settings, "outlook", None), "history_days", OUTLOOK_HISTORY_DAYS)
        return max(1, min(int(wanted), 365 * self.cfg.history_years))

    async def _read_outlook(self) -> bool:
        from ..outlook import SignedOut, Unavailable
        from ..outlook.mail import Busy, GraphMail

        reader = GraphMail(self.state.outlook)
        try:
            more = await self._outlook_step(reader)
        except _Stale:
            return False  # disconnected or forgotten while it read: nothing it found is kept
        except SignedOut:
            self._outlook_error = None  # the connector says "Sign in again" itself
            return False
        except (Unavailable, Busy):
            return False  # tried again at the next look
        self._outlook_error = None
        return more

    async def _outlook_step(self, reader) -> bool:
        gen = self._gen["outlook"]
        store = self.outlook_store
        today = clock.today()
        recent_since = today - dt.timedelta(days=min(self.cfg.recent_days, self.outlook_history_days()))
        if store.cursor("outlook:recent") is None or self._due(OUTLOOK_KEY):
            if store.cursor("outlook:recent") is None:
                self._outlook_phase = "recent"
            await self._outlook_window(reader, recent_since, None, gen)

            def done() -> None:
                store.set_cursor("outlook:recent", stamp(clock.now()))
                if store.cursor("outlook:history") is None:
                    store.set_cursor("outlook:history", recent_since.isoformat())

            await asyncio.to_thread(self._commit, "outlook", gen, done)
            self._next_poll[OUTLOOK_KEY] = time.monotonic() + self.cfg.poll_seconds
        edge = dt.date.fromisoformat(store.cursor("outlook:history") or recent_since.isoformat())
        floor = today - dt.timedelta(days=self.outlook_history_days())
        if edge > floor:
            earlier = max(edge - STEP, floor)
            self._outlook_phase = "history"
            await self._outlook_window(reader, earlier, edge, gen)
            await asyncio.to_thread(self._commit, "outlook", gen, lambda: store.set_cursor("outlook:history", earlier.isoformat()))
            if earlier > floor:
                return True
        self._outlook_phase = "ongoing"
        return False

    async def _outlook_window(self, reader, since: dt.date, before: dt.date | None, gen: int) -> None:
        from ..outlook.mail import FOLDERS

        store = self.outlook_store
        read = 0
        for folder, role in FOLDERS:
            listed, whole = await reader.window(folder, since, before)
            prefix = f"mail:{OUTLOOK_ID}:{folder}:"
            known = await asyncio.to_thread(store.known_ids, "mail", OUTLOOK_ID, folder)
            present = {prefix + message_id for message_id, _ in listed}
            low, high = since.isoformat(), before.isoformat() if before else None
            gone = [i for i, (_, day) in known.items() if i not in present and day and low <= day and (high is None or day < high)]
            if gone and whole:  # only a listing that reached its end says what is gone
                await asyncio.to_thread(self._commit, "outlook", gen, lambda: store.drop(gone))
            entries, sent_to = [], []
            for message_id, arrived in listed:
                if prefix + message_id in known:
                    continue
                raw = await reader.raw(message_id)
                mail = mailparse.parse(raw) if raw else None
                if mail is None:
                    continue
                entries.append(self._outlook_entry(folder, role, prefix + message_id, arrived, mail))
                if role == "sent":
                    sent_to += mail.to
            read += len(entries)

            def keep(entries=entries, sent_to=sent_to) -> None:
                if sent_to:
                    store.note_wrote_to(sent_to)
                store.add(entries)

            await asyncio.to_thread(self._commit, "outlook", gen, keep)
        log.info("%s: read %d messages", OUTLOOK_ID, read)  # a count, never a subject, sender or address

    @staticmethod
    def _outlook_entry(folder: str, role: str, entry_id: str, arrived: dt.datetime, mail: mailparse.Mail) -> Entry:
        me = role == "sent"
        root = mailparse.thread_root(mail) or "s:" + mail.subject.casefold()
        others = [name or addr.split("@")[0] for name, addr in zip(mail.to_names, mail.to)]
        return Entry(
            id=entry_id, source="mail", account=OUTLOOK_ID, folder=folder, thread=f"mail:{OUTLOOK_ID}:{root}",
            title=mail.subject, at=arrived, sender="You" if me else (mail.from_name or mail.from_addr.split("@")[0]), me=me,
            flag="person" if me else mail.flag, addr=", ".join(mail.to) if me else mail.from_addr, people=others if me else [],
            body=mail.text, idate=arrived.date().isoformat(),
        )

    def forget_outlook(self) -> None:
        """Drop everything read from the work account: its threads and where the reading had got to. Other mail stays."""
        with self._guard:
            self._gen["outlook"] += 1
            self._outlook_phase = None
            self._next_poll.pop(OUTLOOK_KEY, None)
            store, self._outlook_store = self._outlook_store, None
            if store is not None:
                store.close()
            for name in (OUTLOOK_FILE, OUTLOOK_FILE + "-wal", OUTLOOK_FILE + "-shm", OUTLOOK_FILE + "-journal"):
                (self.folder / name).unlink(missing_ok=True)

    def stop_outlook(self) -> None:
        """Signed out: work under way keeps nothing it read (rule 3 of the Outlook connector). What was read stays,
        unread, until it is forgotten or the same account is signed in again."""
        with self._guard:
            self._gen["outlook"] += 1
            self._outlook_phase = None

    # --- Messages ---

    async def _read_messages(self) -> bool:
        try:
            return await asyncio.to_thread(self._messages_step)
        except _Stale:
            return False
        except chatdb.ChatDbError as problem:
            self._errors["messages"] = (
                access_detail() if problem.kind == "no_access"
                else "Messages isn't set up on this Mac." if problem.kind == "missing"
                else "Can't read the Messages database."
            )  # fmt: skip
            self._phase["messages"] = self._phase["messages"] or "ongoing"
            return False

    def _messages_step(self) -> bool:
        gen = self._gen["messages"]
        path = self.cfg.chat_db_path
        now = clock.now()
        floor = now - dt.timedelta(days=365 * self.cfg.history_years)
        if self.store.cursor("messages:recent") is None or self._due("messages"):
            if self.store.cursor("messages:recent") is None:
                self._phase["messages"] = "recent"
            self.names.refresh()
            self._messages_window(path, now - dt.timedelta(days=self.cfg.recent_days), None, True, gen)

            def done() -> None:
                self._errors.pop("messages", None)
                self.store.set_cursor("messages:recent", stamp(now))
                if self.store.cursor("messages:history") is None:
                    self.store.set_cursor("messages:history", stamp(now - dt.timedelta(days=self.cfg.recent_days)))

            self._commit("messages", gen, done)
            self._next_poll["messages"] = time.monotonic() + self.cfg.poll_seconds
        edge = dt.datetime.fromisoformat(self.store.cursor("messages:history") or stamp(now))
        oldest = chatdb.oldest(path)
        floor = max(floor, oldest) if oldest else floor
        if edge > floor:
            earlier = max(edge - STEP, floor)
            self._phase["messages"], self._year["messages"] = "history", earlier.year
            self._messages_window(path, earlier, edge, False, gen)
            self._commit("messages", gen, lambda: self.store.set_cursor("messages:history", stamp(earlier)))
            if earlier > floor:
                return True
        self._phase["messages"], self._year["messages"] = "ongoing", None
        return False

    @property
    def names(self) -> Names:
        if self._names is None:
            self._names = Names(lambda: self.state.mine.store.pages(), self.cfg.address_book_path)
        return self._names

    def _messages_window(self, path: Path, since: dt.datetime, before: dt.datetime | None, check_gone: bool, gen: int) -> None:
        texts = chatdb.read(path, since, before)
        known = self.store.known_ids("messages", "mac", "")
        entries: list[Entry] = []
        for text in texts:
            entry = self._text_entry(text)
            if entry.id not in known:
                entries.append(entry)
        if check_gone:
            present = chatdb.ids_between(path, since, before)
            lo, hi = stamp(since), stamp(before) if before else None
            gone = [i for i, (at, _) in known.items() if i.removeprefix("messages:") not in present and at >= lo and (hi is None or at < hi)]
            if gone:
                self._commit("messages", gen, lambda: self._drop(*self.store.drop(gone)))
        self._commit("messages", gen, lambda: self.store.add(entries))

    def _text_entry(self, text: chatdb.Text) -> Entry:
        names = self.names
        if text.group:
            who = [names.lookup(h) for h in text.others]
            known = [n for n in who if n]
            title = text.chat_name or ", ".join(known[:3]) or "Group chat"
            sender = "You" if text.me else (names.lookup(text.handle) or "Someone")
            flag, people = "group", known
        else:
            other = text.others[0] if text.others else text.handle
            name = names.lookup(other)
            title, sender = name or "Unknown", "You" if text.me else (name or "Unknown")
            flag, people = ("person" if name else "skip"), ([name] if name and text.me else [])
        return Entry(
            id=f"messages:{text.guid}", source="messages", account="mac", folder="", thread=f"messages:{text.chat}",
            title=title, at=text.at, sender=sender, me=text.me, flag=flag, people=people, body=text.text,
        )  # fmt: skip

    # --- what was deleted at the source ---

    def _drop(self, changed: set[str], emptied: set[str]) -> None:
        """Messages are gone. Threads with nothing left lose their facts; the others are read again."""
        by_source: dict[str, list[str]] = {}
        for key in emptied:
            by_source.setdefault(key.split(":", 1)[0], []).append(key)
        for source, keys in by_source.items():
            self.held.drop(keys)
            self.state.importer.drop(source, keys)

    # --- learning ---

    def model(self):
        """The model at home, or None. Mail and Messages are never read by a cloud model: on a server that
        runs on Claude, ``state.brain`` is Claude, so this takes the model at home (``local_brain``) instead."""
        brain = self.state.local_brain if hasattr(self.state, "local_brain") else self.state.brain
        return None if brain is None or getattr(brain, "where", "local") == "cloud" else brain

    async def learn_some(self, limit: int | None = None) -> int:
        """Read some threads with the local model and put what it learns in the wiki. Returns how many were read.

        The background worker can call this too: only one runs at a time."""
        brain = self.model()
        if brain is None or not self.on() or self._learning is None or self._learning.locked() or time.monotonic() < self._model_down_until:
            return 0
        async with self._learning:
            gens = dict(self._gen)  # what is read now is dropped if its source is turned off or forgotten meanwhile
            batch = await asyncio.to_thread(self.store.pending, limit or self.cfg.learn_batch, self.on())
            if not batch:
                return 0
            owner = clean(self.state.settings.you.name, 40) or "Me"
            today = clock.today()
            read: list[tuple[Thread, learn.Verdict | None]] = []
            for thread in batch:
                lines = await asyncio.to_thread(self.store.lines, thread.key, learn.MOST_LINES)
                try:
                    verdict = await learn.judge(brain, thread.title, thread.source, lines, owner, today, thread.verdict)
                except ModelError:
                    self._model_down_until = time.monotonic() + ASK_SECONDS
                    break
                read.append((thread, verdict))
            if not read:
                return 0
            await asyncio.to_thread(self._file, read, owner, gens)
            return len(read)

    def _file(self, read: list[tuple[Thread, learn.Verdict | None]], owner: str, gens: dict[str, int]) -> None:
        """Put what the model made of the threads in the wiki, unless their source was turned off meanwhile.
        An answer that could not be read changes nothing that was learned before: the thread is only not asked again
        until it changes."""
        with self._guard:  # the check and the writing are one step, so a forget can't be undone by a slow model
            live = self.on()
            read = [(t, v) for t, v in read if self._gen[t.source] == gens[t.source] and t.source in live]
            by_source: dict[str, dict[str, list[tuple]]] = {}
            for thread, verdict in read:
                if verdict is not None:
                    facts = self.held.allowed(thread.key, self._facts(thread, verdict, owner))  # not what the owner removed
                    if thread.source == "mail" and self.store.first_time(thread.key):
                        # Someone the owner never wrote to: nothing goes into the wiki until the owner keeps it.
                        senders = [(clean(name, 60), address) for name, address in self.store.senders(thread.key)]
                        self.held.hold(thread.key, facts[: learn.MOST_FIRST_TIME_FACTS], senders)  # who wrote it is kept with each
                        facts = []
                    else:
                        self.held.hold(thread.key, [])
                    by_source.setdefault(thread.source, {})[thread.key] = facts
            for source, items in by_source.items():
                self.state.importer.file(source, items)
            for thread, verdict in read:
                if verdict is None:
                    self.store.mark_unread(thread.key, thread.version)
                else:
                    kept = verdict.card_data()
                    if thread.verdict.get("personal"):
                        kept["personal"] = True  # once a thread holds something that stays personal, its cards stay quiet
                    self.store.mark_learned(thread.key, thread.version, kept)
                    if verdict.instructs and thread.source == "mail":
                        self._tell_about_orders(thread)

    def _tell_about_orders(self, thread: Thread) -> None:
        """A mail tried to give June orders (the model that read it says so). Nothing it asked was done, and nothing is changed
        about that: June has no tool while she reads. The owner is told, once for each thread: What June Did gets an entry,
        so the evening recap has its line, and Today a card (``cards.py``). Both say who sent it by address and use none of
        the mail's words."""
        address = self.store.last_sender_address(thread.key)
        try:
            self.state.activity.record(
                "other", "A mail tried to give June orders",
                detail=f"From {address}. June ignored it." if card_builder.SAFE_ADDRESS.match(address) else "June ignored it.",
                on_her_own=True, noun=MAIL_ORDERS, key=f"mail_orders:{thread.key}",
            )
        except Exception as problem:  # the log is a bonus: it never fails the reading
            log.warning("Couldn't say that a mail tried to give orders (%s)", type(problem).__name__)

    @staticmethod
    def _facts(thread: Thread, verdict: learn.Verdict, owner: str) -> list[tuple]:
        """Every fact from a thread: what the model wrote, plus what it says is coming up, so each lives in the wiki with its source."""
        kind = LEAVES[thread.source]
        digest = hashlib.sha256(f"{thread.source}:{thread.key}".encode()).hexdigest()[:16]
        title = clean(thread.title, 70) or "Conversation"
        source = PageSource(kind=kind, id=f"src_{digest}", title=title if thread.source == "mail" else f"Messages with {title}")
        day = thread.last_at.astimezone(clock.now().tzinfo).date()
        one = thread.people[0] if len(thread.people) == 1 and thread.kind == "person" else owner
        facts = [(about, k, text, day, source, thread.last_at) for about, k, text in verdict.facts]
        for item in verdict.events:
            facts.append((one, "person", f"{item['what']} ({item['when'][:10]})", day, source, thread.last_at))
        for item in verdict.deliveries:
            facts.append(("Orders", "project", f"{item['what']} should arrive {item['when'][:10]}", day, source, thread.last_at))
        for item in verdict.promises:
            if item.get("done"):
                continue  # a promise that is kept is not noted as one to keep
            to = item.get("to") or ""
            page = to if to and to.casefold() != owner.casefold() and "@" not in to else owner
            by = f", by {item['by'][:10]}" if item.get("by") else ""
            facts.append((page, "person", f"You said you'd {item['what']}{by}", day, source, thread.last_at))
        return facts

    # --- Today ---

    def cards(self, now: dt.datetime | None = None, calendar=()) -> list[Card]:
        """Today's cards from mail and Messages. ``calendar`` is today's own, as (start, title, all day): an event that is on it
        gets no second card from the mail that tells about it."""
        on = self.on()
        if not on or not (self.folder / "inbox.sqlite").exists():
            return []
        return card_builder.build(self.store, self.cfg, now or clock.now(), on, calendar)


    # --- what June's chat tools read (see agent_tools.py) ---

    def kept(self) -> bool:
        """Whether anything has been read yet: the store is not made just to be looked in."""
        return self._store is not None or (self.folder / "inbox.sqlite").exists()

    def readable(self, withheld=()) -> set[str]:
        """The sources a tool may look in: connected (an account is signed in, Messages is on) and allowed in the config,
        and not kept home from the model that asks. What was kept of a source you disconnected is not read."""
        found = set()
        if self.kept():
            connected = {"mail": self.mail_on(), "messages": self.messages_on()}
            found = {source for source in SOURCES if connected[source] and source not in withheld}
        # The work account: kept home when its own id or mail as a whole is in never_send.
        if self.outlook_on() and (self._outlook_store is not None or (self.folder / OUTLOOK_FILE).exists()) and not {OUTLOOK_ID, "mail"} & set(withheld):
            found.add("outlook")
        return found

    def find(self, words: list[str], person: str, sources: set[str], since, before, limit: int) -> list[Thread]:
        found = self.store.find(words, person, sources - {"outlook"}, since, before, limit) if sources - {"outlook"} else []
        if "outlook" in sources:
            found += self.outlook_store.find(words, person, {"mail"}, since, before, limit)
        return sorted(found, key=lambda thread: thread.last_at, reverse=True)[:limit]

    def last_body(self, thread: Thread) -> str:
        return (self.outlook_store if is_outlook(thread.key) else self.store).last_body(thread.key)

    async def open(self, name: str, sources: set[str]) -> tuple[Thread, list[dict], bool] | None:
        """One thread by the id ``find`` gave it: (the thread, its messages oldest first, whether they were read
        again from the source). None if there is no such thread among ``sources``.

        Once June has read a thread its messages' own words are emptied from the store, so they are read again
        from where they came from (the mail server, the Messages database): read-only, and the codes and sign-in
        links are taken out again. When that can't be done now, what is still kept comes back, which may be nothing."""
        if name.startswith("work_"):
            if "outlook" not in sources:
                return None
            thread = await asyncio.to_thread(self.outlook_store.thread_for, name)
            if thread is None:
                return None
            rows = await asyncio.to_thread(self.outlook_store.messages_of, thread.key)  # never learned, so its words are kept
            return thread, [{"at": r["at"], "sender": r["sender"], "me": r["me"], "text": r["body"]} for r in rows if r["body"]], False
        thread = await asyncio.to_thread(self.store.thread_for, name)
        if thread is None or thread.source not in sources:
            return None
        rows = await asyncio.to_thread(self.store.messages_of, thread.key)
        fresh = None
        if thread.kind != "bulk":  # a newsletter was never read, and is not read now
            fresh = await self._again(thread, rows)
        if fresh:  # nothing found again (the account is gone, the folder was rebuilt) counts like not reaching it
            return thread, fresh, True
        kept = [{"at": r["at"], "sender": r["sender"], "me": r["me"], "text": r["body"]} for r in rows if r["body"]]
        return thread, kept, False

    async def _again(self, thread: Thread, rows: list[dict]) -> list[dict] | None:
        if self._looking >= LOOK_AT_ONCE:
            return None  # reads under way haven't ended: no more threads, and no more sockets
        self._looking += 1
        opened: list = []  # the mail sessions this read opened, so a read that runs out of time can drop them
        try:
            work = self._again_messages if thread.source == "messages" else self._again_mail
            return await asyncio.wait_for(asyncio.to_thread(work, thread, rows, opened), LOOK_SECONDS)
        except (asyncio.TimeoutError, chatdb.ChatDbError, MailError, OSError, imaplib.IMAP4.error) as problem:
            log.info("Couldn't read a thread again (%s)", type(problem).__name__)  # never the words of it, or of the server
            return None
        finally:
            self._looking -= 1
            for session in opened:  # the read ended or ran out of time: the connection goes now, and a call stuck on it with it
                session.abort()

    def _again_messages(self, thread: Thread, rows: list[dict], opened: list) -> list[dict]:
        chat = thread.key.removeprefix("messages:")
        edge = dt.timedelta(seconds=1)
        since = max(thread.first_at, thread.last_at - LOOK_BACK) - edge  # a chat of years: only the end of it is wanted
        found = chatdb.read(self.cfg.chat_db_path, since, thread.last_at + edge, chat)
        entries = [self._text_entry(text) for text in found]
        return [{"at": e.at, "sender": e.sender, "me": e.me, "text": redact_all(e.body)} for e in entries]

    def _again_mail(self, thread: Thread, rows: list[dict], opened: list) -> list[dict]:
        wanted: dict[tuple[str, str], dict[int, tuple[str, bool]]] = {}  # (account, folder) -> uid -> (validity it was kept under, written by you)
        for row in rows[-LOOK_AT:]:  # only the newest are wanted
            head, _, uid = row["id"].rpartition(":")
            _, _, validity = head.rpartition(":")
            if uid.isdigit():
                wanted.setdefault((row["account"], row["folder"]), {})[int(uid)] = (validity, row["me"])
        accounts = {account.id: account for account in self.accounts.all()}
        found: list[dict] = []
        for (account_id, folder), uids in wanted.items():
            account = accounts.get(account_id)
            if account is None:
                continue
            connect = partial(tls_connection, timeout=LOOK_SOCKET) if self.connect_mail is tls_connection else self.connect_mail
            session = sign_in(account, connect, LOOK_SOCKET)
            opened.append(session)
            try:
                validity = session.open(folder)
                same = [uid for uid, (kept, _) in uids.items() if kept == validity]  # a folder rebuilt since: the numbers mean nothing
                for batch in batches(same):
                    for fetched in session.fetch(batch):
                        mail = mailparse.parse(fetched.raw)
                        if mail is None:
                            continue
                        me = uids[fetched.uid][1]
                        who = "You" if me else (mail.from_name or mail.from_addr.split("@")[0])
                        found.append({"at": fetched.arrived, "sender": who, "me": me, "text": redact_all(mail.text)})
            finally:
                session.close()
                session.dispose()  # this thread is the one that was reading: closing is safe here, and it also ends an aborted read
        return sorted(found, key=lambda line: line["at"])

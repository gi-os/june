"""The gate: the one door every action June takes passes through.

The model asks for a tool. ``State._use_tool`` works out what that would do and hands it here as a
*hand*: the action as data, with nothing done yet. The gate asks the Sentinel (policy, floors,
limits, pause, taint), turns an ``ask`` into the approval the caller already has (a Desk task's
approval, or a card in chat), checks again at the moment of running, carries the hand out and
records how it went in the audit log.

Only this module calls the executors: running a command, writing a file, a skill, a fact or the pinned profile,
moving, clicking, typing and filling forms in June's browser, and calling another tool server.
``tests/test_gate.py`` fails if any other module calls one of them, or if a tool has no kind.

Use it::

    acted = await state.gate.act("file.write", path, why, turn, hands.write_file(workspace, path, text))
    if acted.ran:        # done; acted.value is what the executor returned
        ...
    elif acted.waiting:  # needs the owner's OK and there is no Desk approval: make the card,
        ...              # and have its action call gate.do(acted.decision, hand, approval=card id)
    else:                # refused, or they said no: acted.why_not says why
        ...

Grants (``grants.py``): when the Sentinel's answer is ``ask``, the gate asks the grants the owner made before it asks
the owner. A grant covers its kind and target (and origin) for what started the turn: ``turn["trigger"]`` (you,
schedule, app), ``turn["source"]`` (the job) and ``turn["task"]`` (the Desk task, chat reply or scheduled run). Code
that has no turn at hand gets them from ``ACTING``, set where a turn starts. An action under a grant runs with no
card, is logged with the grant's id and rule ``grant``, and counts against the grant's cap and the day's caps. After
outside text, a grant covers an action only when what it sends (``says``) is all in the owner's own words: a hostile
page can't get its own text typed or posted under a grant made for that site or tool.

Research (``research.py``, contract 0.11): a research task's turn has ``agent`` ``research``. The gate refuses it every
kind outside ``RESEARCH_MAY`` (reading the open web), whatever the owner's settings say.

Taint (``taint.py``): a turn is tainted once outside text is in front of its model. ``Gate.taint(turn, source)``
marks it, whatever the source: ``page``, ``tool``, ``command``, ``mail``, ``messages``, ``calendar`` or ``file``
for what a tool read in this turn, and ``earlier``, ``memory``, ``skill``, ``checkin`` or ``schedule`` for what the
turn started with.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import functools
import shlex
from collections.abc import Awaitable, Callable
from typing import Any

from . import commands as _commands
from .sentinel import KINDS, UNKNOWN, AuditError, Decision, Sentinel
from .taint import READ_NOW, said_by_owner

# Every tool June's model can call, and the kinds it can pass the gate as. ``tests/test_gate.py``
# checks that each tool in ``brain.TOOLS`` is here and that each kind is one the Sentinel knows.
TOOL_KINDS: dict[str, tuple[str, ...]] = {
    "search_memory": ("memory.read",),
    "remember": ("memory.write",),
    "read_skill": ("memory.read",),
    "save_skill": ("skill.write",),
    "run_command": ("command.safe", "command.workspace", "command.run"),
    "read_file": ("file.read",),
    "write_file": ("file.write",),
    "list_files": ("file.list",),
    "browser_open": ("browser.navigate",),
    "browser_read": ("browser.read",),
    "browser_click": ("browser.navigate", "browser.click", "browser.checkout"),  # a link, a control, a purchase
    "browser_type": ("browser.search", "browser.type", "browser.submit"),
    "browser_scroll": ("browser.read",),
    "browser_back": ("browser.navigate",),
    "browser_sign_in": ("browser.signin",),
    "browser_pay": ("browser.checkout",),
    "browser_ask_for_help": ("owner.ask",),
    "what_i_can_do": ("memory.read",),  # her own setup: a read, so a policy file that can't be read stops it too
    # agent_tools.py: what the server already holds, and things for later.
    "search_messages": ("mail.read", "messages.read"),
    "read_message": ("mail.read", "messages.read"),
    "calendar": ("calendar.read",),
    "day": ("calendar.read",),  # their day as the day page shows it: events with the calendar, places and photos with it
    "june_did": ("memory.read",),  # What June Did: her own record of what she changed
    "draft": ("draft.write",),
    "remind_me": ("reminder.write",),  # the Reminders group in Autonomy; schedule_task is Plan work for later (job.create)
    "schedule_task": ("job.create",),
    "scheduled": ("memory.read", "job.cancel"),
    # app_tools.py: the small apps June makes (apps.py). Making, changing and removing one always ask.
    "list_apps": ("app.read",),
    "make_app": ("app.write",),  # June makes or changes one of her own apps: one kind, as in the contract's Autonomy table
    "change_app": ("app.write",),
    "remove_app": ("app.remove",),
    "add_to_reminders": ("reminders.add",),
    "complete_reminder": ("reminders.done",),
    "suggest_pinned": ("pinned.write",),  # June offers a line for their profile or instructions: a card, never a change
}


def agent_kind(name: str, args: dict) -> tuple[str, str]:
    """The kind an agent tool (``agent_tools.py``) passes the gate as, and its target for the log."""
    if name in ("search_messages", "read_message"):
        source = str(args.get("source") or args.get("id") or "").strip().lower()
        return ("messages.read" if source.startswith(("messages", "chat_")) else "mail.read"), name
    if name == "scheduled":
        cancel = str(args.get("cancel") or "").strip()
        return ("job.cancel", cancel) if cancel else ("memory.read", name)
    if name in ("remind_me", "schedule_task"):
        return ("reminder.write" if name == "remind_me" else "job.create"), str(args.get("title") or args.get("text") or "")[:80]
    if name == "add_to_reminders":
        items = args.get("items")
        first = items[0] if isinstance(items, list) and items else ""
        return "reminders.add", str(first.get("title") if isinstance(first, dict) else first)
    if name == "complete_reminder":
        return "reminders.done", str(args.get("title") or "")
    return TOOL_KINDS.get(name, ("unknown",))[0], name
# A tool from another tool server: ``mcp.trusted`` when the owner set it to run at once in the config.
MCP_KINDS = ("mcp.call", "mcp.trusted")

# What a research task may do (contract 0.11, Research): read the open web. Every other kind is refused for it,
# whatever the autonomy settings say: no sign-ins, secrets, money, mail, messages, connectors, apps, memory, files,
# commands, reminders, calendar, jobs, and no research of its own.
RESEARCH_MAY = frozenset({
    "research.run", "net.fetch", "browser.navigate", "browser.click", "browser.read", "browser.search", "browser.type",
    "browser.submit", "browser.download",
})  # fmt: skip

# What marks a turn as having read text from outside. ``tainted`` is the gate's own; the others are
# the flags older code (and open branches) set, counted too so a merge cannot drop one.
TAINT_FLAGS = ("tainted", "browsed", "fetched", "read")


# What a task that came back cold (issue 410) always asks about: anything that spends, and anything that can send. A click
# can send a form, typing can save or send by itself, and a tool or an app can send as the owner.
COLD_ASKS = frozenset({kind for kind, spec in KINDS.items() if spec.spends} | {
    "mail.send", "message.send", "browser.submit", "browser.upload", "browser.click", "browser.type", "mcp.call", "app.change",
})


@dataclasses.dataclass(frozen=True)
class Acting:
    """What the action belongs to: the task (a Desk task, a chat reply, a scheduled run) and what started it."""

    task: str = ""
    trigger: str = "you"  # you, schedule or app (contract 0.10)
    source: str = ""  # the job (or later the app) that started it
    said: str = ""  # what the owner asked in it, in their own words ("" for a job June runs by herself)


# Set where a turn starts (``State.think``, ``State._work_on``), for code deep in a turn that has no ``turn`` at hand.
ACTING: contextvars.ContextVar[Acting] = contextvars.ContextVar("june_acting", default=Acting())


def acting(turn: dict | None = None) -> Acting:
    """What the action in ``turn`` belongs to, or else the turn running now."""
    if turn and turn.get("task"):
        said = turn.get("owner_said", turn.get("asked", ""))
        return Acting(str(turn["task"]), str(turn.get("trigger") or "you"), str(turn.get("source") or ""), str(said or ""))
    return ACTING.get()


class Refused(Exception):
    """The gate stopped a hand at the moment of running. The message says why, in plain words."""


class JunePaused(Exception):
    """June is paused: a Desk task stops at its next step."""


class Hand:
    """One thing June would do, not done yet. Only ``Gate`` carries it out."""

    __slots__ = ("what", "_go", "_outcome", "turn")

    def __init__(self, what: str, go: Callable[[], Awaitable[Any]], outcome: Callable[[Any], str] | None = None) -> None:
        self.what = what
        self._go = go
        self._outcome = outcome  # turns what the executor returned into a word for the log
        self.turn: dict | None = None  # the turn it belongs to, set by ``Gate.act`` (a command in the workroom needs it)


def marking(hand: Hand, before: Callable[[], None]) -> Hand:
    """The same hand, saying ``before`` right before it does its step. Whatever stops it earlier (the gate's last look, a
    refusal) never reaches ``before``: nothing had moved."""
    go = hand._go

    async def marked() -> Any:
        before()
        return await go()

    return Hand(hand.what, marked, hand._outcome)


def _sync(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Callable[[], Awaitable[Any]]:
    async def go() -> Any:
        return function(*args, **kwargs)

    return go


# Local git subcommands in ``commands.SAFE_GIT`` that change the workspace. They run without a card, but
# they are not reads: a paused June doesn't run them.
GIT_WRITES = {"add", "commit", "restore", "switch", "checkout", "branch"}
# ``git branch`` options. Only these are known to leave the branches as they are; any other option, an
# abbreviation git would accept (--del, --unset-up) or a grouped short flag with another letter (-rd), counts
# as a change. A name after a listing-only option still makes a branch, unless an option puts it in list mode.
_BRANCH_LISTS = {"--list", "--show-current", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at"}
_BRANCH_READ_LONG = _BRANCH_LISTS | {"--all", "--remotes", "--verbose", "--sort", "--format", "--color", "--no-color",
                                     "--column", "--no-column", "--abbrev", "--no-abbrev", "--ignore-case", "--omit-empty"}
_BRANCH_READ_SHORT = set("arvli")  # -a -r -v -l -i, alone or grouped (-av)
_BRANCH_VALUES = {"--sort", "--format", "--points-at"}  # their value can be the next word, even one starting with -
_BRANCH_OPTIONAL = {"--contains", "--no-contains", "--merged", "--no-merged"}  # an optional value: never an option


def _git_writes(words: list[str]) -> bool:
    if words[:1] != ["git"] or len(words) < 2 or words[1] not in GIT_WRITES:
        return False
    if words[1] != "branch":
        return True
    names, listing, args, at = [], False, words[2:], 0
    while at < len(args):
        word, at = args[at], at + 1
        if word == "--":
            names += args[at:]
            break
        if word.startswith("--"):
            option = word.split("=", 1)[0]
            if option not in _BRANCH_READ_LONG:
                return True
            listing = listing or option in _BRANCH_LISTS
            if "=" in word or at >= len(args):
                continue
            if option in _BRANCH_VALUES:
                at += 1  # --sort refname: the word after is the option's value, not a branch name
            elif option in _BRANCH_OPTIONAL and not args[at].startswith("-"):
                at += 1  # --merged main; but in --merged -D x, -D is an option and is checked as one
        elif word.startswith("-") and len(word) > 1:
            if any(letter not in _BRANCH_READ_SHORT for letter in word[1:]):
                return True
        else:
            names.append(word)
    return bool(names) and not listing  # git branch [-a|-v|…] <name> makes one


def safe_kind(line: str) -> str:
    """For a line ``Commands.is_safe`` passed: ``command.workspace`` if a part of it changes the workspace, else
    ``command.safe`` (a read)."""
    for part in _commands.Commands.parts(line):
        try:
            words = shlex.split(part)
        except ValueError:
            return "command.workspace"
        if _git_writes(words):
            return "command.workspace"
    return "command.safe"


# --- the hands ----------------------------------------------------------------------------------


def command(commands: _commands.Commands, line: str, *, shell: bool, folder: str = "") -> Hand:
    """A command in June's workspace: in the workroom when ``commands.where`` says so, else here. Returns (exit code,
    output). Where is decided when it runs, since a card can wait a long time."""

    async def go() -> tuple[int, str]:
        if commands.where(line, shell=shell) == "room":
            return await commands.run_in_room(line, folder=folder, turn=hand.turn)
        stop = _commands.StopHandle()
        token = _commands.CURRENT_STOP.set(stop)  # the worker thread takes this context with it
        try:
            work = asyncio.ensure_future(asyncio.to_thread(commands.run, line, shell=shell, folder=folder))
        finally:
            _commands.CURRENT_STOP.reset(token)
        try:
            return await asyncio.shield(work)  # the thread is not the caller's to drop: it ends only when the command has
        except asyncio.CancelledError:
            # The task was stopped. The command is ended (its group, after a short grace time, then killed) and waited for, so
            # nothing it started runs on after the task is gone. Only then does the cancellation go on, and the gate records it.
            await asyncio.to_thread(stop.stop)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(work), _commands.GRACE_SECONDS + 10)
            raise

    hand = Hand("command", go, lambda result: f"exit {result[0]}")
    return hand


def write_file(workspace, path: str, content: str, *, first: Callable[[], Any] | None = None) -> Hand:
    """``first`` runs just before the write, when it is carried out (an approval can wait a long time): to note what the
    file said then."""

    def go() -> str:
        if first is not None:
            first()
        return _commands.write_file(workspace, path, content)

    return Hand("write a file", _sync(go), lambda said: "ok" if said.startswith("Wrote") else "not written")


def remember(state, about: str, kind: str, fact: str, said: str, *, cloud: bool, origin: str | None = None, asked_for: bool = False) -> Hand:
    """``origin``: ``outside`` for a fact noted after outside text, ``yours`` for one of whole sentences of theirs that they
    approved with their key (see ``State.remember``). ``asked_for``: they asked."""
    more = {"origin": origin} if origin else {}
    if asked_for:
        more["asked_for"] = True
    return Hand("note a fact", _sync(state.remember, about, kind, fact, said, cloud=cloud, **more))


def save_skill(skills, name: str, description: str, instructions: str, *, first: Callable[[], Any] | None = None) -> Hand:
    """Returns (skill, new, commit, changed), as ``SkillStore.save_noting`` does: ``changed`` is its own word, under its lock,
    on whether the save changed anything. ``first`` runs just before it is saved, when it is carried out."""

    def go():
        if first is not None:
            first()
        return skills.save_noting(name, description, instructions)

    return Hand("save a skill", _sync(go))


def app(what: str, work: Callable[[], Any], outcome: Callable[[Any], str] | None = None) -> Hand:
    """Making, changing or removing an app, or offering one (``apps.py``). ``work`` starts the sandbox and writes
    files, so it runs on a thread."""

    async def go() -> Any:
        return await asyncio.to_thread(work)

    return Hand(what, go, outcome)


def pinned_write(pinned, field: str, text: str, proposal_id: str, was: str) -> Hand:
    """An approved change to the owner's profile or instructions (``pinned.py``), from the text ``was`` that the owner
    saw it change. Returns the change's id."""
    return Hand(f"change the {field}", _sync(pinned.apply, field, text, proposal_id, was), lambda change: "ok" if change else "not changed")


def goto(backend, url: str) -> Hand:
    return Hand("open a page", lambda: backend.goto(url))


def back(backend) -> Hand:
    return Hand("go back", lambda: backend.back())


def scroll(backend, dy: float) -> Hand:
    return Hand("scroll", lambda: backend.scroll(0, dy))


def click(backend, ref: str) -> Hand:
    return Hand("click", lambda: backend.click_ref(ref))


def click_marked(backend, pin: str) -> Hand:
    """The element approved, if it is still the same one. Returns whether it was clicked."""
    return Hand("click", lambda: backend.click_marked(pin), lambda done: "ok" if done else "page changed")


def type_into(backend, ref: str, text: str, submit: bool) -> Hand:
    return Hand("type", lambda: backend.type_ref(ref, text, submit))


def type_marked(backend, pin: str, text: str, submit: bool) -> Hand:
    return Hand("type", lambda: backend.type_marked(pin, text, submit), lambda done: "ok" if done else "page changed")


def issue_card(cards, proposal_id: str, amount: str, currency: str, merchant: str, origin: str) -> Hand:
    """A one-time card for one approved purchase (``cards.py``). Returns its record and the stand-in for its number."""
    return Hand("make a one-time card", lambda: cards.issue(proposal_id, amount, currency, merchant, origin), lambda made: f"card ending {made[0].last4}")


def fill_one_time_card(backend, vault, stand_in: str, origin: str, may=None) -> Hand:
    """A one-time card into the checkout: the vault gives the number for the stand-in once, only on the origin the
    owner approved, at the moment it is typed in. It goes nowhere else (never the log), and is dropped after. ``may``
    says, at the last moment, whether anything may be filled now (not while June waits on a person check)."""

    async def go() -> str:
        if may is not None and not may():
            return "checking"
        details = vault.redeem(stand_in, origin)
        if details is None:
            return "gone"
        try:
            return await backend.fill_card(details, origin, may=may)
        finally:
            details.clear()

    return Hand("fill the card", go, str)


def open_card_and_press(cards, card_id: str, backend, pin: str, opened: Callable[[], None] | None = None) -> Hand:
    """A one-time card is opened for its charge only now, when the gate has already held the cost (``Gate.do`` runs
    the caps first), and the order button is pressed. Until this moment nothing can charge it. ``opened`` is said once the
    card is open, right before the press: from there a failure may have paid. Returns whether it was pressed."""

    async def go() -> bool:
        await cards.open(card_id)
        if opened is not None:
            opened()
        return await backend.click_marked(pin)

    return Hand("press the order button", go, lambda done: "ok" if done else "page changed")


def fill_login(backend, username: str, password: str, approved_url: str, may=None) -> Hand:
    """The password goes from the password manager into the page, and nowhere else (never the log). ``may`` is asked
    right before it goes in (not while June waits on a person check)."""
    return Hand("sign in", lambda: backend.fill_login(username, password, approved_url, may=may), str)


def fill_card(backend, card: dict, origin: str, may=None) -> Hand:
    """The card goes from the password manager into the checkout, and nowhere else (never the log). ``may`` is asked
    right before each field is filled."""
    return Hand("fill the card", lambda: backend.fill_card(card, origin, may=may), str)


def draft_to_mail(writer, draft_id: str, to: list[str], subject: str, text: str, *, account: str | None = None, replace=None, reply: str | None = None) -> Hand:
    """Put an email draft in the owner's Drafts folder (``inbox/drafts_folder.py``). Returns the ``Copy`` that was made.
    ``reply`` is the Message-ID of the mail it answers, so the copy shows in their mail app as a reply."""
    return Hand(
        "save a draft", lambda: asyncio.to_thread(writer.file_draft, draft_id, to, subject, text, account=account, replace=replace, reply=reply),
        lambda copy: "ok",
    )


def draft_taken_back(writer, copy) -> Hand:
    """Take a copy June made out of the Drafts folder. Returns ``removed``, ``gone`` or ``changed`` (see ``ImapDrafts.remove_copy``)."""
    return Hand("remove a draft", lambda: asyncio.to_thread(writer.remove_copy, copy), lambda said: "ok" if said == "removed" else said)


def reminders_added(gate, tools, reminders: list[dict]) -> Hand:
    """Add these (already worked out, and shown) to their Reminders app, through the phone. An approval can wait: when it
    runs, each title is checked again, so a rule made meanwhile for any one of them holds the whole batch."""

    async def go():
        for reminder in reminders:  # all of them, the one the batch was asked about too
            decision = await gate.check("reminders.add", reminder["title"], count=False)
            if decision.denied:
                raise Refused(decision.reason)
        return tools.add_to_reminders({}, reminders)

    return Hand("add to Reminders", go)


def reminder_ticked(tools, item: dict) -> Hand:
    """Tick this reminder (already found, and shown) off in their Reminders app, through the phone."""
    return Hand("tick off a reminder", _sync(tools.complete_reminder, {}, frozenset(), item))


def agent_tool(tools, name: str, arguments: dict, turn: dict) -> Hand:
    """One of the agent tools (mail, calendar, drafts, things for later). Returns (what to tell the model, line)."""
    return Hand(name, lambda: tools.run(name, arguments, turn))


def app_call(runtime, record, manifest, account: str, tool, arguments: dict) -> Hand:
    """One of an app's tools, in its room (``app_packages/runtime.py``). Returns (what came back, whether it failed)."""
    return Hand(
        "use an app's tool", lambda: runtime.call_tool(record, manifest, account, tool, arguments), lambda sent: "failed" if sent[1] else "ok"
    )


def app_view(packages, install_id: str, action: str | None = None, values: dict | None = None, *, strict: bool = False) -> Hand:
    """An installed package's view, in its room (``app_packages/packages.py``, ``look``). Returns its blocks. ``strict``
    (an action) raises when the run fails, where a plain look keeps the last good view."""
    return Hand("run an app's view", lambda: packages.look(install_id, action, values, strict=strict))


def push(apns, token: str, environment: str, payload: dict | Callable[[], dict], **how) -> Hand:
    """One push to one of the owner's phones, through Apple (``push.Apns.send``). Returns a ``push.Delivery``.

    ``payload`` may be a function: it is called when the push is really sent, after the gate has decided, so what it
    says is what the settings say at that moment (the owner may have turned on private pushes meanwhile)."""
    return Hand("push", lambda: apns.send(token, environment, payload() if callable(payload) else payload, **how), lambda sent: "ok" if sent.ok else "failed")


def tick_off(state, item_id: str, card=None) -> Hand:
    """Ask the phone to tick one of their reminders off (``State.reminder_done``). Returns the card, as it is now."""
    return Hand("tick off a reminder", _sync(state.reminder_done, item_id, card))


def sign_in(work) -> Hand:
    """Starting a connector's sign-in, or checking that the service still lets June in (``Connectors.connect``)."""
    return Hand("sign in to a service", work)


def connect(connector, about: str | None = None) -> Hand:
    """Say yes to a service June signed in to (``connectors.Connector.approve``): after this its tools are hers to use.
    ``about`` names the sign-in the OK is for, for a connector that checks it (Outlook): any other is left alone."""
    return Hand("connect a service", connector.approve if about is None else functools.partial(connector.approve, about))


def mcp_call(hub, server: str, tool: str, arguments: dict, session: int | None = None, account: str | None = None) -> Hand:
    """A tool on another tool server, by its own names. Returns (what came back, whether it failed). ``session`` is a
    connector's sign-in the OK was for: after you sign in again (perhaps as someone else), it doesn't run. ``account`` is
    the connector's account it is for."""
    return Hand("call a tool server", lambda: hub.call_tool(server, tool, arguments, session, account), lambda sent: "failed" if sent[1] else "ok")


def research(browse: Callable[[], Awaitable[Any]]) -> Hand:
    """A research run (``research.py``): reads the open web in a room of its own and returns its report."""
    return Hand("look it up", browse, str)


def read_page(reader, url: str) -> Hand:
    """One page read for a research run, in its own room. Returns the page."""
    return Hand("read a page", lambda: reader.read(url), lambda page: "ok" if getattr(page, "read", False) else "not read")


# --- the gate -----------------------------------------------------------------------------------


@dataclasses.dataclass
class Acted:
    """How ``Gate.act`` went."""

    decision: Decision
    ran: bool = False
    value: Any = None
    waiting: bool = False  # it needs the owner's OK and the caller has no way to ask now: make a card
    declined: bool = False  # they were asked and said no
    approval: str | None = None
    why_not: str = ""


class Gate:
    def __init__(self, sentinel: Sentinel, grants=None) -> None:
        self.sentinel = sentinel
        self.grants = grants  # grants.Grants, or None: nothing is ever granted
        # Desk tasks that waited for the owner in the browser (issue 410): they come back cold (``cold``).
        self.cold_tasks: set[str] = set()

    @property
    def paused(self) -> bool:
        return self.sentinel.paused

    @staticmethod
    def tainted(turn: dict | None) -> bool:
        """Whether this turn has read text from outside: a page, a tool server's answer, a command's output."""
        return bool(turn) and any(turn.get(flag) for flag in TAINT_FLAGS)

    @staticmethod
    def taint(turn: dict | None, source: str = "outside") -> None:
        """Mark the turn as having outside text in front of its model. ``source`` says where it came from (see the
        module's notes); it is kept for what June says, and to tell a read in this turn from what it started with."""
        if turn is not None:
            turn["tainted"] = source or "outside"
            turn.setdefault("sources", set()).add(source or "outside")

    @staticmethod
    def read_now(turn: dict | None) -> bool:
        """Whether a tool read outside text in this turn (a page, a tool server, a command, mail, a file), as
        against outside text the turn started with (an earlier reply, a wiki fact, a skill)."""
        if not turn:
            return False
        if any(turn.get(flag) for flag in ("browsed", "fetched", "read")):
            return True
        sources = turn.get("sources") or set()
        if not sources and isinstance(turn.get("tainted"), str):
            sources = {turn["tainted"]}
        return any(source in READ_NOW or source == "outside" for source in sources)

    def declined(self, decision: Decision, target: str = "") -> None:
        """The owner said no to an action the caller asked about itself."""
        self.sentinel.record(decision.kind, target, "declined", ref=decision.id)

    def holds(self, kind: str, target: str = "") -> str | None:
        """For code that has no way to ask the owner (a model call June starts by herself): None when the
        Sentinel allows it, else a word for why not: ``paused``, or ``held`` (a limit, a rule)."""
        decision = self.sentinel.check_now(kind, target)
        if decision.allowed:
            return None
        return "paused" if decision.rule == "paused" else "held"

    async def check(
        self, kind: str, target: str = "", detail: str = "", *, turn: dict | None = None, tainted: bool | None = None,
        cost: Any = None, ask_anyway: bool = False, says: Any = None, count: bool = True,
    ) -> Decision:
        """The Sentinel's answer. ``ask_anyway`` is the caller's own approval on top of an ``allow``
        (it can never loosen an ``ask`` or a ``deny``). ``tainted`` overrides what ``turn`` says. ``count=False``
        for a step that will read or send nothing: it uses no limit.

        An ``ask`` that a grant covers comes back ``allow``, with rule ``grant`` and the grant's id. ``says`` is what
        the action would send or keep that June wrote (text, arguments, an address she composed; ``""`` for nothing,
        a click say). After outside text a grant covers it only when all of that is the owner's own words, and never
        when ``says`` is left out."""
        taint = self.tainted(turn) if tainted is None else tainted
        who = acting(turn)
        if turn is not None and turn.get("agent") == "research" and kind not in RESEARCH_MAY:
            # Contract 0.11: a research task only reads the open web. Refused whatever the settings say.
            refused = await self.sentinel.check(
                kind, target, "a research task, which only reads the open web", tainted=taint, at_least="deny",
                trigger=who.trigger, source=who.source, task=who.task, count=False,
            )
            return dataclasses.replace(refused, reason="A research task only reads the open web.")
        lookup = None
        # A task that came back cold uses no grant at all, from before its wait or after; and it always asks before it
        # spends or sends, whatever the settings say.
        frozen = bool(who.task) and who.task in self.cold_tasks
        cold = frozen and kind in COLD_ASKS
        if self.grants is not None and not frozen:

            def lookup(name: str, aim: str, amount: Any) -> str | None:
                if taint and (says is None or not said_by_owner(says, who.said)):
                    return None  # outside text could have written it: the owner sees it on a card
                found = self.grants.covering(name, aim, trigger=who.trigger, source=who.source or None, task=who.task or None, cost=amount)
                return found.id if found is not None else None

        return await self.sentinel.check(
            kind, target, detail, cost=cost, tainted=taint, at_least="ask" if ask_anyway or cold else "allow", grant=lookup,
            trigger=who.trigger, source=who.source, task=who.task, count=count,
        )

    def cold(self, task: str) -> None:
        """A Desk task waited for the owner in the browser, where the page was in their hands: from now on no grant covers
        anything it does, and it spends and sends only with their OK (``COLD_ASKS``). ``thawed`` when the task ends."""
        if task:
            self.cold_tasks.add(task)

    def thawed(self, task: str) -> None:
        self.cold_tasks.discard(task)

    async def do(
        self, decision: Decision, hand: Hand, *, target: str = "", approval: str | None = None, cost: Any = None,
        spends: bool = True,
    ) -> Any:
        """Carry out ``hand`` now. ``decision`` is its check; an ``ask`` needs ``approval``. The pause and the
        caps are checked again first, since an approval can wait a long time. Raises ``Refused`` when it must
        not run. ``spends=False`` for a step of a purchase that is not the one that commits the money."""
        kind = decision.kind
        if decision.denied:
            raise Refused(decision.reason)
        if decision.needs_approval and not approval:
            raise Refused("This needs their OK first.")
        spec = KINDS.get(kind, UNKNOWN)
        spending = spends and spec.spends and cost not in (None, "")
        grant = decision.grant if not approval else ""
        if grant and (self.grants is None or not self.grants.still(grant, cost if spending else None, hold=spending)):
            # Ended since the check (revoked, its task over, its cap spent): it covers nothing now.
            self.sentinel.record(kind, target, "stopped: the grant ended", ref=decision.id, grant=grant)
            raise Refused("The grant for this has ended. Ask them again.")
        if why := self.sentinel.recheck(kind, target, cost=cost, hold=spending):
            self.sentinel.record(kind, target, f"stopped: {why}", ref=decision.id, approval=approval, grant=grant)
            if grant and spending:
                self.grants.release(grant, cost)
            raise Refused(why)
        if approval and not spec.reads:
            # An approval can wait a long time: the log must still be writable now, or nothing runs.
            try:
                self.sentinel.begin(kind, target, ref=decision.id, approval=approval)
            except AuditError:
                if spending:
                    self.sentinel.release(cost)
                raise Refused("June cannot write her log, so she is not acting") from None
        result = ""
        try:
            try:
                value = await hand._go()
            except asyncio.CancelledError:
                self.sentinel.record(kind, target, "cancelled", ref=decision.id, approval=approval, grant=grant)
                raise
            except Exception as problem:
                self.sentinel.record(kind, target, f"failed: {type(problem).__name__}", ref=decision.id, approval=approval, grant=grant)
                raise
            result = "ok"
            if hand._outcome is not None:
                try:
                    result = hand._outcome(value)
                except Exception:  # the log's word for it must never stop the action
                    result = "ok"
            self.sentinel.record(
                kind, target, result, ref=decision.id, approval=approval, spent=cost if spending and result == "ok" else None, grant=grant,
            )
        finally:
            if spending:
                self.sentinel.release(cost)  # after it was recorded: counted as spent, or not at all
            if grant:
                if result:  # it ran: one more use, and what it spent counts against the grant's cap
                    self.grants.used(grant, spent=cost if spending and result == "ok" else None)
                if spending:
                    self.grants.release(grant, cost)  # after it was counted, as with the day's caps
        return value

    async def act(
        self, kind: str, target: str, detail: str, turn: dict | None, hand: Hand, *,
        ask: Callable[[Decision], Awaitable[str | None]] | None = None, tainted: bool | None = None, cost: Any = None,
        ask_anyway: bool = False, says: Any = None, count: bool = True,
    ) -> Acted:
        """Check, get the OK if it needs one, check again, carry out, record.

        ``ask`` is the approval the caller has right now (a Desk task's): it shows the owner the action and
        returns a word for the approval, or None for a no. Without it, an action that needs an OK comes back
        ``waiting``, for the caller to put on a card."""
        hand.turn = turn
        decision = await self.check(kind, target, detail, turn=turn, tainted=tainted, cost=cost, ask_anyway=ask_anyway, says=says, count=count)
        if decision.denied:
            return Acted(decision, why_not=decision.reason)
        approval = None
        if decision.needs_approval:
            if ask is None:
                return Acted(decision, waiting=True, why_not=decision.reason)
            approval = await ask(decision)
            if not approval:
                self.declined(decision, target)
                return Acted(decision, declined=True, why_not="They said no.")
        try:
            value = await self.do(decision, hand, target=target, approval=approval, cost=cost)
        except Refused as stop:
            return Acted(decision, approval=approval, why_not=str(stop))
        return Acted(decision, ran=True, value=value, approval=approval)

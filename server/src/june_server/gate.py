"""The gate: the one door every action June takes passes through.

The model asks for a tool. ``State._use_tool`` works out what that would do and hands it here as a
*hand*: the action as data, with nothing done yet. The gate asks the Sentinel (policy, floors,
limits, pause, taint), turns an ``ask`` into the approval the caller already has (a Desk task's
approval, or a card in chat), checks again at the moment of running, carries the hand out and
records how it went in the audit log.

Only this module calls the executors: running a command, writing a file, a skill or a fact,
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
"""

from __future__ import annotations

import asyncio
import dataclasses
import shlex
from collections.abc import Awaitable, Callable
from typing import Any

from . import commands as _commands
from .sentinel import KINDS, UNKNOWN, AuditError, Decision, Sentinel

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
    # agent_tools.py: what the server already holds, and things for later.
    "search_messages": ("mail.read", "messages.read"),
    "read_message": ("mail.read", "messages.read"),
    "calendar": ("calendar.read",),
    "draft": ("draft.write",),
    "remind_me": ("job.create",),
    "schedule_task": ("job.create",),
    "scheduled": ("memory.read", "job.cancel"),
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
        return "job.create", str(args.get("title") or args.get("text") or "")[:80]
    return TOOL_KINDS.get(name, ("unknown",))[0], name
# A tool from another tool server: ``mcp.trusted`` when the owner set it to run at once in the config.
MCP_KINDS = ("mcp.call", "mcp.trusted")

# What marks a turn as having read text from outside. ``tainted`` is the gate's own; the others are
# the flags older code (and open branches) set, counted too so a merge cannot drop one.
TAINT_FLAGS = ("tainted", "browsed", "fetched", "read")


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
        return await asyncio.to_thread(commands.run, line, shell=shell, folder=folder)

    hand = Hand("command", go, lambda result: f"exit {result[0]}")
    return hand


def write_file(workspace, path: str, content: str) -> Hand:
    return Hand("write a file", _sync(_commands.write_file, workspace, path, content), lambda said: "ok" if said.startswith("Wrote") else "not written")


def remember(state, about: str, kind: str, fact: str, said: str, *, cloud: bool) -> Hand:
    return Hand("note a fact", _sync(state.remember, about, kind, fact, said, cloud=cloud))


def save_skill(skills, name: str, description: str, instructions: str) -> Hand:
    """Returns (skill, new, commit), as ``SkillStore.save`` does."""
    return Hand("save a skill", _sync(skills.save, name, description, instructions))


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


def fill_login(backend, username: str, password: str, approved_url: str) -> Hand:
    """The password goes from the password manager into the page, and nowhere else (never the log)."""
    return Hand("sign in", lambda: backend.fill_login(username, password, approved_url), str)


def fill_card(backend, card: dict, origin: str) -> Hand:
    """The card goes from the password manager into the checkout, and nowhere else (never the log)."""
    return Hand("fill the card", lambda: backend.fill_card(card, origin), str)


def agent_tool(tools, name: str, arguments: dict, turn: dict) -> Hand:
    """One of the agent tools (mail, calendar, drafts, things for later). Returns (what to tell the model, line)."""
    return Hand(name, lambda: tools.run(name, arguments, turn))


def mcp_call(hub, server: str, tool: str, arguments: dict) -> Hand:
    """A tool on another tool server, by its own names. Returns (what came back, whether it failed)."""
    return Hand("call a tool server", lambda: hub.call_tool(server, tool, arguments), lambda sent: "failed" if sent[1] else "ok")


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
    def __init__(self, sentinel: Sentinel) -> None:
        self.sentinel = sentinel

    @property
    def paused(self) -> bool:
        return self.sentinel.paused

    @staticmethod
    def tainted(turn: dict | None) -> bool:
        """Whether this turn has read text from outside: a page, a tool server's answer, a command's output."""
        return bool(turn) and any(turn.get(flag) for flag in TAINT_FLAGS)

    @staticmethod
    def taint(turn: dict | None, source: str = "outside") -> None:
        """Mark the turn as having read outside text. ``source`` (page, tool, command) is only for what June says."""
        if turn is not None:
            turn["tainted"] = source or "outside"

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
        cost: Any = None, ask_anyway: bool = False, count: bool = True,
    ) -> Decision:
        """The Sentinel's answer. ``ask_anyway`` is the caller's own approval on top of an ``allow``
        (it can never loosen an ``ask`` or a ``deny``). ``tainted`` overrides what ``turn`` says. ``count=False``
        for a step that will read or send nothing: it uses no limit."""
        taint = self.tainted(turn) if tainted is None else tainted
        return await self.sentinel.check(kind, target, detail, cost=cost, tainted=taint, at_least="ask" if ask_anyway else "allow", count=count)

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
        if why := self.sentinel.recheck(kind, target, cost=cost, hold=spending):
            self.sentinel.record(kind, target, f"stopped: {why}", ref=decision.id, approval=approval)
            raise Refused(why)
        if approval and not spec.reads:
            # An approval can wait a long time: the log must still be writable now, or nothing runs.
            try:
                self.sentinel.begin(kind, target, ref=decision.id, approval=approval)
            except AuditError:
                if spending:
                    self.sentinel.release(cost)
                raise Refused("June cannot write her log, so she is not acting") from None
        try:
            try:
                value = await hand._go()
            except asyncio.CancelledError:
                self.sentinel.record(kind, target, "cancelled", ref=decision.id, approval=approval)
                raise
            except Exception as problem:
                self.sentinel.record(kind, target, f"failed: {type(problem).__name__}", ref=decision.id, approval=approval)
                raise
            result = "ok"
            if hand._outcome is not None:
                try:
                    result = hand._outcome(value)
                except Exception:  # the log's word for it must never stop the action
                    result = "ok"
            self.sentinel.record(kind, target, result, ref=decision.id, approval=approval, spent=cost if spending and result == "ok" else None)
        finally:
            if spending:
                self.sentinel.release(cost)  # after it was recorded: counted as spent, or not at all
        return value

    async def act(
        self, kind: str, target: str, detail: str, turn: dict | None, hand: Hand, *,
        ask: Callable[[Decision], Awaitable[str | None]] | None = None, tainted: bool | None = None, cost: Any = None,
        ask_anyway: bool = False, count: bool = True,
    ) -> Acted:
        """Check, get the OK if it needs one, check again, carry out, record.

        ``ask`` is the approval the caller has right now (a Desk task's): it shows the owner the action and
        returns a word for the approval, or None for a no. Without it, an action that needs an OK comes back
        ``waiting``, for the caller to put on a card."""
        hand.turn = turn
        decision = await self.check(kind, target, detail, turn=turn, tainted=tainted, cost=cost, ask_anyway=ask_anyway, count=count)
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

"""The Sentinel: one gate that every action leaving June passes through.

June reads the web, mail and Messages, signs in, buys things, runs commands and talks to
other servers, so a sentence in a web page or an email can try to steer her tools. This
module is the check that does not depend on the model behaving. Meta's Muse has the same
idea (a Sentinel layer that controls every action leaving the VM); this is June's.

Before an action goes out, the code that would do it asks::

    decision = await sentinel.check("command.run", target="ls -la", detail="why June wants it")

and gets ``allow``, ``ask`` (the owner must approve first) or ``deny``. After the action,
it says how it went with ``sentinel.record(...)``. What the Sentinel keeps:

- **A policy.** Each kind of action is allow, ask or deny. The defaults match what June does
  today; the owner can change them in ``<data_dir>/sentinel.json``. Some kinds have a floor
  (buying, sending, signing in) that cannot be set to ``allow``. A kind nobody has heard of is ``ask``.
- **Limits.** A rate limit per kind, and a daily spending total that works with
  ``[actions] daily_spending_cap`` (the existing cap) and any per-purchase cap.
- **A pause.** "June stops acting; reading still works." A small file of its own
  (``<data_dir>/paused.json``), so the owner can set it from a terminal while the server runs,
  and later from the phone, and it holds whatever happens to the policy file.
- **An audit log.** ``<data_dir>/audit.jsonl``: what, when, why, which approval, the result.
  Never secret values: everything goes through ``redact`` and URLs lose their query. Each
  line holds the hash of the line before it, so an edited or removed line shows up in
  ``verify()``. Appends only; write errors fail closed (acting is denied until it can be logged).

Rules for the code that calls it (the full list is in docs/security.md):

1. The strictest answer wins. A caller can add its own approval on top of an ``allow``; it
   can never skip an ``ask`` or run a ``deny``.
2. Check again at the moment of running, not only when the card was made. An approval that
   waited an hour may meet a pause that began in the meantime (``guard`` does this).
3. ``tainted=True`` when the turn has read anything from outside (web page, mail, Messages,
   an MCP result, a downloaded file). Kinds that change things then need approval.
4. Never put a secret in ``target`` or ``detail``. They are redacted here too, but that is a net.
5. A grant (``grants.py``) can turn an ``ask`` into an ``allow``, with rule ``grant``. It never loosens a
   ``deny``: not the pause, a limit, a cap or a kind June may never do.

A command line comes with it: ``python -m june_server.sentinel status|tail|verify|pause|resume``.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import urlsplit

from . import clock
from .redact import redact
from .saving import SPACE, NotSaved, Saver

try:  # one writer at a time across processes, where the system can lock a file
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

log = logging.getLogger("june.sentinel")

Verdict = Literal["allow", "ask", "deny"]
ORDER: dict[str, int] = {"allow": 0, "ask": 1, "deny": 2}
GENESIS = "0" * 64
LOG_GONE = "the log file is gone: put it back, or restart June to start a new one"
HOUR, DAY = 3600, 86400
MOST_TARGET, MOST_DETAIL, MOST_RESULT = 300, 600, 300
MOST_WAITING = 200  # lines that could not be written yet, kept to write when there is room (past this the oldest are dropped, and counted)
HALF_LINES = "audit.half-lines"  # where a half line cut off the end of the log is kept
STATE_FILE = "audit.state"  # beside the log: its last line's number and hash, and whether lines are owed (a second place to look)
NOTE_KINDS = frozenset({"audit_repaired", "log_missing", "log_shorter", "log_changed", "log_gap"})  # lines whose news is for the owner


@dataclass(frozen=True)
class Kind:
    """One kind of action and how it is treated unless the owner says otherwise."""

    default: Verdict
    reads: bool = False  # does not change anything or send anything; still works while paused
    floor: Verdict = "allow"  # the owner cannot set it any looser than this
    escalate: bool = False  # allow becomes ask when the turn has read outside content
    spends: bool = False  # money; checked against the caps
    limit: tuple[int, int] | None = None  # at most this many in this many seconds
    also: str = ""  # another kind whose owner settings (verdict, rules, profile) apply too, when stricter


# What June does today, as kinds. The names are what the calling code passes to ``check``.
KINDS: dict[str, Kind] = {
    # Reading: allowed, not written to the log, and still allowed while June is paused.
    "memory.read": Kind("allow", reads=True),
    "file.read": Kind("allow", reads=True),
    "file.list": Kind("allow", reads=True),
    "command.safe": Kind("allow", reads=True),  # the read-only basics (ls, df, local git status)
    "mail.read": Kind("allow", reads=True),
    "messages.read": Kind("allow", reads=True),
    "calendar.read": Kind("allow", reads=True),
    "browser.read": Kind("allow", reads=True),  # the text of a page already open
    "owner.ask": Kind("allow", reads=True),  # June asks the owner for help; nothing leaves June
    # Commands and files.
    # A command June composed: after outside text, even one the owner allowed asks.
    "command.run": Kind("ask", escalate=True, limit=(60, HOUR)),
    # A safe line that changes the workspace (local git). What the owner set for command.safe applies to it too.
    "command.workspace": Kind("allow", also="command.safe", limit=(300, HOUR)),  # a safe line that changes the workspace (local git): not while paused
    "file.write": Kind("allow", escalate=True, limit=(300, HOUR)),
    # What June writes down about itself and the owner. These feed later prompts, so a
    # poisoned one steers June later; strict mode asks first.
    "skill.write": Kind("allow", escalate=True, limit=(20, HOUR)),
    "memory.write": Kind("allow", escalate=True, limit=(300, HOUR)),
    "skill.install": Kind("ask", floor="ask"),  # a skill from outside, not one June wrote
    # A change to the owner's pinned profile or instructions from anyone but the owner's own app. Always asks, once,
    # whatever the settings say, and no grant covers it: it steers every later prompt.
    "pinned.write": Kind("ask", floor="ask", limit=(30, HOUR)),
    # Something that will run later, unattended: a reminder, a scheduled Desk task (whose own steps still pass
    # the gate when it runs). Allowed, as June does it today; agent_tools.py refuses it after outside text.
    "job.create": Kind("allow", limit=(60, HOUR)),  # above the schedule's own cap of 20 waiting (schedule.MOST_BY_JUNE)
    "job.change": Kind("allow", limit=(60, HOUR)),  # pause, resume or move a job; jobs.py asks anyway when the job acts
    "job.cancel": Kind("allow", limit=(60, HOUR)),
    "draft.write": Kind("allow", limit=(60, HOUR)),  # a draft only the owner can send
    # Their Reminders app, through the phone: add to it, tick one off. A reminder that is theirs, in their own app, and
    # what an add holds is shown to them; after outside text what to add or tick off may have come from it, so it asks.
    "reminders.add": Kind("allow", escalate=True, limit=(60, HOUR)),
    "reminders.done": Kind("allow", escalate=True, limit=(60, HOUR)),
    # A push through Apple to the owner's own phone (push.py): what June says by herself, worded by the owner's privacy
    # settings. Not while paused. Its limit is above what the notification settings let through in an hour.
    "push.send": Kind("allow", limit=(300, HOUR)),
    "model.background": Kind("allow", limit=(120, HOUR)),  # a model call June starts herself (check-ins, jobs)
    # The web and the browser.
    "net.fetch": Kind("allow", limit=(300, HOUR)),
    "browser.navigate": Kind("allow", limit=(300, HOUR)),
    "browser.click": Kind("allow", limit=(600, HOUR)),
    # A research run (contract 0.11, research.py): the question leaves home as search words. One June wrote asks first
    # unless its words are all the owner's; the run itself only reads the open web.
    "research.run": Kind("allow", limit=(30, HOUR)),
    # Words typed into a site's own search box: free, until the turn has read outside text. Then
    # the query is something June composed, and could carry what she knows off to the site.
    "browser.search": Kind("allow", escalate=True, limit=(200, HOUR)),
    # Typing, submitting and downloading carry something out or leave something behind: even Just do it (the Forms
    # group in Autonomy) asks once the turn has read outside text.
    "browser.type": Kind("ask", escalate=True, limit=(200, HOUR)),
    "browser.submit": Kind("ask", escalate=True, limit=(60, HOUR)),
    "browser.download": Kind("ask", escalate=True, limit=(20, HOUR)),
    "browser.upload": Kind("deny", floor="ask"),
    "browser.signin": Kind("ask", floor="ask", limit=(10, HOUR)),
    "browser.checkout": Kind("ask", floor="ask", spends=True, limit=(5, DAY)),
    # Money, and things said as the owner.
    "purchase": Kind("ask", floor="ask", spends=True, limit=(5, DAY)),
    "payment": Kind("ask", floor="ask", spends=True, limit=(5, DAY)),
    "mail.send": Kind("ask", floor="ask", limit=(20, HOUR)),
    "message.send": Kind("ask", floor="ask", limit=(20, HOUR)),
    "calendar.write": Kind("ask", escalate=True, limit=(30, HOUR)),
    # Things that stay on the owner's own devices and accounts (groups ``reminders`` and ``mail_filing``).
    "reminder.write": Kind("allow", also="job.create", limit=(60, HOUR)),  # what a policy file said about job.create (before reminders had their own kind) holds  # the ``remind_me`` tool: agent_tools.py refuses it after outside text itself
    "mail.file": Kind("ask", limit=(120, HOUR)),
    # A draft saved in the owner's own Drafts folder: it stays in their account and can be removed. Just do it, but
    # after outside text (what a mail said to write) it asks.
    "mail.draft": Kind("allow", escalate=True, limit=(60, HOUR)),
    # The small apps June makes (apps.py). They run in a sandbox with no network, but what they show is the owner's
    # own numbers, and code that ran once is code that stays: making, changing and removing one asks, always.
    "app.read": Kind("allow", reads=True),  # the list of apps, and the code of one
    "app.write": Kind("ask", floor="ask", escalate=True, limit=(20, HOUR)),  # June makes or changes one of her own apps (not an installed app's tool: that is app.change in 0.11)
    "app.remove": Kind("ask", floor="ask", limit=(10, HOUR)),
    # An app June offers on her own (app_suggestions.py): one that ships with the server, shown but not kept until
    # the owner approves it. Not while June is paused, and not more than a few a day.
    "app.suggest": Kind("allow", limit=(5, DAY)),
    # Running an app for the owner (opening it, refreshing it, pressing its button): its code runs in the sandbox with no
    # network and no files of its own, and what it shows is for their screen only. It never reaches a model.
    "app.run": Kind("allow", reads=True),
    # Other servers and secrets.
    "mcp.call": Kind("ask", escalate=True, limit=(300, HOUR)),  # allowed by the owner, it still asks after outside text
    # A tool the owner set to run at once in the config. Once the turn has read outside text, what June sends it
    # is something she composed, and the tool's server is outside: it asks.
    "mcp.trusted": Kind("allow", escalate=True, limit=(300, HOUR)),
    "mcp.connect": Kind("ask", floor="ask"),
    # Starting a connector's sign-in, and checking it still lets June in: June reaches the service's own address (discovery,
    # registering, the page to open). Not while paused. The owner can turn it off for one service with a rule.
    "mcp.signin": Kind("allow", limit=(30, HOUR)),
    "secret.read": Kind("ask", floor="ask", limit=(20, HOUR)),
    # App packages (contract 0.11, docs/app-packages.md). An app's tools follow its mode and grants, never Just do it.
    # An installed app also uses the 0.9 apps' kinds above: app.read for a tool that reads, app.run for opening it and
    # its background runs, app.remove for removing it. app_packages refuses an app tool read and a background run
    # itself while June is paused, applies the exit rule to reads, and counts 96 runs a day per app. Each key is kept
    # once (tests/test_app_packages.py checks the dict has no key twice).
    "app.change": Kind("ask", limit=(60, HOUR)),  # an app tool that changes something
    "app.spend": Kind("ask", floor="ask", spends=True, limit=(10, DAY)),
    "app.install": Kind("ask", floor="ask", limit=(10, DAY)),  # an install, an update that reaches further, outside code
    "app.link": Kind("ask", floor="ask", limit=(20, DAY)),  # an app's notes may lead June to a tool
    # June may never change her own rules or settings.
    "config.write": Kind("deny", floor="deny"),
    "sentinel.write": Kind("deny", floor="deny"),
    # What the owner approves on the phone (a looser Autonomy setting, a new device): proposals the server makes,
    # never an action June can take. Here so that nothing she does can ever be one of these.
    "policy.change": Kind("deny", floor="deny"),
    "device.add": Kind("deny", floor="deny"),
}
UNKNOWN = Kind("ask", limit=(60, HOUR))

# "strict" asks before June writes anything down or changes a file, which is what a careful
# owner wants while the web, mail and Messages are all feeding June text.
PROFILES: dict[str, dict[str, Verdict]] = {
    "default": {},
    "strict": {"file.write": "ask", "skill.write": "ask", "memory.write": "ask", "browser.click": "ask"},
}

_KIND_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,40}$")
_SPACE = re.compile(r"\s+")
_RESULT_OK = {"ok", "done", "sent", "ran", "approved"}


class AuditError(Exception):
    """The audit log cannot be written. Acting stops until it can be."""


@dataclass(frozen=True)
class Decision:
    """What the Sentinel says about one action, and why, in words fit to show the owner."""

    verdict: Verdict
    reason: str
    kind: str
    rule: str  # what decided it: default, policy, rule, floor, taint, caller, grant, paused, limit, spending, audit
    id: int = 0  # the audit line of this check; hand it to ``record(ref=...)``
    grant: str = ""  # the grant that let it through (rule ``grant``)
    # What started it (contract 0.10 ``trigger`` and ``source``) and the task it belongs to (a Desk task, a chat
    # reply, a scheduled run): for an intent, and for a grant made from the card.
    trigger: str = "you"
    source: str = ""
    task: str = ""
    # Whether the check was made after outside text (the gate's taint): a proposal made from it says so (``read_outside``).
    tainted: bool = False

    @property
    def allowed(self) -> bool:
        return self.verdict == "allow"

    @property
    def needs_approval(self) -> bool:
        return self.verdict == "ask"

    @property
    def denied(self) -> bool:
        return self.verdict == "deny"

    def __str__(self) -> str:
        return self.verdict


@dataclass(frozen=True)
class Verification:
    ok: bool
    lines: int = 0
    last_hash: str = GENESIS
    problem: str = ""
    line: int = 0  # the first line that is wrong (1 is the first line of the file)


T = TypeVar("T")


@dataclass
class Guarded:
    """How ``guard`` went: the decision, whether the action ran, and its value if it did."""

    decision: Decision
    ran: bool = False
    value: Any = None
    approval: str | None = None
    why_not: str = ""


@dataclass
class _Policy:
    paused: dict | None = None
    profile: str = "default"
    verdicts: dict[str, str] = field(default_factory=dict)
    rules: list[dict] = field(default_factory=list)
    limits: dict[str, tuple[int, int]] = field(default_factory=dict)
    cap: Decimal | None = None
    per_purchase: Decimal | None = None
    just_do_it: Decimal | None = None  # the most grants may spend in a day without asking
    broken: str = ""


def _money(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return amount if amount.is_finite() else None


def _strictest(*verdicts: str) -> Verdict:
    return max(verdicts, key=lambda verdict: ORDER[verdict])  # type: ignore[return-value]


def clean_text(value: Any, limit: int) -> str:
    """Something safe to write in the log: one line, redacted, cut short."""
    text = _SPACE.sub(" ", redact(str(value if value is not None else ""))).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def clean_target(value: Any) -> str:
    """A target for the log. A web address loses its user, query and fragment (they can hold tokens)."""
    text = str(value if value is not None else "").strip()
    if re.match(r"(?i)^(?:https?|wss?|ftp)://", text):
        try:
            parts = urlsplit(text)
            host = parts.hostname or ""
            port = f":{parts.port}" if parts.port else ""
            text = f"{parts.scheme.lower()}://{host}{port}{parts.path}"
        except ValueError:
            text = text.split("?", 1)[0].split("#", 1)[0]
    return clean_text(text, MOST_TARGET)


def _alive(pid: Any) -> bool:
    """Whether a process with this id is running (the one that left a marker, or another that has taken its number)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it is there, and is another user's
    except OSError:
        return False
    return True


def _no_room(problem: BaseException) -> bool:
    """Whether a log write failed for lack of room on the disk (or in the account's share of it)."""
    cause = problem.__cause__ if isinstance(problem, AuditError) else problem
    return isinstance(cause, OSError) and cause.errno in SPACE


def _why(problem: BaseException) -> str:
    """Why a file couldn't be used, in a few plain words ("Permission denied"), never with its path."""
    cause = problem.__cause__ if isinstance(problem, AuditError) and problem.__cause__ is not None else problem
    said = getattr(cause, "strerror", None) or ("" if isinstance(cause, AuditError) else str(cause))
    return clean_text(said, 80) or "it can't be written"


POLICY_KEYS = {"paused", "profile", "verdicts", "rules", "limits", "daily_spending_cap", "per_purchase_cap", "just_do_it_cap"}


def known_kind(kind: Any, *, wildcard: bool = False) -> str | None:
    """``kind`` as the Sentinel names it (lowercase), if it is one it knows, else None. With ``wildcard``, a
    ``prefix.*`` that covers at least one known kind counts too."""
    if not isinstance(kind, str):
        return None
    text = kind.strip().lower()
    if wildcard and text.endswith(".*"):
        prefix = text[:-1]  # "browser."
        return text if any(name.startswith(prefix) for name in KINDS) else None
    name = kind_name(text)
    return name if name in KINDS else None


def kind_name(kind: str) -> str:
    name = str(kind or "").strip().lower()
    return name if _KIND_NAME.match(name) else "unknown"


class Sentinel:
    def __init__(
        self,
        data_dir: Path,
        *,
        cap: str = "",
        per_purchase: str = "",
        external_spent: Callable[[], Decimal] | None = None,
        now: Callable[[], Any] = clock.now,
        monotonic: Callable[[], float] = time.monotonic,
        repair: bool = True,
        write_bytes: Callable[[int, Any], int] = os.write,
    ) -> None:
        self.data_dir = Path(data_dir)
        self._repair = repair
        self.audit_path = self.data_dir / "audit.jsonl"
        self.policy_path = self.data_dir / "sentinel.json"
        self.pause_path = self.data_dir / "paused.json"
        self._bad_caps = [name for name, value in (("daily_spending_cap", cap), ("per_purchase_cap", per_purchase)) if self._is_bad_amount(value)]
        self._config_cap = self._config_amount("daily_spending_cap", cap)
        self._config_per_purchase = self._config_amount("per_purchase_cap", per_purchase)
        self._external_spent = external_spent
        # The owner's choices per group of actions (autonomy.py), once the server has attached them. Without them
        # (a bare Sentinel, a test) every kind follows its default and the policy file as before.
        self.autonomy: Any = None
        self._now = now
        self._monotonic = monotonic
        self._lock = threading.RLock()
        self._policy = _Policy()
        self._policy_seen: int | None = -1
        self._windows: dict[str, deque[float]] = defaultdict(deque)
        self._head = (0, GENESIS, 0)  # seq, hash and size of the audit file as last seen
        self._spent: list[tuple[str, Decimal]] = []  # (day, amount) committed today
        self._holding: list[Decimal] = []  # amounts that passed ``recheck(hold=True)`` and are being spent now
        self._audit_error = ""
        self._audit_why = ""  # the same, in a few plain words for the owner
        self._log_trouble = ""  # why the last write to the log failed, until one works (``log_problem``)
        self._half = 0  # bytes of a half line the log ends in, as last seen: cut off before anything is added (``_mend``)
        self._owed: list[dict[str, Any]] = []  # lines that say what happened to the log (a cut, a loss) and are not written yet: each ``{"entry", "half"}``
        self.state_path = self.data_dir / STATE_FILE
        self._state: dict[str, Any] = {}  # the state beside the log as this process last read or wrote it (every change starts from the file, not from this)
        self._compared = False  # whether this process has compared it with the log yet: once, before its first line, under the log's lock
        self._owed_since = ""  # when the first line that is still owed was made
        self._me = f"{os.getpid()}-{secrets.token_hex(3)}"  # this process's name in the state: what it left owed is its own, and only it changes it
        self._marked = False  # whether this process has set its marker (some of its lines are kept)
        self._in_flock = False  # whether this thread holds the log's lock (see ``_locked``)
        self.notes: list[tuple[int, str, str]] = []  # what the log says happened to it, for the owner: (line number, kind, words)
        self._write_bytes = write_bytes  # a test stands in for the disk with its own
        self._waiting: deque[dict[str, Any]] = deque()  # lines that could not be written yet: written, in order, when there is room
        self._lost = [0, "", ""]  # lines dropped from the waiting ones (too many), and the time of the first and of the last
        self.repairs: list[tuple[int, int]] = []  # each half line cut off the log: the number of the line that says so, and its bytes
        self._mark: tuple[tuple[int, int] | None, dict | None] = (None, None)  # the pause file as last read
        self.saver = Saver(self.data_dir)  # saving.py: the server gives every store the same one
        self._held: dict | None = None  # a pause that is in effect but could not be written yet
        self.on_change: Callable[[], None] | None = None  # told when what the gate shows may have changed (``changed``)
        self._load_policy(force=True)
        self._start_audit()

    @staticmethod
    def _is_bad_amount(value: Any) -> bool:
        if value is None or str(value).strip() == "":
            return False
        amount = _money(value)
        return amount is None or amount < 0

    @classmethod
    def _config_amount(cls, name: str, value: str) -> Decimal | None:
        """A cap from the config, or None. One that isn't an amount ("50 EUR") is not a cap: it is listed in
        ``_bad_caps``, and then June buys nothing at all until it is fixed (``_spending_problem``)."""
        if cls._is_bad_amount(value):
            log.warning("[actions] %s is not an amount, so June buys nothing until it is fixed", name)
            return None
        return _money(value) if value not in (None, "") and str(value).strip() else None

    @classmethod
    def from_settings(cls, settings, external_spent: Callable[[], Decimal] | None = None) -> Sentinel:
        """Built from the server's settings: its data folder and the spending caps under ``[actions]``."""
        from .autonomy import Autonomy  # here, not at the top: autonomy.py reads the kinds above

        actions = settings.actions
        sentinel = cls(
            settings.server.data_dir,
            cap=actions.daily_spending_cap,
            per_purchase=getattr(actions, "per_purchase_cap", ""),
            external_spent=external_spent,
        )
        sentinel.autonomy = Autonomy.open(settings.server.data_dir, sentinel, currency=actions.currency)
        return sentinel

    # --- the policy file ---------------------------------------------------------------------

    def _load_policy(self, force: bool = False) -> None:
        try:
            seen = self.policy_path.stat().st_mtime_ns
        except FileNotFoundError:
            seen = None
        if not force and seen == self._policy_seen:
            return
        self._policy_seen = seen
        if seen is None:
            self._policy = _Policy()
            return
        try:
            raw = json.loads(self.policy_path.read_text())
            if not isinstance(raw, dict):
                raise ValueError("not an object")
        except (OSError, ValueError) as problem:
            # A file the owner can't read back is not a reason to let everything through.
            log.warning("%s cannot be read (%s). June is paused until it is fixed.", self.policy_path, problem)
            self._policy = _Policy(paused={"since": "", "by": "sentinel", "reason": "The policy file cannot be read"}, broken=str(problem))
            return
        try:
            policy = self._parse_policy(raw)
        except (TypeError, ValueError, AttributeError) as problem:
            # A shape the code does not expect is as unreadable as bad JSON: pause, do not guess.
            log.warning("%s is not a valid policy (%s). June is paused until it is fixed.", self.policy_path, problem)
            self._policy = _Policy(paused={"since": "", "by": "sentinel", "reason": "The policy file is not valid"}, broken=str(problem))
            return
        self._policy = policy

    @staticmethod
    def _parse_policy(raw: dict) -> _Policy:
        """The policy in a decoded file. Raises ``ValueError`` for anything that is not the right shape."""

        def table(name: str, kind: type) -> Any:
            value = raw.get(name)
            if value is None:
                return kind()
            if not isinstance(value, kind):
                raise ValueError(f"{name} must be a {kind.__name__}")
            return value

        # Every entry must be read as written. Skipping one could leave June looser than the owner meant
        # ("Deny" for "deny", "paused": true), so an entry that can't be read is a policy that can't be read.
        policy = _Policy()
        if unknown := sorted(set(raw) - POLICY_KEYS):
            raise ValueError(f"{', '.join(map(str, unknown))} is not a setting the Sentinel knows")
        paused = raw.get("paused")
        if isinstance(paused, dict):
            policy.paused = paused
        elif paused not in (None, False, ""):
            policy.paused = {"since": "", "by": "owner", "reason": str(paused) if isinstance(paused, str) else ""}
        profile = raw.get("profile")
        if profile is not None and profile not in PROFILES:
            raise ValueError(f"profile must be one of {', '.join(PROFILES)}")
        policy.profile = profile or "default"
        for kind, verdict in table("verdicts", dict).items():
            if (name := known_kind(kind)) is None:
                raise ValueError(f"verdicts: {kind!r} is not a kind of action June knows")
            if verdict not in ORDER:
                raise ValueError(f"verdicts: {kind!r} must be allow, ask or deny")
            policy.verdicts[name] = verdict
        for rule in table("rules", list):
            if not (isinstance(rule, dict) and rule.get("verdict") in ORDER and isinstance(rule.get("kind"), str)):
                raise ValueError("rules: each needs a kind, a target and a verdict of allow, ask or deny")
            if (name := known_kind(rule["kind"], wildcard=True)) is None:
                raise ValueError(f"rules: {rule['kind']!r} is not a kind of action June knows")
            if unknown := sorted(set(rule) - {"kind", "target", "verdict"}):
                raise ValueError(f"rules: {', '.join(map(str, unknown))} is not part of a rule")
            policy.rules.append({"kind": name, "target": str(rule.get("target") or "*"), "verdict": rule["verdict"]})
        for kind, spec in table("limits", dict).items():
            if (name := known_kind(kind)) is None:
                raise ValueError(f"limits: {kind!r} is not a kind of action June knows")
            try:
                policy.limits[name] = (int(spec["max"]), int(spec["per"]))
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"limits: {kind!r} needs a whole max and per") from None
        for name, field_name in (("daily_spending_cap", "cap"), ("per_purchase_cap", "per_purchase"), ("just_do_it_cap", "just_do_it")):
            value = raw.get(name)
            if value is None or value == "":
                continue  # not set (a cap of 0 is set: it refuses every purchase)
            amount = _money(value)
            if amount is None or amount < 0:
                raise ValueError(f"{name} is not an amount")
            setattr(policy, field_name, amount)
        return policy

    def _edit_policy(self, edit: Callable[[dict], None]) -> None:
        """Change the policy file: read what is on disk now, let ``edit`` change it, write it back.

        Works from the file, never from what was last loaded, so repairing one entry cannot drop
        the others. A file that cannot be read is not overwritten: ``ValueError`` says to fix it."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        current: dict = {}
        if self.policy_path.is_file():
            try:
                current = json.loads(self.policy_path.read_text())
                if not isinstance(current, dict):
                    raise ValueError("not an object")
            except (OSError, ValueError) as problem:
                raise ValueError(f"{self.policy_path.name} cannot be read ({problem}). Fix it or delete it first.") from None
        edit(current)
        scratch = self.policy_path.with_suffix(".tmp")
        scratch.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
        os.chmod(scratch, 0o600)
        scratch.replace(self.policy_path)
        self._load_policy(force=True)

    # --- the owner's controls -----------------------------------------------------------------

    def _current_pause(self) -> dict | None:
        """Why June is paused, or None. Call it holding the lock, after ``_load_policy``.

        The owner's pause is its own file, so repairing, replacing or deleting the policy file
        never lifts it; only ``resume`` does. A pause in the policy file (an older file, or a file
        that cannot be read) counts too. The file being there is the pause: what it holds is only the reason."""
        try:
            info = self.pause_path.stat()
        except FileNotFoundError:
            self._mark = (None, None)
            return self._held or self._policy.paused  # a pause that couldn't be written yet is a pause
        except OSError as problem:  # cannot even look: stay paused
            return {"since": "", "by": "sentinel", "reason": f"The pause file cannot be checked ({problem.__class__.__name__})"}
        self._held = None  # written now: the file says it, and a `june resume` that removes it is heard
        seen = (info.st_mtime_ns, info.st_size)
        if self._mark[0] != seen:
            try:
                raw = json.loads(self.pause_path.read_text())
            except (OSError, ValueError):
                raw = {}
            raw = raw if isinstance(raw, dict) else {}
            self._mark = (seen, {key: str(raw.get(key) or "") for key in ("since", "by", "reason", "kind")})
        return self._mark[1]

    @property
    def paused(self) -> bool:
        with self._lock:
            self._load_policy()
            return self._current_pause() is not None

    def changed(self) -> None:
        """Tell whoever watches the gate that what it shows may have changed: a pause, a resume, a cap. Never raises."""
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001 - telling is a bonus: a pause or a resume has happened whether or not it is told
                log.exception("Couldn't tell what watches the gate that it changed")

    def pause(self, reason: str = "", by: str = "owner", *, kind: str = "", device: str = "") -> None:
        """June stops acting. Reading still works. Lasts until ``resume``, across restarts.

        Kept in its own file, so it works, and is still there after a repair, when the policy file
        cannot be read. A pause takes power away, so it is in effect first and written second (saving.py): when it
        can't be written yet it holds all the same, ``NotSaved`` says so (a restart would undo it), and the writing
        is tried again until it works.

        ``kind`` is who paused, as its own word and not a name anyone can type: ``terminal`` (the command line, also the
        default for ``by="terminal"``), ``device`` (with its id in ``device``, and its name in ``by``). The gate stopping
        herself is not written here. What the app shows as ``by`` follows ``kind``, so a phone named "June" is a phone."""
        try:
            with self._lock:
                kind = kind or ("terminal" if by == "terminal" else "")
                mark = {"since": self._now().isoformat(), "by": clean_text(by, 60), "reason": clean_text(reason, 200)}
                if kind:
                    mark["kind"] = clean_text(kind, 20)
                if device:
                    mark["device"] = clean_text(device, 60)
                self._held = mark
                unsaved: NotSaved | None = None
                try:
                    self.saver.write(self.pause_path, json.dumps(mark, indent=2, sort_keys=True) + "\n", takes=True)
                except NotSaved as problem:
                    unsaved = problem
                entry = {"ev": "admin", "kind": "pause", "detail": clean_text(reason, MOST_DETAIL), "by": clean_text(by, 60)}
                if device:
                    entry["device"] = clean_text(device, 60)
                self._append(entry)
        finally:
            self.changed()  # with this lock let go: telling asks the devices for their list, and a device change holds theirs and asks this one
        if unsaved is not None:
            raise unsaved

    def resume(self, by: str = "owner", *, device: str = "") -> None:
        try:
            with self._lock:
                if self.policy_path.exists():  # a pause an older file holds; a file that cannot be read raises, and nothing changes
                    self._edit_policy(lambda c: c.pop("paused", None))
                try:
                    self.pause_path.unlink(missing_ok=True)
                except OSError as problem:
                    raise ValueError(f"Could not lift the pause ({problem.__class__.__name__}). Delete {self.pause_path.name} yourself.") from None
                self._held = None  # lifted: and a pause still waiting to be written is not wanted any more
                self.saver.cancel(self.pause_path)
                entry = {"ev": "admin", "kind": "resume", "by": clean_text(by, 60)}
                if device:
                    entry["device"] = clean_text(device, 60)
                self._append(entry)
        finally:
            self.changed()  # with this lock let go (see ``pause``)

    def file_says(self, kind: str) -> Verdict | None:
        """What the policy file's profile and verdicts say for ``kind`` (not its rules), or None."""
        with self._lock:
            self._load_policy()
            said = PROFILES.get(self._policy.profile, {}).get(kind)
            return self._policy.verdicts.get(kind, said)  # type: ignore[return-value]

    def drop_from_file(self, kinds: Iterable[str] = (), *, profile: bool = False, caps: Iterable[str] | bool = ()) -> bool:
        """Take entries out of the policy file, for settings that now hold them (autonomy.py): the verdicts for
        ``kinds``, a profile, and the amounts named (``per_day``, ``per_purchase``, ``just_do_it``; True for all).
        Reads the file as it is on disk and changes nothing else. Returns whether anything went. A file that can't
        be read is left alone (the Sentinel does nothing at all until it is fixed)."""
        names = {"per_day": "daily_spending_cap", "per_purchase": "per_purchase_cap", "just_do_it": "just_do_it_cap"}
        drop = set(names) if caps is True else {name for name in (caps or ()) if name in names}
        went = False

        def edit(current: dict) -> None:
            nonlocal went
            verdicts = current.get("verdicts")
            if isinstance(verdicts, dict):
                left = {name: said for name, said in verdicts.items() if name not in set(kinds)}
                if left != verdicts:
                    went = True
                    current["verdicts"] = left
                    if not left:
                        current.pop("verdicts")
            if profile and current.pop("profile", None) is not None:
                went = True
            for name in drop:
                if current.pop(names[name], None) is not None:
                    went = True

        with self._lock:
            if not self.policy_path.is_file():
                return False
            try:
                self._edit_policy(edit)
            except ValueError as problem:
                log.warning("%s", problem)
                return False
            return went

    def set_verdict(self, kind: str, verdict: str, by: str = "owner") -> None:
        """Set one kind to allow, ask or deny. A floor still applies when it is checked."""
        if verdict not in ORDER:
            raise ValueError("verdict must be allow, ask or deny")
        name = known_kind(kind)
        if name is None:
            raise ValueError(f"{kind} is not a kind of action June knows")
        with self._lock:
            def edit(current: dict) -> None:
                verdicts = current.get("verdicts")
                verdicts = dict(verdicts) if isinstance(verdicts, dict) else {}
                verdicts[name] = verdict
                current["verdicts"] = verdicts

            self._edit_policy(edit)
            self._append({"ev": "admin", "kind": "set_verdict", "target": name, "detail": verdict, "by": clean_text(by, 60)})

    def set_profile(self, profile: str, by: str = "owner") -> None:
        if profile not in PROFILES:
            raise ValueError("profile must be one of " + ", ".join(PROFILES))
        with self._lock:
            self._edit_policy(lambda c: c.update(profile=profile))
            self._append({"ev": "admin", "kind": "set_profile", "detail": profile, "by": clean_text(by, 60)})

    def add_rule(self, kind: str, target: str, verdict: str, by: str = "owner") -> None:
        """A rule for targets matching a pattern, such as ``("mcp.call", "docs/*", "allow")``."""
        if verdict not in ORDER:
            raise ValueError("verdict must be allow, ask or deny")
        name = known_kind(kind, wildcard=True)
        if name is None:
            raise ValueError(f"{kind} is not a kind of action June knows")
        kind = name
        with self._lock:
            def edit(current: dict) -> None:
                rules = current.get("rules")
                rules = list(rules) if isinstance(rules, list) else []
                rules.append({"kind": kind, "target": target, "verdict": verdict})
                current["rules"] = rules

            self._edit_policy(edit)
            self._append({"ev": "admin", "kind": "add_rule", "target": clean_text(f"{kind} {target}", MOST_TARGET), "detail": verdict, "by": clean_text(by, 60)})

    # --- the gate -----------------------------------------------------------------------------

    def _decide(self, kind: str, target: str, cost: Any, tainted: bool) -> tuple[Verdict, str, str, Kind]:
        spec = KINDS.get(kind, UNKNOWN)
        policy = self._policy
        if policy.broken:
            # The owner's rules can't be read, and some of them may have closed reads (a folder, a mailbox): a pause
            # would leave reads open, so June does nothing at all until the file is fixed.
            return "deny", "June's policy file can't be read, so she does nothing, reading included, until it is fixed", "broken", spec
        pause = self._current_pause()
        if pause is not None and not spec.reads:
            why = clean_text(pause.get("reason") or "", 120)
            return "deny", "June is paused. Reading still works." + (f" {why}" if why else ""), "paused", spec
        verdict, rule = spec.default, "default"
        if kind not in KINDS:
            rule = "unknown"
        # The owner's choice for the group this kind belongs to (Autonomy). It is the one word on the group: the
        # policy file below can only make it stricter, never looser, so the two can't disagree about what June may do.
        chosen = self.autonomy.choice_for(kind) if self.autonomy is not None else None
        if chosen is not None and chosen != verdict:
            # A file that can't be read makes the group ask, but that is a fallback, not the owner's word: a step of
            # theirs (research, a Done tap) must not count it as the asking, and a saved Never may be behind it.
            verdict, rule = chosen, ("default" if self.autonomy.problem else "setting")

        def say(said: str, how: str) -> None:
            nonlocal verdict, rule
            # An entry that says the same as the group still shows as the entry: it is the owner's own word about this
            # target, and a caller that can't ask (the room proxy) must not take it for the group's general Ask me.
            if chosen is None or ORDER[said] > ORDER[verdict] or (ORDER[said] == ORDER[verdict] and rule == "setting"):
                verdict, rule = said, how

        if kind in PROFILES.get(policy.profile, {}):
            say(PROFILES[policy.profile][kind], "policy")
        if kind in policy.verdicts:
            say(policy.verdicts[kind], "policy")
        for item in policy.rules:
            if (item["kind"] == kind or (item["kind"].endswith(".*") and kind.startswith(item["kind"][:-1]))) and fnmatchcase(target, item["target"]):
                say(item["verdict"], "rule")
                break
        if spec.also and (said := self._owner_says(spec.also, target)) and ORDER[said[0]] > ORDER[verdict]:
            verdict, rule = said
        switched_off = ""
        if kind == "mail.send" and self.autonomy is not None and not self.autonomy.send_mail:
            # Sending mail is its own switch, off until the owner turns it on (a policy.change): June sends no mail at all.
            verdict, rule, switched_off = "deny", "setting", "Sending mail is switched off"
        if kind == "mcp.trusted" and self.autonomy is not None and self.autonomy.choice_for("mcp.call") == "deny":
            verdict, rule = "deny", "setting"  # Never for Use connected services stops a tool the config trusts too
        if kind in ("command.safe", "command.workspace") and self.autonomy is not None and self.autonomy.choice_for("command.run") == "deny":
            verdict, rule = "deny", "setting"  # Never for Run commands means no command at all: the read-only ones too
        if ORDER[verdict] < ORDER[spec.floor]:
            verdict, rule = spec.floor, "floor"
        reason = {"default": "", "unknown": "June does not know this kind of action", "setting": "Your settings say so", "policy": "Your settings say so", "rule": "A rule of yours says so", "floor": "This always needs your OK"}[rule]
        if not reason and verdict != "allow":
            reason = "This needs your OK" if verdict == "ask" else "June is not allowed to do this"
        reason = switched_off or reason
        if tainted and spec.escalate and verdict == "allow":
            verdict, rule, reason = "ask", "taint", "June read something from outside first"
        if spec.spends and verdict != "deny":
            problem = self._spending_problem(cost)
            if problem:
                return "deny", problem, "spending", spec
        return verdict, reason, rule, spec

    def _owner_says(self, kind: str, target: str) -> tuple[str, str] | None:
        """What the owner set for ``kind`` (profile, verdict, a rule for this target), or None: not its default."""
        policy, said = self._policy, None
        if kind in PROFILES.get(policy.profile, {}):
            said = (PROFILES[policy.profile][kind], "policy")
        if kind in policy.verdicts:
            said = (policy.verdicts[kind], "policy")
        for item in policy.rules:
            if (item["kind"] == kind or (item["kind"].endswith(".*") and kind.startswith(item["kind"][:-1]))) and fnmatchcase(target, item["target"]):
                return item["verdict"], "rule"
        return said

    def _broken_caps(self) -> list[str]:
        """The config's caps that aren't amounts and that something else sets instead (the policy file's, or the
        owner's own in Autonomy: it wins when it does)."""
        auto = self.autonomy
        overridden = {
            "daily_spending_cap": self._policy.cap is not None or (auto is not None and auto.money("per_day") is not None),
            "per_purchase_cap": self._policy.per_purchase is not None or (auto is not None and auto.money("per_purchase") is not None),
        }
        return [name for name in self._bad_caps if not overridden[name]]

    @staticmethod
    def _combine(own: Decimal | None, file: Decimal | None, config: Decimal | None, owned: bool) -> Decimal | None:
        """A cap from its sources. With Autonomy attached, the owner's own setting stands in for the config's (it
        starts the cap, the owner moves it) and the policy file can only lower it. Without, the file replaces the config's."""
        if not owned:
            return file if file is not None else config
        base = own if own is not None else config
        return base if file is None else file if base is None else min(base, file)

    def caps_if(self, **own: Any) -> dict[str, Decimal | None]:
        """The caps ``per_day``, ``per_purchase`` and ``just_do_it`` as they would be with the owner's own setting
        changed to the amounts given (None clears it): to tell a stricter change from a looser one. A cap named here also
        loses the policy file's entry for it, as changing it through the settings does (``drop_from_file``)."""
        with self._lock:
            self._load_policy()
            auto, policy = self.autonomy, self._policy
            mine = {name: (own[name] if name in own else (auto.money(name) if auto is not None else None)) for name in ("per_day", "per_purchase", "just_do_it")}
            owned = auto is not None
            def file(name: str, value: Decimal | None) -> Decimal | None:
                return None if name in own else value

            return {
                "per_day": self._combine(mine["per_day"], file("per_day", policy.cap), self._config_cap, owned),
                "per_purchase": self._combine(mine["per_purchase"], file("per_purchase", policy.per_purchase), self._config_per_purchase, owned),
                "just_do_it": self._combine(mine["just_do_it"], file("just_do_it", policy.just_do_it), None, owned),
            }

    def _caps(self) -> tuple[Decimal | None, Decimal | None]:
        """The daily cap and the per-purchase cap: the owner's own, else the config's, and never above the policy file's."""
        found = self.caps_if()
        return found["per_day"], found["per_purchase"]

    def _spending_problem(self, cost: Any, *, own_only: bool = False) -> str:
        """Why ``cost`` may not be spent, or "". ``own_only`` counts only what this log saw committed:
        at the moment an approved proposal runs, the proposals' total already holds its own cost."""
        if bad := self._broken_caps():  # a cap the owner wrote that can't be read: nothing is bought, whatever it costs
            return f"[actions] {bad[0]} is not an amount, so June buys nothing until it is fixed"
        if cost is None or cost == "":
            return ""  # no amount to weigh; the floor already makes it ask
        amount = _money(cost)
        if amount is None or amount < 0:
            return "That cost is not a valid amount"
        cap, per_purchase = self._caps()
        if per_purchase is not None and amount > per_purchase:
            return f"That is more than the {per_purchase} limit for one purchase"
        spent = self._spent_own() if own_only else self.spent_today()
        if cap is not None and spent + amount > cap:
            return f"That would go past today's spending cap of {cap}"
        return ""

    def just_do_it(self) -> Decimal | None:
        """The most grants may spend in a day without asking (``just_do_it_cap`` in the policy file), or None."""
        with self._lock:
            self._load_policy()
            return self.caps_if()["just_do_it"]

    def caps_set(self) -> bool:
        """Whether both a daily cap and a per-purchase cap are set (in the config or the policy file)."""
        with self._lock:
            self._load_policy()
            cap, per_purchase = self._caps()
            return not self._broken_caps() and cap is not None and per_purchase is not None

    def peek(self, kind: str, target: str = "", *, tainted: bool = False) -> Verdict:
        """What ``check`` would say, without a log line and without counting against a limit: for choosing
        between actions before one is checked for real. A kind whose limit is reached is ``deny``."""
        name = kind_name(kind)
        with self._lock:
            self._load_policy()
            verdict, _reason, _rule, spec = self._decide(name, str(target or ""), None, tainted)
            return "deny" if verdict != "deny" and self._limit_reached(name, spec) else verdict

    def _limit_reached(self, kind: str, spec: Kind) -> bool:
        """Whether the next ``kind`` would be past its limit. Counts nothing."""
        limit = self._policy.limits.get(kind) or spec.limit
        if not limit:
            return False
        most, per = limit
        since = self._monotonic() - per
        return sum(1 for moment in self._windows[kind] if moment > since) >= most

    def recheck(self, kind: str, target: str = "", *, cost: Any = None, hold: bool = False) -> str:
        """Checked again at the moment an action runs, after its first check (and maybe an approval that
        waited): why it must not run now, or "". Looks at the pause and the caps; writes nothing to the log.

        ``hold`` keeps a cost that passes counted until ``release``: two approved purchases running at once
        can't both fit under a cap that holds only one."""
        name = kind_name(kind)
        with self._lock:
            self._load_policy()
            verdict, reason, _rule, spec = self._decide(name, str(target or ""), None, False)  # pause, policy, rules, floors
            if verdict == "deny":
                return reason
            if spec.spends:
                problem = self._spending_problem(cost, own_only=True)
                amount = _money(cost) if cost not in (None, "") else None
                if not problem and hold and amount is not None:
                    self._holding.append(amount)
                return problem
        return ""

    def begin(self, kind: str, target: str = "", *, ref: int | None = None, approval: str | None = None) -> None:
        """A line saying an approved action is starting, written before it runs. Raises ``AuditError`` when
        the log can't be written: then the action must not run (fail closed)."""
        entry: dict[str, Any] = {"ev": "start", "kind": kind_name(kind), "target": clean_target(target)}
        if ref:
            entry["ref"] = ref
        if approval:
            entry["approval"] = clean_text(approval, 60)
        with self._lock:
            self._append(entry)

    def release(self, cost: Any) -> None:
        """A held cost is done with: recorded as spent, or not spent at all."""
        amount = _money(cost) if cost not in (None, "") else None
        with self._lock:
            if amount is not None and amount in self._holding:
                self._holding.remove(amount)

    def _within_limit(self, kind: str, spec: Kind) -> str:
        limit = self._policy.limits.get(kind) or spec.limit
        if not limit:
            return ""
        most, per = limit
        window, now = self._windows[kind], self._monotonic()
        while window and window[0] <= now - per:
            window.popleft()
        if len(window) >= most:
            return f"Too many {LIMIT_WORDS.get(kind, 'actions of that kind')} ({most} in {_span_words(per)}). Try later."
        window.append(now)
        return ""

    def check_now(
        self, kind: str, target: str = "", detail: str = "", *, cost: Any = None, tainted: bool = False, source: str = "",
        at_least: Verdict = "allow", grant: Callable[[str, str, Any], str | None] | None = None, trigger: str = "you",
        task: str = "", count: bool = True,
    ) -> Decision:
        """``check``, for code that is not async (a worker thread, a command runner). ``at_least`` is the
        caller's own approval on top: it can make an ``allow`` an ``ask``, never loosen anything. ``count=False``
        for a step that will read or send nothing (a search with no source it may read): no limit is used.

        ``grant(kind, target, cost)`` is asked only when the answer would be ``ask``: the id of a grant that covers
        the action, or None. ``trigger`` and ``source`` say what started it (you, a schedule, an app)."""
        name = kind_name(kind)
        shown = clean_target(target)
        granted = ""
        with self._lock:
            self._load_policy()
            verdict, reason, rule, spec = self._decide(name, str(target or ""), cost, tainted)
            if ORDER.get(at_least, 0) > ORDER[verdict]:
                verdict, reason, rule = _strictest(verdict, at_least), "This needs your OK", "caller"
            if verdict == "ask" and grant is not None and name != "unknown":
                try:
                    granted = grant(name, str(target or ""), cost) or ""
                except Exception as problem:  # a grant that can't be looked at covers nothing
                    log.warning("grant lookup failed: %s", type(problem).__name__)
                    granted = ""
                if granted:
                    verdict, reason, rule = "allow", "You agreed to this ahead of time", "grant"
            if verdict != "deny" and count:
                if problem := self._within_limit(name, spec):
                    verdict, reason, rule = "deny", problem, "limit"
            entry: dict[str, Any] = {"ev": "check", "kind": name if name != "unknown" else clean_text(kind, 40), "target": shown, "verdict": verdict, "rule": rule}
            if detail:
                entry["detail"] = clean_text(detail, MOST_DETAIL)
            if reason:
                entry["reason"] = clean_text(reason, 200)
            if cost not in (None, ""):
                entry["cost"] = clean_text(cost, 40)
            if tainted:
                entry["tainted"] = True
            if source:
                entry["source"] = clean_text(source, 60)
            if granted:
                entry["grant"] = clean_text(granted, 60)
            if trigger and trigger != "you":
                entry["trigger"] = clean_text(trigger, 20)
            quiet = spec.reads and verdict == "allow"
            seq = 0
            if not quiet:
                try:
                    seq = self._append(entry)
                except AuditError as problem:
                    if not spec.reads:
                        return Decision("deny", "June cannot write her log, so she is not acting", name, "audit")
                    log.warning("audit write failed: %s", problem)
            return Decision(
                verdict, reason, name, rule, seq, grant=granted if verdict == "allow" else "", trigger=trigger or "you",
                source=source, task=task, tainted=bool(tainted),
            )

    async def check(
        self, kind: str, target: str = "", detail: str = "", *, cost: Any = None, tainted: bool = False, source: str = "",
        at_least: Verdict = "allow", grant: Callable[[str, str, Any], str | None] | None = None, trigger: str = "you",
        task: str = "", count: bool = True,
    ) -> Decision:
        """May June do this? ``allow``, ``ask`` (the owner must approve it) or ``deny``. Logged."""
        return self.check_now(
            kind, target, detail, cost=cost, tainted=tainted, source=source, at_least=at_least, grant=grant, trigger=trigger,
            task=task, count=count,
        )

    def record(
        self,
        kind: str,
        target: str = "",
        result: str = "",
        *,
        ref: int | None = None,
        approval: str | None = None,
        by: str | None = None,
        detail: str = "",
        spent: Any = None,
        grant: str = "",
    ) -> None:
        """How an action went, after it went. ``ref`` is the ``id`` of its decision; ``approval`` the
        proposal that the owner approved; ``grant`` the grant it ran under; ``spent`` the amount that was
        committed, if money. Never raises."""
        name = kind_name(kind)
        entry: dict[str, Any] = {"ev": "result", "kind": name, "target": clean_target(target), "result": clean_text(result, MOST_RESULT)}
        if ref:
            entry["ref"] = ref
        if approval:
            entry["approval"] = clean_text(approval, 60)
        if grant:
            entry["grant"] = clean_text(grant, 60)
        if by:
            entry["by"] = clean_text(by, 60)
        if detail:
            entry["detail"] = clean_text(detail, MOST_DETAIL)
        amount = _money(spent) if spent not in (None, "") else None
        if amount is not None and amount >= 0:
            entry["spent"] = str(amount)
        with self._lock:
            if amount is not None and amount >= 0:  # counted even if the line below can't be written
                self._spent.append((self._now().date().isoformat(), amount))
            try:
                self._append(entry, keep=True)  # what already happened: kept, and written when there is room
            except AuditError as problem:
                log.warning("audit write failed: %s", problem)

    async def guard(
        self,
        kind: str,
        target: str,
        detail: str,
        action: Callable[[], Awaitable[T]],
        *,
        ask: Callable[[Decision], Awaitable[str | None]] | None = None,
        cost: Any = None,
        tainted: bool = False,
    ) -> Guarded:
        """Check, get the owner's approval if needed, check again, run ``action``, record how it went.

        ``ask`` shows the owner the decision and returns the approval's id, or None for a no.
        Without ``ask``, an action that needs approval does not run.
        """
        decision = await self.check(kind, target, detail, cost=cost, tainted=tainted)
        if decision.denied:
            return Guarded(decision, why_not=decision.reason)
        approval = None
        if decision.needs_approval:
            if ask is None:
                return Guarded(decision, why_not="This needs their approval first")
            approval = await ask(decision)
            if not approval:
                self.record(kind, target, "declined", ref=decision.id)
                return Guarded(decision, why_not="They said no")
            # The owner may have paused June while the card waited.
            with self._lock:
                self._load_policy()
                if self._current_pause() is not None and not KINDS.get(decision.kind, UNKNOWN).reads:
                    self.record(kind, target, "stopped: June is paused", ref=decision.id, approval=approval)
                    return Guarded(decision, approval=approval, why_not="June was paused before this ran")
        try:
            value = await action()
        except asyncio.CancelledError:
            self.record(kind, target, "cancelled", ref=decision.id, approval=approval)
            raise
        except Exception as problem:
            self.record(kind, target, f"failed: {type(problem).__name__}", ref=decision.id, approval=approval)
            raise
        self.record(kind, target, "ok", ref=decision.id, approval=approval, spent=cost if KINDS.get(decision.kind, UNKNOWN).spends else None)
        return Guarded(decision, ran=True, value=value, approval=approval)

    def admin(self, kind: str, target: str = "", detail: str = "", by: str = "owner", device: str = "") -> None:
        """An ``admin`` line in the log: a grant made or ended, a device added or removed, say. ``device`` is the id of
        the device that did it, when one did (``by`` is only the name it was given). Never raises."""
        entry: dict[str, Any] = {"ev": "admin", "kind": clean_text(kind, 40), "by": clean_text(by, 60)}
        if device:
            entry["device"] = clean_text(device, 60)
        if target:
            entry["target"] = clean_target(target)
        if detail:
            entry["detail"] = clean_text(detail, MOST_DETAIL)
        with self._lock:
            try:
                self._append(entry, keep=True)  # what already happened: kept, and written when there is room
            except AuditError as problem:
                log.warning("audit write failed: %s", problem)

    def approval(
        self, kind: str, target: str, result: str, *, proposal: str, device: str = "", by: str = "", signed_with: str = "",
    ) -> None:
        """An ``approval`` line: you said yes or no to a proposal (``result`` is ``approved`` or ``denied``), on which
        device (its id, and the name you gave it) and with which key (``tap``, ``auth`` or ``none``). Written when the
        answer is taken, before what was approved starts. Never raises: the action that follows writes its own line first,
        and does not run when the log can't be written."""
        entry: dict[str, Any] = {"ev": "approval", "kind": kind_name(kind), "target": clean_target(target), "result": clean_text(result, 20)}
        entry["approval"] = clean_text(proposal, 60)
        if device:
            entry["device"] = clean_text(device, 60)
        if by:
            entry["by"] = clean_text(by, 60)
        if signed_with:
            entry["signed_with"] = clean_text(signed_with, 20)
        with self._lock:
            try:
                self._append(entry, keep=True)  # what already happened: kept, and written when there is room
            except AuditError as problem:
                log.warning("audit write failed: %s", problem)

    def refused(self, kind: str, target: str, reason: str, *, rule: str, detail: str = "", source: str = "", trigger: str = "you") -> None:
        """A ``check`` line for something turned away before the policy was asked (a request out of a room to a private
        address): verdict ``deny``, with the ``rule`` and the ``reason``. It counts against no limit. Never raises."""
        entry: dict[str, Any] = {
            "ev": "check", "kind": kind_name(kind), "target": clean_target(target), "verdict": "deny", "rule": clean_text(rule, 20),
            "reason": clean_text(reason, 200),
        }
        if detail:
            entry["detail"] = clean_text(detail, MOST_DETAIL)
        if source:
            entry["source"] = clean_text(source, 60)
        if trigger and trigger != "you":
            entry["trigger"] = clean_text(trigger, 20)
        with self._lock:
            try:
                self._append(entry, keep=True)  # what already happened: kept, and written when there is room
            except AuditError as problem:
                log.warning("audit write failed: %s", problem)

    # --- spending -----------------------------------------------------------------------------

    def _spent_own(self) -> Decimal:
        """What this log saw committed today, and what is being spent right now."""
        today = self._now().date().isoformat()
        return sum((amount for day, amount in self._spent if day == today), Decimal(0)) + sum(self._holding, Decimal(0))

    def spent_today(self) -> Decimal:
        """What has been committed today: this log's own record, or what the proposals say, whichever is more."""
        own = self._spent_own()
        outside = Decimal(0)
        if self._external_spent is not None:
            try:
                outside = Decimal(self._external_spent())
            except (InvalidOperation, TypeError, ValueError):
                outside = Decimal(0)
        return max(own, outside)

    # --- the audit log ------------------------------------------------------------------------

    @staticmethod
    def _digest(previous: str, entry: dict[str, Any]) -> str:
        body = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256((previous + "\n" + body).encode()).hexdigest()

    def _start_audit(self) -> None:
        with self._lock:
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
                self._head, self._half = self._read_head()
                if self._repair:  # a server that starts looks at what happened to the log, and says so now; a command that only looks leaves it
                    self._see_tail()
                    if self.audit_path.exists() or self._read_state():
                        try:
                            with self._locked() as fd:  # the comparing happens in ``_mend``, where the head is read again under the lock
                                self._mend(fd)
                        except AuditError as problem:
                            if not _no_room(problem):
                                raise
                            # The line saying so can't be written yet (the disk is still full): it is owed, and goes before the next
                            # line. The log is not "unable to open" for that: it would never be written, and nothing would say it.
                            log.warning("what happened to the audit log is owed a line (%s)", _why(problem))
            except (OSError, AuditError) as problem:
                self._audit_error = str(problem)
                self._audit_why = _why(problem)
                log.warning("cannot open the audit log: %s", problem)
            self._rebuild_spent()

    def _read_head(self) -> tuple[tuple[int, str, int], int]:
        """The sequence number, hash and size of the audit file as it is now, and the bytes of a half line it ends in (0 when
        it ends in a whole one). The hash is that of the last whole line."""
        try:
            size = self.audit_path.stat().st_size
        except FileNotFoundError:
            return (0, GENESIS, 0), 0
        if size == 0:
            return (0, GENESIS, 0), 0
        with open(self.audit_path, "rb") as handle:
            handle.seek(max(0, size - 65536))
            tail = handle.read()
        half = 0
        if not tail.endswith(b"\n"):  # a write that did not finish (power loss, a full disk, a writer that was killed)
            cut = tail.rfind(b"\n") + 1
            half, tail = len(tail) - cut, tail[:cut]
        lines = [line for line in tail.split(b"\n") if line.strip()]
        if not lines:
            return (0, GENESIS, size), half
        try:
            last = json.loads(lines[-1])
            return (int(last["seq"]), str(last["hash"]), size), half
        except (ValueError, KeyError, TypeError):
            # The last line is not one of ours. Chain onto its bytes so the break stays visible.
            return (0, hashlib.sha256(lines[-1]).hexdigest(), size), half

    @contextlib.contextmanager
    def _locked(self):
        """The log file open for adding, with the lock that lets one writer at a time in, across processes (the server and a
        command in a terminal)."""
        try:
            fd = os.open(self.audit_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        except OSError as problem:
            raise AuditError(str(problem)) from problem
        try:
            if fcntl:
                fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                self._in_flock = True
                yield fd
            finally:
                self._in_flock = False
                if fcntl:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as problem:
            raise AuditError(str(problem)) from problem
        finally:
            os.close(fd)

    def _mend(self, fd: int) -> None:
        """Holding the lock, before a line is added: make sure the log ends in a whole line. A half line (a power cut, a
        writer that stopped) is cut off and kept in a file of its own, and the next line says so. A new line never starts in
        the middle of an old one, whoever writes it."""
        first = not self._compared
        if first or os.fstat(fd).st_size != self._head[2] or self._half:  # the first look, another process wrote, the file changed, or it ends in half a line
            before = self._head[2]
            self._head, self._half = self._read_head()
            if self._head[2] > before:
                self._see(before, self._head[2])  # what another process wrote, in case the owner should hear of it
        if first:
            self._compare_state()  # with the head just read under the lock: a line another process writes meanwhile is not "a shorter log"
        if self._half:
            half, keep = self._half, self._head[2] - self._half
            self._set_aside(keep, half)
            os.ftruncate(fd, keep)
            self._head, self._half = (self._head[0], self._head[1], keep), 0
            self._owe({"ev": "admin", "kind": "audit_repaired", "detail": f"the log ended in half a line ({half} bytes); it was set aside, and the log goes on from the last whole line"}, half)
        while self._owed:  # the line that says so comes first; if it can't be written yet it is owed, and goes before the next one
            owed = self._owed[0]
            seq = self._put(fd, owed["entry"])
            self._owed.pop(0)
            self.notes.append((seq, owed["entry"]["kind"], owed["entry"]["detail"]))
            if owed["half"]:
                self.repairs.append((seq, owed["half"]))
            if owed["clears"]:  # said: the markers it reported are not left for another start to say again
                self._update_state(lambda state, names=tuple(owed["clears"]): self._forget(state, names))
            log.warning("the audit log: %s", owed["entry"]["detail"])

    def _owe(self, entry: dict[str, Any], half: int = 0, clears: Iterable[str] = ()) -> None:
        """A line that says what happened to the log: written before the next line, whoever writes it."""
        self._owed.append({"entry": {**entry, "by": "June"}, "half": half, "clears": list(clears)})

    def _read_state(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _update_state(self, change: Callable[[dict[str, Any]], None]) -> bool:
        """Change what is remembered beside the log: the last line's number and hash, and what each process left owed. The file is
        read as it is now, changed, and written back (temp and replace) under the lock every process takes on the log, so what
        another process wrote since is never wiped by an old copy. A tiny file in the same folder: it protects against what happens
        by accident (a log that is deleted, cut short or swapped), not against someone who can rewrite the folder. Best effort:
        False when it could not be written (a disk that is full leaves it as it was)."""
        try:
            if self._in_flock:
                return self._rewrite_state(change)
            with self._locked():
                return self._rewrite_state(change)
        except AuditError:
            return False

    def _rewrite_state(self, change: Callable[[dict[str, Any]], None]) -> bool:
        state = self._read_state()
        change(state)
        scratch = self.state_path.with_suffix(".tmp")
        try:
            handle = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(handle, (json.dumps(state, sort_keys=True) + "\n").encode())
            finally:
                os.close(handle)
            os.replace(scratch, self.state_path)
        except OSError:
            with contextlib.suppress(OSError):
                scratch.unlink()
            return False
        self._state = state
        return True

    def _set_marker(self, state: dict[str, Any], count: int | None = None) -> None:
        """This process's marker: lines of its own are kept, and how many once it knows (when it stops)."""
        state.setdefault("owed", {})[self._me] = {"pid": os.getpid(), "since": self._owed_since, "count": count}

    @staticmethod
    def _forget(state: dict[str, Any], names: Iterable[str]) -> None:
        owed = state.get("owed")
        if isinstance(owed, dict):
            for name in names:
                owed.pop(name, None)
            if not owed:
                state.pop("owed", None)

    def _compare_state(self) -> None:
        """Once per process, holding the log's lock, before its first line: what was remembered beside the log, against the log
        now. A log that is missing, shorter than it was, or whose last line is not the one remembered owes a line that says so,
        and so does a cut whose line died with a process. A process that repairs (the server's start) also owes one for what the
        processes that are gone left owed; a command never reports or clears another process's marker. Writes nothing."""
        self._compared = True
        state = self._read_state()
        seq, last = self._head[0], self._head[1]
        had, then = state.get("seq"), state.get("hash")
        if isinstance(had, int) and had > 0:
            if had > seq and seq == 0:
                self._owe({"ev": "admin", "kind": "log_missing", "detail": f"the log before this one is missing: it ended at line {had}"})
            elif had > seq:
                self._owe({"ev": "admin", "kind": "log_shorter", "detail": f"the log is shorter than it was: it ended at line {had}, and now ends at line {seq}"})
            elif had == seq and then and then != last:
                self._owe({"ev": "admin", "kind": "log_changed", "detail": f"the last line of the log, line {seq}, is not the one June last wrote"})
        for length in self._unaccounted_cuts():
            self._owe({"ev": "admin", "kind": "audit_repaired", "detail": f"the log ended in half a line ({length} bytes) before a stop; it was set aside then, and the line saying so is written now"}, length)
        owed = state.get("owed")
        if self._repair and isinstance(owed, dict):
            # A marker under this process's own number is its predecessor's: a server in a container has the same number at every start,
            # and nothing else can hold that number while this process runs. Any other number is gone when no process has it.
            gone = {
                name: info for name, info in owed.items()
                if name != self._me and isinstance(info, dict) and (info.get("pid") == os.getpid() or not _alive(info.get("pid")))
            }
            if gone:
                counts = [info.get("count") for info in gone.values()]
                since = min((str(info["since"]) for info in gone.values() if info.get("since")), default="")
                known = all(isinstance(count, int) for count in counts)
                total = sum(counts) if known else 0  # type: ignore[arg-type]
                many = f"{total} lines" if known and total > 1 else "a line" if known and total == 1 else "an unknown number of lines"
                detail = clean_text(f"{many} could not be written when June last stopped" + (f", the first at {since}" if since else ""), MOST_DETAIL)
                self._owe({"ev": "admin", "kind": "log_gap", "detail": detail}, clears=list(gone))

    def _unaccounted_cuts(self) -> list[int]:
        """Pieces kept in ``audit.half-lines`` that no ``audit_repaired`` line in the log accounts for: a cut whose line died with a
        process that stopped before there was room to write it (a kill as well as a normal stop). The newest are the ones left over,
        at most 20 (a log the owner cleared would otherwise count every old piece). Reads the log whole, but only when there are pieces."""
        try:
            pieces = [len(raw) for raw in self.audit_path.with_name(HALF_LINES).read_bytes().split(b"\n") if raw]
        except OSError:
            return []
        if not pieces:
            return []
        try:
            with open(self.audit_path, "rb") as handle:
                said = sum(1 for raw in handle if b'"kind":"audit_repaired"' in raw)
        except OSError:
            said = 0
        return pieces[-min(len(pieces) - said, 20):] if len(pieces) > said else []

    def _see(self, start: int, end: int) -> None:
        """Lines another process wrote between two places in the log: what the owner should hear of (a cut, a loss) is noted."""
        try:
            with open(self.audit_path, "rb") as handle:
                start = max(start, end - 1_048_576)
                handle.seek(start)
                data = handle.read(end - start)
        except OSError:
            return
        self._note_lines(data.split(b"\n"))

    def _see_tail(self) -> None:
        """The last lines of the log when a server starts: what the terminal wrote while the server was off. Told once whatever
        the number of starts, because what the owner is told is keyed by the line's number."""
        for entry in read_tail(self.audit_path, 200):
            self._note(entry)

    def _note_lines(self, lines) -> None:
        for raw in lines:
            try:
                self._note(json.loads(raw))
            except ValueError:
                continue

    def _note(self, entry: Any) -> None:
        if isinstance(entry, dict) and entry.get("ev") == "admin" and entry.get("kind") in NOTE_KINDS and isinstance(entry.get("seq"), int):
            found = (entry["seq"], str(entry["kind"]), str(entry.get("detail") or ""))
            if found not in self.notes:
                self.notes.append(found)

    def _set_aside(self, start: int, count: int) -> None:
        """Keep the half line that is about to be cut off the log, so the cut loses nothing. The disk may be full: then it is
        lost, and the log's next line still says it was cut."""
        try:
            with open(self.audit_path, "rb") as handle:
                handle.seek(start)
                piece = handle.read(count)
            side = os.open(self.audit_path.with_name(HALF_LINES), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                self._write_bytes(side, piece + b"\n")
            finally:
                os.close(side)
        except OSError as problem:
            log.warning("couldn't keep the half line of the audit log (%s)", _why(problem))

    def _rebuild_spent(self) -> None:
        """What was committed earlier today, read back from the log after a restart."""
        self._spent = []
        today = self._now().date().isoformat()
        try:
            size = self.audit_path.stat().st_size
            with open(self.audit_path, "rb") as handle:
                handle.seek(max(0, size - 4_000_000))
                lines = handle.read().split(b"\n")
        except OSError:
            return
        for raw in lines:
            try:
                entry = json.loads(raw)
                if str(entry.get("ts", ""))[:10] == today and "spent" in entry:
                    amount = _money(entry["spent"])
                    if amount is not None:
                        self._spent.append((today, amount))
            except (ValueError, AttributeError):
                continue

    def _append(self, entry: dict[str, Any], *, keep: bool = False) -> int:
        """Add one line to the log, chained to the one before. Returns its sequence number. Remembers whether it
        worked, for ``log_problem``. ``keep``: a line that says what already happened (a result, a grant, a device, an answer)
        is kept when it can't be written, and written, in order, when there is room: its time is when it happened. A line
        that comes before an action is never kept: the action doesn't run."""
        entry = {**entry}
        entry.setdefault("ts", self._now().isoformat())
        try:
            self._flush_waiting()  # what could not be written before goes first, so the order is the order it happened in
            seq = self._write(entry)
        except AuditError as problem:
            self._log_trouble = _why(problem)
            if keep:
                self._wait(entry)
            raise
        self._log_trouble = ""
        if not (self._waiting or self._owed or self._lost[0]):
            self._owed_since = ""
            if self._marked and self._update_state(lambda state: self._forget(state, (self._me,))):
                self._marked = False  # nothing of this process's is owed any more
        return seq

    def _wait(self, entry: dict[str, Any]) -> None:
        """Keep a line that could not be written. Past ``MOST_WAITING`` the oldest is dropped and counted: the log then says
        how many lines it lost and when, so it has a gap that says so, not one that is only there."""
        if not self._marked:
            self._owed_since = self._owed_since or str(entry.get("ts", ""))
            self._marked = self._update_state(self._set_marker)  # if this process is killed, the next start knows some of its lines were owed
        if len(self._waiting) >= MOST_WAITING:
            gone = self._waiting.popleft()
            self._lost[0] += 1
            self._lost[1] = self._lost[1] or str(gone.get("ts", ""))
            self._lost[2] = str(gone.get("ts", ""))
        self._waiting.append(entry)

    def _flush_waiting(self) -> None:
        """Write what could not be written before, in order. Raises ``AuditError`` while it still can't be written."""
        if self._lost[0]:
            count, first, last = self._lost
            self._write({"ev": "admin", "kind": "log_gap", "by": "June", "detail": clean_text(f"{count} line{'s' if count != 1 else ''} could not be written between {first} and {last}, and {'are' if count != 1 else 'is'} lost", MOST_DETAIL)})
            self._lost = [0, "", ""]
        while self._waiting:
            self._write({**self._waiting[0], "late": True})  # "late": written after it happened (its ``ts`` is when it did)
            self._waiting.popleft()

    def leave(self) -> None:
        """A process that ends, with lines still owed: leave the count beside the log, so the next start says how many were lost.
        Best effort, and the reserve goes to it. A process that is killed can't: its marker says some were owed."""
        with self._lock:
            owed = len(self._waiting) + self._lost[0] + len(self._owed)
            if owed:
                self.saver.make_room()
                self._update_state(lambda state: self._set_marker(state, owed))

    def waiting_lines(self) -> int:
        """How many lines are waiting to be written (a gap, or a cut half line, that is not yet in the log counts as one)."""
        with self._lock:
            return len(self._waiting) + (1 if self._lost[0] else 0) + len(self._owed)

    def flush_waiting(self) -> int:
        """Try to write the lines that are waiting. The server calls it on a timer, and once more when it stops. How many are
        still waiting."""
        with self._lock:
            if self._waiting or self._lost[0] or self._owed:
                try:
                    self._append({"ev": "admin", "kind": "log_back", "detail": "the log can be written again", "by": "June"})
                except AuditError:
                    pass  # ``_append`` kept why
            return len(self._waiting) + (1 if self._lost[0] else 0) + len(self._owed)

    def _log_gone(self) -> bool:
        """Whether the log had lines when this server last looked and the file is not there now: someone deleted or moved it.
        Writing would start a new chain out of sight (``verify`` of the new file would say all is well), so June stops and
        says so instead. A server that starts with no file has no lines to lose: that is a new log, not a gone one."""
        return self._head[2] > 0 and not self.audit_path.exists()

    def _write(self, entry: dict[str, Any]) -> int:
        if self._audit_error:
            raise AuditError(self._audit_error)
        if self._log_gone():
            raise AuditError("the log file is gone") from FileNotFoundError(errno.ENOENT, LOG_GONE)
        with self._locked() as fd:
            self._mend(fd)
            return self._put(fd, entry)

    def _put(self, fd: int, entry: dict[str, Any]) -> int:
        """Holding the lock: one line, chained to the one before, written whole or not at all. A write that goes only part of
        the way (a full disk) is cut back to where the line began, so the log never holds half a line, and the next writer, in
        this process or in a terminal, starts on a clean one. A full disk gets the reserve (saving.py) and one more try."""
        seq, previous, size = self._head
        entry = {**entry}
        entry.setdefault("ts", self._now().isoformat())
        entry["seq"], entry["prev"] = seq + 1, previous
        entry["hash"] = self._digest(previous, {key: value for key, value in entry.items() if key != "hash"})
        line = (json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
        try:
            self._put_whole(fd, line, size)
        except OSError as problem:
            if problem.errno not in SPACE or not self.saver.make_room():
                raise
            self._put_whole(fd, line, size)  # the megabyte kept for this is back on the disk
        self._head = (seq + 1, entry["hash"], size + len(line))
        self._update_state(lambda state: state.update(seq=seq + 1, hash=entry["hash"]))  # the last line, remembered beside the log (best effort)
        return seq + 1

    def _put_whole(self, fd: int, line: bytes, size: int) -> None:
        """Write ``line``, all of it. If that can't be done, cut the file back to ``size`` (where the line would have begun)."""
        rest = memoryview(line)
        try:
            while rest:
                written = self._write_bytes(fd, rest)
                if not written:
                    raise OSError("short write")
                rest = rest[written:]
        except OSError:
            try:
                if os.fstat(fd).st_size > size:
                    os.ftruncate(fd, size)
            except OSError as problem:  # the next writer cuts it (``_mend``), or can't write, and says why
                log.warning("couldn't cut a half line off the audit log (%s)", _why(problem))
            raise

    def verify(self) -> Verification:
        """Read the whole log and check every link. Says where it first goes wrong."""
        return verify_file(self.audit_path)

    def tail(self, count: int = 50) -> list[dict[str, Any]]:
        """The last ``count`` entries, newest last."""
        return read_tail(self.audit_path, count)

    def _log_why(self) -> str:
        """Why the log can't be written, as far as is known now, or "". Looks at nothing."""
        if self._audit_error:  # it never opened: nothing is written until June starts again
            return f"{self._audit_why or 'it could not be opened'}, and it needs a restart once that is fixed"
        return self._log_trouble

    def log_problem(self) -> str:
        """Why June can't write her log right now, in a few plain words, or "" when she can.

        Looks whether the file can be opened for adding a line, and writes nothing. Only after a write failed does it
        write, one ``admin`` line, because only a write shows that the log works again (a full disk opens fine)."""
        with self._lock:
            if self._audit_error:
                return self._log_why()
            if self._log_gone():  # looking must not bring it back empty and quiet
                self._log_trouble = LOG_GONE
                return self._log_trouble
            try:
                os.close(os.open(self.audit_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
            except OSError as problem:
                self._log_trouble = _why(problem)
                return self._log_trouble
            if self._log_trouble:
                try:
                    self._append({"ev": "admin", "kind": "log_back", "detail": "the log can be written again", "by": "June"})
                except AuditError:
                    pass  # ``_append`` kept why
            return self._log_trouble

    def trouble(self) -> str:
        """What stops June for a reason of her own, in words for the owner, or "": a policy file she can't read, or a log
        she can't write. A pause the owner asked for is not one of these. Looks at the log (``log_problem``)."""
        with self._lock:
            self._load_policy()
            if self._policy.broken:
                return "June's policy file can't be read"
            why = self.log_problem()
            return f"June can't write her log ({why})" if why else ""

    def read_back(self, before: int | None = None) -> Iterator[dict[str, Any]]:
        """The lines of the log, newest first, those with a ``seq`` below ``before``. Reads the file backwards in blocks, so
        a long log is not read whole. A line that isn't one of ours is passed over. Changes nothing. Nothing when there is no
        log yet; ``OSError`` when it can't be read."""
        try:
            handle = open(self.audit_path, "rb")
        except FileNotFoundError:
            return
        with handle:
            position, carried = handle.seek(0, os.SEEK_END), b""
            while position > 0:
                step = min(65536, position)
                position -= step
                handle.seek(position)
                lines = (handle.read(step) + carried).split(b"\n")  # the older block, then the start of the line it ends in
                carried = lines[0] if position > 0 else b""  # this block's first line may be cut: it goes with the next, older one
                for raw in reversed(lines[1:] if position > 0 else lines):
                    try:
                        entry = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and isinstance(entry.get("seq"), int) and (before is None or entry["seq"] < before):
                        yield entry

    def summary(self) -> dict[str, Any]:
        """For a status screen: paused or not, today's spending, and the log's last line."""
        with self._lock:
            self._load_policy()
            paused = self._current_pause()
            cap, per_purchase = self._caps()
            return {
                "paused": paused is not None,
                "paused_since": (paused or {}).get("since") or None,
                "paused_reason": (paused or {}).get("reason") or None,
                "paused_by": (paused or {}).get("by") or None,
                "paused_kind": (paused or {}).get("kind") or None,  # terminal, gate or device: its own word, not a name anyone types
                "profile": self._policy.profile,
                "spent_today": str(self.spent_today()),
                "daily_spending_cap": str(cap) if cap is not None else None,
                "per_purchase_cap": str(per_purchase) if per_purchase is not None else None,
                "just_do_it_cap": str(just_do_it) if (just_do_it := self.caps_if()["just_do_it"]) is not None else None,
                "audit_entries": self._head[0],
                "audit_last_hash": self._head[1],
                "save_problem": self.saver.problem or None,  # a change that couldn't be written, or no room left (saving.py)
                "policy_problem": self._policy.broken or None,
                "log_problem": self._log_why() or None,  # as far as is known: ``log_problem()`` looks
            }


def read_tail(path: Path, count: int = 50) -> list[dict[str, Any]]:
    """The last ``count`` entries of a log file, newest last. Changes nothing."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            handle.seek(max(0, size - 200_000))
            lines = handle.read().split(b"\n")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for raw in lines[-(count + 2) :]:
        try:
            item = json.loads(raw)
            if isinstance(item, dict):
                out.append(item)
        except ValueError:
            continue
    return out[-count:]


# What a kind's limit counts, in the words June may pass on to the owner (never the kind's own name: browser.checkout).
LIMIT_WORDS = {
    "command.run": "commands", "command.workspace": "commands that change the workspace", "file.write": "file writes",
    "skill.write": "skill changes", "memory.write": "notes in memory", "pinned.write": "changes to your profile",
    "job.create": "new jobs", "job.change": "job changes", "job.cancel": "job cancellations", "draft.write": "drafts",
    "reminders.add": "reminders added", "reminders.done": "reminders ticked off", "reminder.write": "reminders",
    "push.send": "notifications", "model.background": "background model calls", "net.fetch": "web requests",
    "browser.navigate": "pages opened", "browser.click": "clicks", "browser.search": "searches", "browser.type": "texts typed",
    "browser.submit": "forms sent", "browser.download": "downloads", "browser.signin": "sign-ins", "browser.checkout": "purchases",
    "purchase": "purchases", "payment": "payments", "research.run": "research runs", "mail.send": "emails sent",
    "message.send": "messages sent", "calendar.write": "calendar changes", "mail.file": "mails filed", "mail.draft": "mail drafts",
    "app.write": "app changes", "app.remove": "app removals", "app.suggest": "app suggestions", "mcp.call": "tool calls",
    "mcp.trusted": "tool calls", "mcp.signin": "connector sign-ins", "secret.read": "secrets read", "app.change": "changes by apps",
    "app.spend": "app purchases", "app.install": "app installs", "app.link": "app links",
}  # fmt: skip


def _span_words(seconds: int) -> str:
    if seconds % DAY == 0:
        return "a day" if seconds == DAY else f"{seconds // DAY} days"
    if seconds % HOUR == 0:
        return "an hour" if seconds == HOUR else f"{seconds // HOUR} hours"
    return f"{seconds} seconds"


def verify_file(path: Path) -> Verification:
    """Check a hash-chained log file from the start. Nothing is changed."""
    previous, count, seq = GENESIS, 0, 0
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except FileNotFoundError:
        return Verification(True)
    except OSError as problem:
        return Verification(False, problem=f"cannot read the log: {problem}")
    if data and not data.endswith(b"\n"):
        return Verification(False, problem="the log ends in half a line", line=data.count(b"\n") + 1)
    for number, raw in enumerate(data.split(b"\n")[:-1], start=1):
        try:
            entry = json.loads(raw)
            claimed = entry.pop("hash")
            if entry["prev"] != previous:
                return Verification(False, count, previous, "a line was removed, added or changed before this one", number)
            if entry["seq"] != seq + 1:
                return Verification(False, count, previous, "the line numbers skip", number)
            if Sentinel._digest(previous, entry) != claimed:
                return Verification(False, count, previous, "this line was changed", number)
        except (ValueError, KeyError, TypeError, AttributeError):
            return Verification(False, count, previous, "this line is not a log line", number)
        previous, count, seq = claimed, count + 1, seq + 1
    return Verification(True, count, previous)


# --- a command line, so the owner can look and stop June without the app ------------------------


def main(argv: list[str] | None = None) -> int:
    import argparse

    from .config import load_or_exit

    parser = argparse.ArgumentParser(prog="python -m june_server.sentinel", description="June's Sentinel: policy, pause and audit log.")
    parser.add_argument("--config", type=Path, help="the config file (default: the usual one)")
    parser.add_argument("--data", type=Path, help="the data folder (default: from the config)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="paused or not, today's spending, the log's length")
    tail = sub.add_parser("tail", help="the last entries in the audit log")
    tail.add_argument("-n", type=int, default=20)
    sub.add_parser("verify", help="check that no line of the audit log was changed or removed")
    pause = sub.add_parser("pause", help="June stops acting; reading still works")
    pause.add_argument("reason", nargs="*")
    sub.add_parser("resume", help="June acts again")
    for verdict in ORDER:
        one = sub.add_parser(verdict, help=f"set a kind of action to {verdict}")
        one.add_argument("kind")
    profile = sub.add_parser("profile", help="default or strict")
    profile.add_argument("name", choices=list(PROFILES))
    args = parser.parse_args(argv)

    settings = load_or_exit(args.config, "june sentinel")
    data_dir = args.data or settings.server.data_dir
    # Looking never changes anything: `verify` and `tail` do not even open the log for writing, and
    # `status` leaves a half-written last line alone (a server that starts repairs it and says so).
    if args.command == "verify":
        found = verify_file(Path(data_dir) / "audit.jsonl")
        print(f"audit log: {'ok' if found.ok else 'BROKEN'}, {found.lines} lines" + ("" if found.ok else f", line {found.line}: {found.problem}"))
        return 0 if found.ok else 1
    if args.command == "tail":
        for item in read_tail(Path(data_dir) / "audit.jsonl", args.n):
            print(json.dumps({key: item[key] for key in ("seq", "ts", "ev", "kind", "target", "verdict", "result", "approval") if key in item}))
        return 0
    actions = settings.actions
    sentinel = Sentinel(data_dir, cap=actions.daily_spending_cap, per_purchase=actions.per_purchase_cap, repair=args.command != "status")
    from .autonomy import Autonomy

    sentinel.autonomy = Autonomy.open(data_dir, None, currency=actions.currency)  # read as the server reads it; never moves the file
    try:
        return _run(args, sentinel)
    except ValueError as problem:
        print(problem, file=sys.stderr)
        return 2


def _run(args, sentinel: Sentinel) -> int:
    if args.command == "status":
        print(json.dumps(sentinel.summary(), indent=2))
    elif args.command == "pause":
        try:
            sentinel.pause(" ".join(args.reason), by="terminal")
        except NotSaved as problem:  # this is not the server: nothing is paused until the file is written
            print(f"June is NOT paused. The pause could not be saved ({problem.why}). Free some space or fix the data folder, then run it again.", file=sys.stderr)
            return 2
        print("June is paused. Reading still works. `resume` undoes it.")
    elif args.command == "resume":
        sentinel.resume(by="terminal")
        print("June acts again.")
    elif args.command in ORDER:
        try:
            sentinel.set_verdict(args.kind, args.command, by="terminal")
        except ValueError as problem:
            print(problem, file=sys.stderr)
            return 2
        floor = KINDS.get(kind_name(args.kind), UNKNOWN).floor
        print(f"{args.kind}: {args.command}" + (f" (but never looser than {floor})" if ORDER[args.command] < ORDER[floor] else ""))
        from .autonomy import SHOWN_AS, group_of

        found = group_of(args.kind)
        if found is not None and sentinel.autonomy is not None and ORDER[args.command] >= ORDER[floor]:
            held = sentinel.autonomy.choice(found.id)
            if ORDER[args.command] < ORDER[held]:
                print(f"Note: {found.label} is {SHOWN_AS[held]} in Settings, and this file can only make it stricter, so this changes nothing. Change the group in the app.")
    elif args.command == "profile":
        sentinel.set_profile(args.name, by="terminal")
        print(f"profile: {args.name}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

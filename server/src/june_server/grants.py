"""Grants: an approval that covers more than one action (contract 0.10, "Grants").

When the owner approves a card they can say "for this task" or "until a date" instead of "just this once". The
approval is then kept here as a grant, and the gate (``gate.py``) asks this store before it asks the owner again:

- A grant covers one kind of action on one target (and one origin, when it has one). No wildcards. For June's
  browser the target is the site's host and the origin its ``scheme://host[:port]``; a connector's tool is
  ``<server>/<tool>``; anything else is matched as it is written.
- It covers what started the action that asked for it: ``trigger`` (``you``, ``schedule`` or later ``app``) and
  ``source`` (the job or app), so a grant made in chat never covers June acting on her own, and one made for one
  schedule never covers another.
- ``task`` lasts until the task that asked is over (a Desk task until it ends, a chat reply until June has
  finished answering, a scheduled run until it ends), and at most 24 hours. ``until`` lasts to a time, at most 30
  days ahead. ``once`` is the approval itself: nothing is kept.
- Money (``purchase``, ``payment``, ``browser.checkout``) needs a cap: the most June may spend under the grant in
  all. The day's caps still apply on top, and so does the most grants may spend in a day without asking
  (``just_do_it``): without that cap set, a grant for money is refused.
- Some kinds are never granted: the ones that let a device in, change the rules or trust something new (the
  contract's once-only kinds), the ones June may never do, and the ones whose floor is "ask" (commands, sending as
  the owner, signing in, secrets, uploads). Money is the one kind with a floor of ask that a grant may cover, and
  only with its cap.
- A grant ends when its time or task ends, when its cap is spent, when the owner ends it (at once), or when the
  device that signed it is unpaired. While June is paused grants do nothing (the Sentinel denies first).

The store is a file only the owner can read: ``<data_dir>/grants.json``.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import clock
from .saving import NotSaved, Saver
from .sentinel import KINDS, clean_text

log = logging.getLogger("june.grants")

MODES = ("once", "task", "until")
TRIGGERS = ("you", "schedule", "app")
MONEY = frozenset({"purchase", "payment", "browser.checkout", "app.spend"})
# The contract's once-only kinds: a new device, a change to the rules, a new connector, a skill from outside, an app.
MADE_BY = ("device", "terminal", "job")
NO_DEVICE = frozenset({"terminal", "job"})  # made in a way that never had a device: decided by how it was made, not by a missing id

ONCE_ONLY = frozenset({"device.add", "policy.change", "mcp.connect", "skill.install", "pinned.write", "app.install", "app.link"})
# Kinds whose floor is "ask", in the Sentinel or in the contract's autonomy groups (commands, sending, signing in,
# secrets, uploads). A grant never covers them. Money has a floor of ask too, and is the one exception (with a cap).
FLOOR_ASK = frozenset({
    "command.run", "command.workspace", "mail.send", "message.send", "browser.signin", "secret.read", "browser.upload",
})
TASK_LONGEST = dt.timedelta(hours=24)
UNTIL_LONGEST = dt.timedelta(days=30)
KEEP_ENDED = dt.timedelta(days=30)  # ended grants stay in the file this long, for the record
WEB_KINDS = ("browser.", "net.")


class GrantError(ValueError):
    """A grant that can't be made as asked. The message says why, in plain words (a 422)."""


def grantable(kind: str) -> bool:
    """Whether a grant may cover this kind of action at all."""
    spec = KINDS.get(kind)
    if spec is None or kind in ONCE_ONLY or kind in FLOOR_ASK or spec.floor == "deny":
        return False
    return spec.floor != "ask" or kind in MONEY


def options(kind: str) -> list[str]:
    """What a proposal of this kind may offer under Approve (``grant_options``)."""
    return ["once", "task", "until"] if grantable(kind) else ["once"]


def place(kind: str, target: str) -> tuple[str, str | None]:
    """The target and origin a grant is matched on. For the browser, a page's address becomes its host and origin
    (``shop.example``, ``https://shop.example``): a grant is for a site, never one path or query."""
    text = str(target or "").strip()
    if kind.startswith(WEB_KINDS) and "://" in text:
        try:
            parts = urlsplit(text)
            host = (parts.hostname or "").lower()
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            return text, None
        if host and parts.scheme.lower() in ("http", "https"):
            return host, f"{parts.scheme.lower()}://{host}{port}"
    return text, None


def _money(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _when(value: Any) -> dt.datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        moment = value
    else:
        try:
            moment = dt.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            raise GrantError("grant_until isn't a time") from None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment


@dataclass
class Grant:
    id: str
    kind: str
    target: str
    scope: str  # once, task or until
    made_at: str
    expires_at: str  # when it ends at the latest: the task's 24 hours, or grant_until
    title: str = ""
    origin: str | None = None
    task_id: str | None = None
    trigger: str = "you"
    source: str | None = None
    cap: str | None = None  # money: the most it may spend in all
    currency: str | None = None
    spent: str = "0"
    spends: list[list[str]] = field(default_factory=list)  # [day, amount] for each spend, for the day's total
    uses: int = 0
    proposal_id: str | None = None
    device_id: str | None = None
    signed_with: str | None = None
    # How it was made: "device" (a paired device approved it), "terminal" (the owner made it from the command line) or
    # "job" (a scheduled job made it itself). Left empty by a version that did not record it: it counts as a device's.
    made_by: str = ""
    ended_at: str | None = None
    ended_why: str | None = None

    @property
    def active(self) -> bool:
        return self.ended_at is None and self.scope != "once"

    def api(self) -> dict:
        """The contract's ``Grant``."""
        out: dict[str, Any] = {
            "id": self.id, "title": self.title or f"{self.kind} on {self.target}", "kind": self.kind,
            "target": self.target, "scope": self.scope, "trigger": self.trigger, "uses": self.uses, "made_at": self.made_at,
        }
        if self.origin:
            out["origin"] = self.origin
        if self.task_id:
            out["task_id"] = self.task_id
        if self.scope == "until" or self.scope == "task":
            out["until"] = self.expires_at
        if self.source:
            out["source"] = self.source
        if self.cap is not None:
            out["cap"] = {"amount": self.cap, "currency": self.currency or ""}
            out["spent"] = {"amount": self.spent, "currency": self.currency or ""}
        if self.proposal_id:
            out["proposal_id"] = self.proposal_id
        if self.device_id:
            out["device_id"] = self.device_id
        return out


class Grants:
    """The grants in force, on disk. Thread-safe: the gate checks from the event loop and from worker threads."""

    def __init__(
        self,
        path: Path | None,
        *,
        now: Callable[[], dt.datetime] = clock.now,
        just_do_it: Callable[[], Decimal | None] | None = None,
        note: Callable[..., None] | None = None,
    ) -> None:
        self.path = path
        self._now = now
        self._just_do_it = just_do_it or (lambda: None)  # the most grants may spend in a day; None: not set
        self._note = note  # writes an ``admin`` line in the gate's log
        self._lock = threading.RLock()
        self.device_here: Callable[[str], bool] | None = None  # whether a device is still paired: a grant of one that is not ends
        self.saver = Saver(path.parent if path is not None else None)  # saving.py: the server gives every store the same one
        self._grants: dict[str, Grant] = {}
        self._holding: dict[str, list[Decimal]] = {}  # amounts being spent right now under each grant
        self._load()

    # --- the file ---

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            items = raw.get("grants", []) if isinstance(raw, dict) else []
        except (OSError, ValueError) as problem:
            # A file that can't be read grants nothing: every action asks again.
            log.warning("grants.json can't be read (%s); no grant is in force", type(problem).__name__)
            return
        for item in items:
            try:
                grant = Grant(**{key: value for key, value in item.items() if key in Grant.__dataclass_fields__})
            except TypeError:
                continue
            self._grants[grant.id] = grant

    def _save(self, *, takes: bool = True, loud: bool = False) -> None:
        """Write the grants (saving.py). A grant that ends takes power away: it has ended in memory, and if it can't be
        written it is kept and tried again. A new grant gives power (``takes=False``): written first, and not made if it
        can't be. ``loud``: say so with ``NotSaved``, a route's 503. The gate's own checks, which end grants too, are quiet:
        what they ended stays ended, and is written as soon as it can be."""
        if self.path is None:
            return
        cutoff = self._now() - KEEP_ENDED
        kept = [g for g in self._grants.values() if g.ended_at is None or _when(g.ended_at) > cutoff]
        self._grants = {g.id: g for g in kept}
        text = json.dumps({"grants": [asdict(g) for g in kept]}, indent=2, sort_keys=True) + "\n"
        try:
            self.saver.write(self.path, text, takes=takes)
        except NotSaved:
            if loud:
                raise

    def _admin(self, what: str, grant: Grant, detail: str = "", by: str = "") -> None:
        if self._note is None:
            return
        try:
            self._note(what, f"{grant.kind} {grant.target}", detail or grant.id, by or grant.device_id or "owner")
        except Exception as problem:  # the log's line never stops the grant
            log.warning("Couldn't log a grant change: %s", type(problem).__name__)

    # --- making and ending ---

    def add(
        self, *, kind: str, target: str, mode: str, cap: Any = None, until: Any = None, task_id: str | None = None,
        trigger: str | None = "you", source: str | None = None, approved_by: Any = None, proposal_id: str | None = None,
        origin: str | None = None, currency: str | None = None, title: str = "", made_by: str = "device",
    ) -> Grant:
        """Keep an approval as a grant. Called when an approved proposal carries ``grant: task|until``.

        ``approved_by`` is the proposal's ``ApprovedBy`` (or a dict like it, or a device id). Raises ``GrantError``
        (a 422) when this kind can't be granted, or the grant asks for more than the contract allows. ``once``
        returns a grant that is already used and keeps nothing."""
        if mode not in MODES:
            raise GrantError("grant is once, task or until")
        if made_by not in MADE_BY:
            raise GrantError("a grant is made by a device, the terminal or a job")
        kind = str(kind or "").strip().lower()
        trigger = trigger or "you"
        if trigger not in TRIGGERS:
            raise GrantError("trigger is you, schedule or app")
        found_target, found_origin = place(kind, target)
        if not found_target:
            raise GrantError("A grant needs a target")
        origin = origin or found_origin
        device_id, signed_with = _approver(approved_by)
        now = self._now()
        grant = Grant(
            id="grt_" + secrets.token_urlsafe(9), kind=kind, target=found_target, scope=mode, made_at=now.isoformat(),
            expires_at=now.isoformat(), title=clean_text(title, 120), origin=origin, task_id=task_id or None,
            trigger=trigger, source=source or None, proposal_id=proposal_id or None, device_id=device_id, signed_with=signed_with,
            made_by=made_by,
        )
        if mode == "once":
            grant.ended_at, grant.ended_why, grant.uses = now.isoformat(), "used", 1
            return grant
        if not grantable(kind):
            raise GrantError(f"{kind} can only be approved once at a time")
        if mode == "task":
            if not task_id:
                raise GrantError("A task grant needs the task it is for")
            ends = now + TASK_LONGEST
        else:
            ends = _when(until)
            if ends is None:
                raise GrantError("An until grant needs grant_until")
            if ends <= now:
                raise GrantError("grant_until has passed")
            if ends > now + UNTIL_LONGEST:
                raise GrantError("A grant lasts 30 days at most")
        grant.expires_at = ends.isoformat()
        if kind in MONEY:
            amount = _money(cap.amount if hasattr(cap, "amount") else cap)
            if amount is None:
                raise GrantError("A grant for money needs grant_cap")
            if self._just_do_it() is None:
                raise GrantError("Grants can't spend money until a daily Just do it limit is set")
            grant.cap = str(amount)
            grant.currency = (currency or getattr(cap, "currency", None) or "").upper() or None
        elif cap not in (None, ""):
            raise GrantError("grant_cap is only for money")
        with self._lock:
            self._grants[grant.id] = grant
            try:
                self._save(takes=False, loud=True)
            except NotSaved:
                self._grants.pop(grant.id, None)  # a grant that couldn't be saved is not made
                raise
        self._admin("grant", grant, f"{grant.id} {mode} until {grant.expires_at[:16]}")
        return grant

    def revoke(self, grant_id: str, by: str = "owner") -> bool:
        """End a grant now. False if there is no such grant in force."""
        with self._lock:
            grant = self._grants.get(grant_id)
            if grant is None or grant.ended_at is not None:
                return False
            self._end(grant, "revoked")
            unsaved: NotSaved | None = None
            try:
                self._save(loud=True)
            except NotSaved as problem:
                unsaved = problem  # it has ended all the same, and is written as soon as it can be
        self._admin("grant_end", grant, f"{grant.id} revoked", by)
        if unsaved is not None:
            raise unsaved
        return True

    def _end(self, grant: Grant, why: str) -> None:
        grant.ended_at, grant.ended_why = self._now().isoformat(), why

    def end_task(self, task_id: str) -> None:
        """The task, reply or scheduled run is over: its task grants end."""
        if not task_id:
            return
        ended = []
        with self._lock:
            for grant in self._grants.values():
                if grant.active and grant.scope == "task" and grant.task_id == task_id:
                    self._end(grant, "task over")
                    ended.append(grant)
            if ended:
                self._save()
        for grant in ended:
            self._admin("grant_end", grant, f"{grant.id} task over")

    def end_target_prefix(self, kinds: tuple[str, ...], prefix: str, why: str, suffix: str = "") -> None:
        """Grants of these kinds whose target starts with ``prefix`` end: a connector's sign-in changed (signed out, or in
        again perhaps as someone else), and a grant is for the tool by name, so it must not carry over."""
        ended = []
        with self._lock:
            for grant in self._grants.values():
                if grant.active and grant.kind in kinds and grant.target.startswith(prefix) and grant.target.endswith(suffix):
                    self._end(grant, why)
                    ended.append(grant)
            if ended:
                self._save()
        for grant in ended:
            self._admin("grant_end", grant, f"{grant.id} {why}")

    def _lost(self, grant: Grant) -> bool:
        """A grant a device made whose device is not paired any more, or that does not say which device made it (a version
        that did not record it): it ends and the action asks again. Only one made by the terminal or by a job could never
        have had a device."""
        if grant.made_by in NO_DEVICE:
            return False
        return not (grant.device_id and self.device_here is not None and self.device_here(grant.device_id))

    def end_unless(self, here: Callable[[str], bool]) -> dict[str, int]:
        """End the grants of devices that are not here (removed while the server was off), and those of a device kind that
        name no device. How many ended, by device ("" for one that named none)."""
        with self._lock:
            lost: dict[str, list[Grant]] = {}
            for grant in self._grants.values():
                if grant.active and grant.made_by not in NO_DEVICE and not (grant.device_id and here(grant.device_id)):
                    lost.setdefault(grant.device_id or "", []).append(grant)
            for grants in lost.values():
                for grant in grants:
                    self._end(grant, "device removed")
            if lost:
                self._save()
        for grants in lost.values():
            for grant in grants:
                self._admin("grant_end", grant, f"{grant.id} device removed")
        return {device_id: len(grants) for device_id, grants in sorted(lost.items())}

    def end_device(self, device_id: str) -> int:
        """The device that signed them was unpaired: its grants end. How many."""
        ended = []
        with self._lock:
            for grant in self._grants.values():
                if grant.active and grant.device_id == device_id:
                    self._end(grant, "device removed")
                    ended.append(grant)
            if ended:
                self._save()
        for grant in ended:
            self._admin("grant_end", grant, f"{grant.id} device removed")
        return len(ended)

    # --- looking ---

    def _expire(self) -> None:
        now, changed = self._now(), False
        for grant in self._grants.values():
            if grant.active and _when(grant.expires_at) <= now:
                self._end(grant, "time up")
                changed = True
            elif grant.active and self.device_here is not None and self._lost(grant):
                # The device that signed it was removed (from the terminal, say, while the server ran): it stops covering at once.
                self._end(grant, "device removed")
                self._admin("grant_end", grant, f"{grant.id} device removed")
                changed = True
        if changed:
            self._save()

    def active(self) -> list[Grant]:
        """The grants still in force, newest first."""
        with self._lock:
            self._expire()
            return sorted((g for g in self._grants.values() if g.active), key=lambda g: g.made_at, reverse=True)

    def get(self, grant_id: str) -> Grant | None:
        with self._lock:
            return self._grants.get(grant_id)

    def spent_today(self) -> Decimal:
        """What grants spent today, all together, and what they are spending now (the Just do it limit counts this)."""
        today = self._now().date().isoformat()
        with self._lock:
            done = sum((Decimal(amount) for g in self._grants.values() for day, amount in g.spends if day == today), Decimal(0))
            return done + sum((amount for held in self._holding.values() for amount in held), Decimal(0))

    def covering(
        self, kind: str, target: str, *, trigger: str = "you", source: str | None = None, task: str | None = None, cost: Any = None,
    ) -> Grant | None:
        """The grant that covers this action, or None. Money must fit the grant's cap and today's Just do it limit."""
        where, origin = place(kind, target)
        trigger = trigger or "you"
        with self._lock:
            self._expire()
            for grant in sorted(self._grants.values(), key=lambda g: g.made_at):
                if not grant.active or grant.kind != kind or grant.target != where:
                    continue
                if grant.origin and grant.origin != origin:
                    continue
                if grant.trigger != trigger or (grant.source and grant.source != (source or None)):
                    continue
                if grant.scope == "task" and grant.task_id != task:
                    continue
                if not grantable(kind):  # a kind that stopped being grantable (a newer, stricter server)
                    continue
                if kind in MONEY and not self._fits(grant, cost):
                    continue
                return grant
        return None

    def _fits(self, grant: Grant, cost: Any) -> bool:
        amount = _money(cost)
        if amount is None or grant.cap is None:
            return False  # money with no amount, or a grant with no cap, is never covered
        if Decimal(grant.spent) + sum(self._holding.get(grant.id, []), Decimal(0)) + amount > Decimal(grant.cap):
            return False
        limit = self._just_do_it()
        return limit is not None and self.spent_today() + amount <= limit

    def still(self, grant_id: str, cost: Any = None, *, hold: bool = False) -> bool:
        """At the moment of running: is this grant still in force, and does the cost still fit? ``hold`` keeps the
        cost counted until ``release``, so two purchases at once can't both fit under a cap that holds one."""
        with self._lock:
            self._expire()
            grant = self._grants.get(grant_id)
            if grant is None or not grant.active or not grantable(grant.kind):
                return False
            if grant.kind not in MONEY:
                return True
            if not self._fits(grant, cost):
                return False
            if hold and (amount := _money(cost)) is not None:
                self._holding.setdefault(grant_id, []).append(amount)
            return True

    def release(self, grant_id: str, cost: Any) -> None:
        """A held cost is done with: counted by ``used``, or not spent at all."""
        amount = _money(cost)
        with self._lock:
            held = self._holding.get(grant_id, [])
            if amount is not None and amount in held:
                held.remove(amount)

    def used(self, grant_id: str, spent: Any = None) -> None:
        """An action ran under the grant: count it, and what it spent. A grant whose cap is spent ends."""
        with self._lock:
            grant = self._grants.get(grant_id)
            if grant is None:
                return
            grant.uses += 1
            amount = _money(spent) if spent not in (None, "") else None
            if amount is not None:
                grant.spent = str(Decimal(grant.spent) + amount)
                grant.spends.append([self._now().date().isoformat(), str(amount)])
                if grant.cap is not None and Decimal(grant.spent) >= Decimal(grant.cap):
                    self._end(grant, "cap spent")
            self._save()


def _approver(approved_by: Any) -> tuple[str | None, str | None]:
    """The device id and key from an ``ApprovedBy``, a dict like it, or a device id."""
    if approved_by is None:
        return None, None
    if isinstance(approved_by, str):
        return approved_by or None, None
    if isinstance(approved_by, dict):
        return approved_by.get("device_id"), approved_by.get("signed_with")
    return getattr(approved_by, "device_id", None), getattr(approved_by, "signed_with", None)

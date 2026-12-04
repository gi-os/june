"""What the gate shows (contract 0.10, The gate): ``GET /gate`` and ``GET /gate/audit``.

The read side only. Everything here is something the gate already knows: ``Sentinel.summary()`` (paused, spent today, the
caps, the log's length and head, what is wrong), the devices' signed-only switch, and the log itself. Nothing is made up and
nothing is changed. The log page leaves out what the contract's ``AuditEntry`` leaves out (``detail``, ``reason``: what June
wrote), and the internal ``start`` lines ("this approved action is starting").
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from .autonomy import plain
from .devices import clean_name
from .models import IsoTime, Model, Money
from .sentinel import Sentinel

MOST_PROBLEM = 300


class GateCaps(Model):
    per_day: Money | None = None
    per_purchase: Money | None = None
    just_do_it: Money | None = None


class GateLog(Model):
    entries: int
    head: str


class GateView(Model):
    """``Gate`` in the contract. The fields marked ``?`` are left out when they have no value."""

    paused: bool
    since: IsoTime | None = None
    why: str | None = None
    by: str | None = None
    spent_today: Money
    caps: GateCaps
    signed_only: bool
    unsigned_approvers: int | None = None
    log: GateLog
    problem: str | None = None


class AuditEntry(Model):
    """``AuditEntry`` in the contract. ``rule`` is the gate's own word for what decided it: the contract lists some, and the
    log also holds ``policy``, ``rule``, ``caller``, ``audit``, ``broken``, ``address`` and ``unknown``, which pass as they are.
    ``late`` is true on a line written after it happened, because the log could not be written then: ``at`` is when it
    happened, and the line's place in the chain is when it was written."""

    seq: int
    at: IsoTime
    event: Literal["check", "approval", "result", "admin"]
    kind: str
    target: str | None = None
    verdict: Literal["allow", "ask", "deny"] | None = None
    rule: str | None = None
    result: str | None = None
    proposal_id: str | None = None
    grant_id: str | None = None
    device_id: str | None = None
    signed_with: Literal["tap", "auth", "none"] | None = None
    amount: Money | None = None
    trigger: Literal["you", "schedule", "app"] | None = None
    source: str | None = None
    by: str | None = None
    late: bool | None = None
    hash: str


class AuditPage(Model):
    items: list[AuditEntry]
    more: bool | None = None


def _money(value: Any, currency: str) -> Money | None:
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return Money(amount=plain(amount), currency=currency) if amount.is_finite() and amount >= 0 else None


def _time(value: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def by_words(pause: dict) -> str | None:
    """Who paused, in the contract's words: a device's name, ``server`` (the command line) or ``June`` (the gate stopped
    herself). The kind of actor is not a name anyone can type: a pause file written by the gate says ``terminal`` or
    ``sentinel`` itself, and what a device is called is only ever shown as that."""
    by, kind = str(pause.get("by") or ""), str(pause.get("kind") or "")
    if kind == "terminal" or (not kind and by == "terminal"):
        return "server"
    if kind == "gate" or (not kind and by == "sentinel"):
        return "June"
    if kind == "device" and by.strip().casefold() in ("server", "june", "terminal", "sentinel"):
        return f"{clean_name(by)} (device)"  # a phone called "June" or "terminal" is not the gate stopping herself or the command line
    return clean_name(by) or None  # a device's name as the devices show it: plain, on one line, cut


def problem_words(sentinel: Sentinel, summary: dict) -> str | None:
    """What is wrong that stops June or her saving, in words: the file's name and what is wrong, never a path."""
    found = []
    for key in ("policy_problem", "log_problem", "save_problem"):
        text = str(summary.get(key) or "").strip()
        if text:
            text = text.replace(str(sentinel.policy_path), sentinel.policy_path.name).replace(str(sentinel.audit_path), sentinel.audit_path.name)
            found.append(text.replace(str(sentinel.data_dir), "").strip())
    if summary.get("policy_problem"):
        found[0] = f"{sentinel.policy_path.name} can't be read: {found[0]}"
    return " ".join(found)[:MOST_PROBLEM] or None


def gate_view(sentinel: Sentinel, devices, currency: str) -> GateView:
    """``Gate``: from what the gate already knows."""
    summary = sentinel.summary()
    caps = {name: _money(summary.get(key), currency) for name, key in (("per_day", "daily_spending_cap"), ("per_purchase", "per_purchase_cap"), ("just_do_it", "just_do_it_cap"))}
    paused = bool(summary["paused"])
    return GateView(
        paused=paused,
        since=_time(summary.get("paused_since")) if paused else None,
        why=(summary.get("paused_reason") or None) if paused else None,
        by=by_words({"by": summary.get("paused_by"), "kind": summary.get("paused_kind")}) if paused else None,
        spent_today=_money(summary.get("spent_today") or "0", currency) or Money(amount="0", currency=currency),
        caps=GateCaps(**caps),
        signed_only=bool(devices.moving.signed_only),
        unsigned_approvers=devices.unsigned_approvers() or None,
        log=GateLog(entries=int(summary["audit_entries"]), head=str(summary["audit_last_hash"])),
        problem=problem_words(sentinel, summary),
    )


# --- the log ---------------------------------------------------------------------------------------------


_EVENTS = {"check", "approval", "result", "admin"}
_TRIGGERS = {"you", "schedule", "app"}
_KEYS = {"tap", "auth", "none"}
_HEX = re.compile(r"^[0-9a-f]{64}$")


def audit_entry(raw: dict, currency: str) -> AuditEntry | None:
    """One line of the log as ``AuditEntry``, or None for a line the contract has no event for (``start``). Only fields
    the contract names are read, each from the line's own field: nothing is borrowed from another line."""
    event, at, seq = raw.get("ev"), _time(raw.get("ts")), raw.get("seq")
    if event not in _EVENTS or at is None or not isinstance(seq, int) or not _HEX.match(str(raw.get("hash") or "")):
        return None
    spent = raw.get("spent") if raw.get("spent") not in (None, "") else raw.get("cost")
    return AuditEntry(
        seq=seq,
        at=at,
        event=event,
        kind=str(raw.get("kind") or ""),
        target=str(raw["target"]) if raw.get("target") else None,
        verdict=raw.get("verdict") if raw.get("verdict") in ("allow", "ask", "deny") else None,
        rule=str(raw["rule"]) if raw.get("rule") else None,
        result=str(raw["result"]) if raw.get("result") else None,
        proposal_id=str(raw["approval"]) if raw.get("approval") else None,
        grant_id=str(raw["grant"]) if raw.get("grant") else None,
        device_id=str(raw["device"]) if raw.get("device") else None,
        signed_with=raw.get("signed_with") if raw.get("signed_with") in _KEYS else None,
        amount=_money(spent, currency) if spent not in (None, "") else None,
        trigger=raw.get("trigger") if raw.get("trigger") in _TRIGGERS else None,
        source=str(raw["source"]) if raw.get("source") else None,
        by=(clean_name(raw["by"]) or None) if raw.get("by") else None,  # a name as the devices show it, however it was sent
        late=True if raw.get("late") is True else None,  # true or left out, never false
        hash=str(raw["hash"]),
    )


def audit_page(sentinel: Sentinel, before: int | None, limit: int, currency: str) -> AuditPage:
    """The log, newest first: at most ``limit`` lines with a ``seq`` below ``before`` (the newest when none), and ``more``
    when older ones are left."""
    seen: list[AuditEntry] = []
    older = False
    for raw in sentinel.read_back(before):
        found = audit_entry(raw, currency)
        if found is None:
            continue
        if len(seen) == limit:
            older = True
            break
        seen.append(found)
    return AuditPage(items=seen, more=True if older else None)

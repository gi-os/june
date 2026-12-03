"""The gate's record, checked by Keys before it gives a password or a card.

Every action June takes is checked by the gate in Core, and the check is a line in Core's audit log:
``{"ev": "check", "kind": "browser.signin", "target": "https://shop.example/login", "verdict": "ask", "seq": 42,
"prev": ..., "hash": ...}``. Core names that line (its ``seq``) when it asks Keys for a login or a card.

With read access to the audit log, Keys looks the line up and checks that it is a check of the right
kind, for the same site, recent, allowed or asked (and then approved), for the same amount when it is a
card, and that its hash fits the line before it. Each record is good for one fill. Without access to the
log, Keys can only check that a record is named and not used before; ``june doctor`` says so.

This does not make Core unable to lie: Core writes the audit log, so Core taken over can write a line.
But a bug that skips the gate gets nothing, and every fill leaves a line in both logs.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

TAIL = 8_000_000  # how much of the end of the audit log is searched: far more than a day of checks


def origin(url: str) -> str:
    """``https://host[:port]`` of a web address, lower case, or "" if it has no host."""
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return ""
    if not host or parts.scheme.lower() not in ("http", "https"):
        return ""
    default = 443 if parts.scheme.lower() == "https" else 80
    return f"{parts.scheme.lower()}://{host}" + (f":{port}" if port and port != default else "")


def amount(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def _digest(previous: str, entry: dict[str, Any]) -> str:
    """The audit log's own link: sha256 of the previous hash, a newline, and the line without its hash."""
    body = json.dumps({k: v for k, v in entry.items() if k != "hash"}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256((previous + "\n" + body).encode()).hexdigest()


class Records:
    def __init__(self, audit_log: Path | None, hours: float = 24.0, now=None) -> None:
        self.audit_log = audit_log
        self.hours = hours
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))

    @property
    def checked(self) -> bool:
        """Whether records are looked up in the audit log, not only taken at Core's word."""
        return self.audit_log is not None

    def readable(self) -> bool:
        if self.audit_log is None:
            return False
        try:
            with open(self.audit_log, "rb"):
                return True
        except OSError:
            return False

    @staticmethod
    def named(record: Any) -> bool:
        """Whether a request names a gate record at all: ``{"seq": <a line number>, "approval": ...}``."""
        seq = record.get("seq") if isinstance(record, dict) else None
        return isinstance(seq, int) and not isinstance(seq, bool) and seq > 0

    def check(self, record: Any, kind: str, site_origin: str, cost: Decimal | None = None) -> tuple[str, str]:
        """``(why not, the record's key)``. ``why not`` is "" when the record lets this fill happen; the key
        is what marks the record used."""
        if not self.named(record):
            return "There is no gate record.", ""
        seq = record["seq"]
        approval = str(record.get("approval") or "").strip()
        if self.audit_log is None:
            return "", f"seq:{seq}"
        entry, problem = self._find(seq)
        if entry is None:
            return problem, ""
        if entry.get("ev") != "check" or entry.get("kind") != kind:
            return "The gate's record is for something else.", ""
        verdict = entry.get("verdict")
        if verdict not in ("allow", "ask"):
            return "The gate did not allow this.", ""
        if verdict == "ask" and not approval:
            return "The gate asked for the owner's OK, and there is none.", ""
        if origin(str(entry.get("target", ""))) != site_origin:
            return "The gate's record is for another site.", ""
        if cost is not None and amount(entry.get("cost")) != cost:
            return "The gate's record is for another amount.", ""
        when = _time(entry.get("ts"))
        now = self._now()
        if when is None:
            return "The gate's record has no time.", ""
        if when.tzinfo is None:
            now = now.astimezone().replace(tzinfo=None)
        if now - when > dt.timedelta(hours=self.hours) or when - now > dt.timedelta(minutes=5):
            return "The gate's record is too old.", ""
        return "", str(entry.get("hash", f"seq:{seq}"))

    def _find(self, seq: int) -> tuple[dict | None, str]:
        try:
            with open(self.audit_log, "rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - TAIL))
                tail = handle.read()
        except OSError:
            return None, "Keys can't read the gate's audit log."
        lines = tail.split(b"\n")
        if size > TAIL:
            lines = lines[1:]  # the first may be cut in half
        previous: dict | None = None
        for raw in lines:
            if not raw.strip():
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                previous = None
                continue
            if not isinstance(entry, dict):
                previous = None
                continue
            if entry.get("seq") == seq:
                if entry.get("hash") != _digest(str(entry.get("prev", "")), entry):
                    return None, "The gate's record doesn't match its hash."
                if previous is not None and previous.get("hash") != entry.get("prev"):
                    return None, "The gate's record isn't linked to the line before it."
                return entry, ""
            previous = entry
        return None, "The gate has no such record."


def _time(value: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None

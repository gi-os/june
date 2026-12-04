"""Who may approve, and how an approval is checked (contract 0.10, Signed approvals and Moving to 0.10).

Until the iPhone app signs, nothing changes for it: an ``app`` device that sent no keys approves
without a signature, the 0.9 way, until signed only is on, whenever it was paired. A device that sent
keys always signs. Some approvals never go unsigned once a device can sign: letting a new device in
(``device.add``) and changing the rules (``policy.change``) once any device signs, and an outside
app's sign-in always.

``<data_dir>/signing.json``, written the first time the server runs with signed approvals, keeps:

- ``signed_only``: when on, every approval must be signed. ``set_signed_only`` flips it; turning it on
  needs an ``app`` device that signs, so you can't lock yourself out. (Turning it off is a
  ``policy.change`` the owner approves; the autonomy settings call this once that is approved.)
  It starts on by itself when the first ``app`` device that pairs on a setup sends keys: a new
  install with an app that signs is signed only from its first pairing. If that first device has no
  keys (today's app), it stays off.
- ``first_app``: the first ``app`` device that paired, so that rule runs once (``before`` on a server
  that already had devices when it moved).
- ``paired_before``: the devices the server had at that moment, for the record. Approving unsigned
  doesn't depend on it.

``check`` is the signature check ``POST /proposals/{id}`` runs for a first approval, in the
contract's order after the revision, expiry and pause checks: there is a signature (unless this
device may still approve unsigned), the key is enough for the tier, and the signature verifies
over the bytes the server rebuilds from its own intent.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import threading
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from . import clock, intents
from .errors import ApiError
from .models import Proposal, ProposalDetail, iso
from .saving import NotSaved, Saver

log = logging.getLogger("june.signing")

FILE = "signing.json"
# Once any device signs, these always need a signature: an old token can't let a new device in or loosen the rules.
ALWAYS_SIGNED = frozenset({"device.add", "policy.change"})


BEFORE = "before"  # first_app on a server that already had devices when it moved

# What a device that waits for its owner's OK is told (and what its owner reads). A wait nobody answers ends the device.
WAITING = "Waiting for approval on your other phone."
NOT_APPROVED = "This device wasn't approved. Pair again."
REQUEST_TITLE = "A new device is waiting for your OK"
MOST_NAME = 24  # how much of a stranger's device name goes into the words the owner reads


class Moving:
    """The switch and the mark for moving to signed approvals, kept in ``signing.json``."""

    def __init__(self, data_dir: Path, current: Iterable[str] = ()) -> None:
        self._path = data_dir / FILE
        self.saver = Saver(data_dir)  # saving.py: the server gives every store the same one
        self._lock = threading.Lock()
        self._before: set[str] = set()
        self._signed_only = False
        self._first_app: str | None = None
        self._undo: tuple | None = None  # how to take back the last app_paired, if its device isn't saved
        try:
            found = json.loads(self._path.read_text(encoding="utf-8"))
            self._before = {item for item in found.get("paired_before", []) if isinstance(item, str)}
            self._signed_only = found.get("signed_only") is True
            first = found.get("first_app")
            self._first_app = first if isinstance(first, str) else (BEFORE if self._before else None)
        except FileNotFoundError:
            # The first run with signed approvals: every device paired until now was paired the old way.
            self._before = set(current)
            self._first_app = BEFORE if self._before else None
            self._save(moved_at=iso(clock.now()))
        except (OSError, ValueError, AttributeError, TypeError):
            # Unreadable: the strict reading. Nobody approves unsigned until the file is fixed.
            log.warning("%s can't be read. Every approval must be signed until it is fixed.", self._path)
            self._signed_only = True

    def _text(self, moved_at: str | None = None) -> str:
        saved: dict = {"signed_only": self._signed_only, "paired_before": sorted(self._before), "first_app": self._first_app}
        try:
            old = json.loads(self._path.read_text(encoding="utf-8"))
            saved["moved_at"] = old.get("moved_at") or moved_at
        except (OSError, ValueError, AttributeError):
            saved["moved_at"] = moved_at or iso(clock.now())
        return json.dumps(saved, indent=2)

    def _save(self, moved_at: str | None = None) -> bool:
        """Write the file. False if it couldn't be written (what is in memory is right, the file is behind)."""
        try:
            self.saver.write(self._path, self._text(moved_at), takes=False)
        except NotSaved:
            return False
        return True

    @property
    def signed_only(self) -> bool:
        return self._signed_only

    def paired_before(self, device_id: str) -> bool:
        """Whether the server had this device when it moved to signed approvals."""
        return device_id in self._before

    def may_approve_unsigned(self, device_id: str) -> bool:
        """A device without keys may approve without a signature until signed only is on (its app can't sign yet)."""
        return not self._signed_only

    def app_paired(self, device_id: str, signs: bool) -> None:
        """An ``app`` device is pairing. If it is the setup's first, signed only starts on when it sent keys.
        Raises ``ApiError`` (503) when that can't be written down, and changes nothing: a restart must never find
        signed only off behind a setup that started with a phone that signs."""
        with self._lock:
            if self._first_app is not None:
                return
            was = (self._first_app, self._signed_only)
            self._first_app = device_id
            if signs:
                self._signed_only = True
            try:
                self.saver.write(self._path, self._text(), takes=False)  # pairing gives power: written first (saving.py)
            except NotSaved:
                self._first_app, self._signed_only = was
                raise
            self._undo = (device_id, was)

    def passkey_made(self, device_id: str) -> None:
        """A browser made its passkey (contract 0.11). If it was the setup's first ``app`` device, signed only turns on
        now, as it does when a first phone pairs with keys. Raises ``ApiError`` (503) when that can't be written down."""
        with self._lock:
            if self._first_app != device_id or self._signed_only:
                return
            self._signed_only = True
            self.saver.write(self._path, self._text(), takes=True)  # signed only on makes June do less: it stays on, and ``NotSaved`` says so

    def pairing_failed(self, device_id: str) -> None:
        """The device ``app_paired`` was told about wasn't saved after all: put back what was before it."""
        with self._lock:
            undo = self._undo
            if undo is None or undo[0] != device_id or self._first_app != device_id:
                return
            self._first_app, self._signed_only = undo[1]
            self._undo = None
            self._save()

    def status(self) -> dict:
        """For the gate's status: whether signed only is on, and whether approvals can still come unsigned.
        ``unsigned_setup`` is a placeholder name until contract 0.10 names the field."""
        return {"signed_only": self._signed_only, "unsigned_setup": not self._signed_only}

    def set_signed_only(self, on: bool, devices=None) -> None:
        """Turn signed only on or off. On needs an ``app`` device that signs (``409 conflict`` otherwise).
        Off is a ``policy.change``: call this only once the owner approved it."""
        if on and devices is not None and not devices.signers():
            raise ApiError(409, "conflict", "Signed only needs a device that signs. Update June on your phone first.")
        with self._lock:
            was = self._signed_only
            self._signed_only = bool(on)
            try:
                self.saver.write(self._path, self._text(), takes=bool(on))  # on makes June do less: it stays on if it can't be saved
            except NotSaved:
                if not on:
                    self._signed_only = was  # off lets more through: unchanged, rather than off now and on after a restart
                raise


# --- checking an approval -------------------------------------------------------------------------


@dataclass(frozen=True)
class Approval:
    """A first approval that passed the checks: who, with which key, and what the grant is."""

    device_id: str | None
    name: str | None
    signed_with: str  # tap, auth or none
    signature: str | None = None
    nonce: str | None = None
    grant: str = "once"
    grant_until: str | None = None
    grant_cap: str | None = None


def check(
    proposal: Proposal, body, device: dict | None, devices, *, always_signed: bool = False, passkeys=None,
) -> Approval:
    """Steps 3 and 4 of the contract's check, and the grant (step 5): raise the error that applies, or say
    who approved and how. ``device`` is the calling device's record; ``devices`` the registry.
    ``always_signed``: no device may approve this unsigned, whatever it was paired with (an outside app's sign-in).
    A browser approves with a passkey ``assertion`` instead of a signature (contract 0.11): ``passkeys`` is where to
    check it (``web.access.Passkeys``), None when this request can't name the web client's origin."""
    intent = proposal.intent
    if intent is None:  # every proposal gets one when it is made; this one predates signed approvals
        raise ApiError(409, "conflict", "This proposal can't be approved any more. Ask again.")
    if device is not None and device.get("client") == "web":
        from .web.approve import check_passkey  # late: the web package uses this module

        return check_passkey(proposal, body, device, devices, passkeys)
    if getattr(body, "assertion", None) is not None:
        raise ApiError(403, "bad_signature", "Only a browser approves with a passkey.")
    grant = body.grant or "once"
    name = (device or {}).get("device_name") or None
    device_id = (device or {}).get("id")
    if body.signature is None:
        if device is None:
            raise ApiError(403, "signature_required", "Approving needs a signature from a paired device.")
        if always_signed:
            raise ApiError(403, "signature_required", "Letting an app in needs Face ID. Update June on your phone to approve it.")
        if not device.get("let_in", True):
            raise ApiError(403, "signature_required", WAITING)
        if must_sign(device, devices, intent.kind):
            raise ApiError(403, "signature_required", _why_signed(device, devices, intent.kind))
        if grant != "once" or body.grant_until is not None or body.grant_cap is not None:
            raise ApiError(403, "signature_required", "A grant needs a signed approval.")
        return Approval(device_id, name, "none")
    if device is None or not device.get("keys"):
        raise ApiError(403, "bad_signature", "This device has no keys to check a signature with. Update June on your phone.")
    if not device.get("let_in"):
        raise ApiError(403, "signature_required", WAITING)
    if body.signed_with not in ("tap", "auth"):
        raise ApiError(403, "bad_signature", "Say which key signed: tap or auth.")
    if intent.tier == "auth" and body.signed_with != "auth":
        raise ApiError(403, "bad_signature", "This needs Face ID: sign it with the auth key.")
    signed = intents.signed_bytes(intent, body.decision, grant, body.grant_until, body.grant_cap)
    if not intents.verify(device["keys"][body.signed_with], body.signature, signed):
        raise ApiError(403, "bad_signature", "The signature doesn't match this proposal. Look at it again.")
    if problem := intents.grant_problem(intent.kind, grant, body.grant_until, body.grant_cap, clock.now()):
        raise ApiError(422, "invalid_request", problem)
    return Approval(
        device_id, name, body.signed_with, signature=body.signature, nonce=intent.nonce, grant=grant,
        grant_until=body.grant_until, grant_cap=body.grant_cap,
    )


def must_sign(device: dict, devices, kind: str) -> bool:
    """Whether this device's approval of ``kind`` must be signed."""
    if device.get("keys"):
        return True  # a device that signs always signs
    if kind in ALWAYS_SIGNED and devices.signers():
        return True
    return not devices.moving.may_approve_unsigned(device["id"])


def _why_signed(device: dict, devices, kind: str) -> str:
    if device.get("keys"):
        return "Approvals from this device are signed. Update June on your phone."
    if not devices.moving.signed_only:
        return "This needs a signed approval from a device that signs."
    return "Signed only is on, and this device can't sign approvals. Update June on your phone."


# --- letting a new device in ----------------------------------------------------------------------


def check_code(fingerprint: str) -> str:
    """The six digits a device that waits shows and its owner compares with the request: the first four bytes of its key's
    fingerprint (the SHA-256 in hex), read as a number, modulo 1,000,000, in two groups of three: ``482 913``."""
    number = int(fingerprint[:8], 16) % 1_000_000
    return f"{number // 1000:03d} {number % 1000:03d}"


def plain_name(name: object) -> str:
    """A device's name as it may stand in the words the owner reads, since until the owner approves it, it is a
    stranger's text: letters, digits, spaces, hyphens, dots and underscores, at most ``MOST_NAME`` of them. Quotes,
    brackets and anything that isn't plain text are left out."""
    kept = "".join(char for char in str(name or "") if unicodedata.category(char)[0] in "LN" or char in " -._")
    return " ".join(kept.split())[:MOST_NAME].strip()


def let_in_content(record: dict) -> str:
    keys = record.get("keys") or {}
    lines = [
        f"Device: {record['id']}",
        f"Name: {plain_name(record.get('device_name'))}",
        f"Scope: {record.get('scope') or 'app'}",
    ]
    if record.get("check_code"):
        lines.append(f"Check code: {record['check_code']}")
    if record.get("client") == "web":
        passkey = record.get("passkey") or {}
        lines.append("Client: web browser")
        lines.append(f"Passkey: {passkey.get('fingerprint') or 'none'}")
        if passkey.get("provider"):
            lines.append(f"Passkey provider: {passkey['provider']}")
    elif keys:
        lines += [f"Tap key: {intents.fingerprint(keys['tap'])}", f"Auth key: {intents.fingerprint(keys['auth'])}"]
    else:
        lines.append("Keys: none (it approves without a signature until signed only is on)")
    return "".join(f"{line}\n" for line in lines)


def _when(record: dict) -> str:
    """When a device was paired, for the owner to read: "today at 14:30" (a day further back: "Thu Dec 3 at 09:00")."""
    from .schedule import when_words  # late: schedule imports the whole server

    try:
        moment = dt.datetime.fromisoformat(str(record.get("paired_at")))
    except ValueError:
        return "just now"
    return when_words(moment, clock.now())


def ran_out(proposals, record: dict, now: dt.datetime | None = None) -> str:
    """Whether a device that waits has run out of time with no answer, and why: ``"time"`` (its hour is over) or
    ``"restart"`` (June restarted before the request was answered, which ends every waiting request), else ``""``.

    A device that waits as a whole (``held``) has one hour from pairing. One that was let in, then asked to approve things
    with keys it sent later, waits only for that: the day its request has (a device with no request on record has its day
    from when it began to wait)."""
    from .devices import is_held, wait_ends  # late: devices imports this module
    from .proposals import LIFETIME, NOT_DECIDED  # late: proposals imports this module

    now = now or clock.now()
    asked = record.get("waiting_on")
    if is_held(record):
        ends = wait_ends(record)
        if ends is not None and now >= ends:
            return "time"
        if asked and proposals.has(asked):
            found = proposals.get(asked)
            if found.status == "expired" and found.result == NOT_DECIDED:
                return "restart"
        return ""
    if record.get("scope") != "app" or record.get("let_in", True):
        return ""  # a read or tool token is not let in by anyone, and never waits for it
    if asked and proposals.has(asked):
        found = proposals.get(asked)  # a waiting one past its time becomes expired here
        if found.status == "expired":
            return "restart" if found.result == NOT_DECIDED else "time"
        return ""
    try:
        since = dt.datetime.fromisoformat(str(record.get("waiting_since") or record.get("paired_at")))
    except ValueError:
        return ""
    return "time" if now - since > LIFETIME else ""


ACCESS = {"app": "Everything", "mcp": "Tools only", "read": "Look only"}


def kind_of(record: dict) -> str:
    """What a device is, for the owner to read: June's own app, a browser, or an outside app (a tool, or a client that only looks)."""
    if record.get("client") == "web":
        return "Browser"
    return "App" if (record.get("scope") or "app") == "app" else "Outside app"


def ask_to_let_in(proposals, devices, record: dict) -> Proposal:
    """The owner's request for a device that waits: a ``device.add`` proposal (tier ``auth``) on the devices that sign.
    Approving switches the device on, and lets an ``app`` device approve; denying removes it.

    Its words are fixed. The device's name is a stranger's text until the owner approves it, so it stands only inside
    the summary, cut and with anything that isn't plain text left out, and never as a title or a detail of its own. The
    details are what the server knows itself: when it paired, how it reached June, what it is, what it may do, and the
    check code, which the owner compares with the one on the new device."""
    from .devices import proof, wait_ends  # late: devices imports this module

    name = plain_name(record.get("device_name"))
    keys = proof(record)  # its keys, or a browser's passkey fingerprint: approving holds only for these
    code = record.get("check_code") or ""
    who = f"A device named '{name}'" if name else "A device"
    check = f" Check that your new device shows {code}." if code else ""
    details = [
        ProposalDetail(id="paired", label="Paired", value=_when(record), editable=False),
        ProposalDetail(id="reached", label="Reached June by", value=record.get("reached") or "unknown", editable=False),
        ProposalDetail(id="kind", label="Kind", value=kind_of(record), editable=False),
        ProposalDetail(id="access", label="Access", value=ACCESS.get(record.get("scope") or "app", "Everything"), editable=False),
    ]
    if code:
        details.append(ProposalDetail(id="code", label="Check code", value=code, editable=False))
    ends = wait_ends(record)
    proposal = Proposal(
        id=f"prop_dev_{record['id'].removeprefix('dev_')}_{secrets.token_hex(3)}",
        kind="other",
        title=REQUEST_TITLE,
        summary=f"{who} is waiting for your OK.{check}",
        details=details,
        revision=1,
        can_undo=True,
        status="waiting",
        expires_at=ends,  # an hour from pairing: the request ends with the wait
    )
    device_id = record["id"]
    added_id = proposal.id
    devices.wait_on(device_id, added_id)  # before the request is kept, so a look in between never sees it unclaimed

    async def let_in() -> tuple[bool, str]:
        who = proposals.get(added_id).approved_by  # the device that said yes, for the gate's log
        said_yes = {
            "by": (who.name if who else "") or "", "actor": (who.device_id if who else "") or "",
            "signed_with": (who.signed_with if who else "") or "",
        }
        if not devices.let_in(device_id, keys, **said_yes):  # the keys you saw, or none: never ones added after
            return False, "That device isn't paired any more, its keys changed, or its hour ran out. It has to pair again."
        return True, "The device can be used now."

    def turn_away() -> None:
        devices.revoke_id(device_id, because="denied", by="a no on its card")  # only on your no; if its keys changed before it ran, it stays, to be asked again

    return proposals.add(
        proposal, action=let_in, on_deny=turn_away,
        # Written out again just before it runs, from the device as it is then: keys added after you approved
        # change the content, so nothing runs.
        intent=intents.parts("device.add", device_id, lambda: let_in_content(devices.by_id(device_id) or record)),
    )


def device_event(sentinel, event: str, record: dict, by: str = "") -> None:
    """A line in the gate's log for a device that waits: it paired and waits (``waiting``), the owner approved it
    (``approved``, by which device and key, or at the terminal), turned it down (``denied``) or its hour ran out
    (``expired``). Only plain facts and the device's id: never the name as sent. Never raises."""
    by = "the terminal" if by == "terminal" else by  # the other log lines name it ``terminal``; the owner reads it in words
    web = record.get("client") == "web"
    what = f"{'browser' if web else 'app'}, {record.get('scope') or 'app'}, reached June by {record.get('reached') or 'an unknown way'}"
    words = {
        "waiting": f"paired and is waiting for approval ({what})",
        "approved": f"approved ({what})",
        "denied": f"turned down and removed ({what})",
        "expired": f"not approved within an hour, and removed ({what})",
    }
    sentinel.record("device.add", record["id"], event, by=by or None, detail=words.get(event, event))


def keys_from(body) -> dict | None:
    """The keys in a pairing or ``PUT /devices/keys`` body, checked: two different P-256 points. 422 if not."""
    if body is None:
        return None
    keys = body.model_dump(include={"tap", "auth"})  # a dict: the gate test reads a `.tap` as the browser's tap
    try:
        intents.public_key(keys["tap"])
        intents.public_key(keys["auth"])
    except ValueError:
        raise ApiError(422, "invalid_request", "keys: each is a P-256 public key, uncompressed, in base64url") from None
    if keys["tap"] == keys["auth"]:
        raise ApiError(422, "invalid_request", "keys: tap and auth are two different keys")
    return keys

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

# What a device that waits to be let in is told (and what its owner reads). A request nobody answers ends the device.
WAITING = "Waiting for approval on your other phone."
NOT_APPROVED = "This device wasn't approved. Pair again."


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


def let_in_content(record: dict) -> str:
    keys = record.get("keys") or {}
    lines = [
        f"Device: {record['id']}",
        f"Name: {record.get('device_name') or ''}",
        f"Scope: {record.get('scope') or 'app'}",
    ]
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
    """Whether the request of a device that waits to be let in has run out with no answer, and why: ``"time"`` (it was
    not answered in its day) or ``"restart"`` (June restarted before it was, which ends every waiting request), else ``""``.

    The request that counts is the one the device waits on now: asking again with new keys replaces it. A device with
    no request on record (it was never asked about, or the request is gone) has its day from when it began to wait."""
    from .proposals import LIFETIME, NOT_DECIDED  # late: proposals imports this module

    if record.get("scope") != "app" or record.get("let_in", True):
        return ""  # a read or tool token is not let in by anyone, and never waits for it
    asked = record.get("waiting_on")
    if asked and proposals.has(asked):
        found = proposals.get(asked)  # a waiting one past its time becomes expired here
        if found.status == "expired":
            return "restart" if found.result == NOT_DECIDED else "time"
        return ""
    try:
        since = dt.datetime.fromisoformat(str(record.get("waiting_since") or record.get("paired_at")))
    except ValueError:
        return ""
    return "time" if (now or clock.now()) - since > LIFETIME else ""


def ask_to_let_in(proposals, devices, record: dict) -> Proposal:
    """A ``device.add`` proposal (tier ``auth``) on the devices that sign. Approving lets the new device approve;
    denying unpairs it."""
    from .devices import proof  # late: devices imports this module

    name = record.get("device_name") or "A new device"
    keys = proof(record)  # its keys, or a browser's passkey fingerprint: letting it in holds only for these
    if record.get("client") == "web":
        short = ((record.get("passkey") or {}).get("fingerprint") or "")[:8]
    else:
        short = intents.fingerprint(keys["auth"])[:8] if keys else ""
    check = f" Check its key ends in {short} on that device." if short else ""
    proposal = Proposal(
        id=f"prop_dev_{record['id'].removeprefix('dev_')}_{secrets.token_hex(3)}",
        kind="other",
        title=f"Let {name} approve",
        summary=f"{name} was paired {_when(record)} and is waiting for your OK. Approve lets it approve things for you. Deny removes it.{check}",
        details=[ProposalDetail(id="device", label="Device", value=name, editable=False)]
        + ([ProposalDetail(id="key", label="Key", value=short, editable=False)] if short else []),
        revision=1,
        can_undo=True,
        status="waiting",
    )
    device_id = record["id"]

    async def let_in() -> tuple[bool, str]:
        who = proposals.get(added.id).approved_by  # the device that said yes, for the gate's log
        said_yes = {"by": (who.name if who else "") or "", "actor": (who.device_id if who else "") or ""}
        if not devices.let_in(device_id, keys, **said_yes):  # the keys you saw, or none: never ones added after
            return False, f"{name} isn't paired any more, or its keys changed. Ask again."
        return True, f"{name} can approve now."

    def turn_away() -> None:
        devices.revoke_id(device_id, by="a no on its card")  # only on your no; if its keys changed before it ran, it stays, to be asked again

    added = proposals.add(
        proposal, action=let_in, on_deny=turn_away,
        # Written out again just before it runs, from the device as it is then: keys added after you approved
        # change the content, so nothing runs.
        intent=intents.parts("device.add", device_id, lambda: let_in_content(devices.by_id(device_id) or record)),
    )
    devices.wait_on(device_id, added.id)
    return added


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

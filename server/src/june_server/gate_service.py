"""Pausing and resuming June from the app (contract 0.10, The gate): ``POST /gate/pause`` and ``POST /gate/resume``.

**Pause** takes power away, so any ``app`` device may do it, with no signature. It records who paused as a kind of actor (a
device and its id), not only a name: what the app shows as ``by`` follows that kind, so a phone called "June" is a phone.
A gate that is already paused, by anyone, is left as it is.

**Resume** gives power back, so it waits for the owner's key. It is a ``policy.change`` at tier ``auth`` whose content is
the pause it would lift: who paused, since when and why, read again each time it is asked for. A pause made later changes
what the key signed for, so an approval made for one pause can never lift another. It is checked again when it runs: if
the gate stopped herself in the meantime (``problem``), the pause stays and the owner is told why. Only the approval lifts
the pause. One request waits at a time, and a second tap gets the same one.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
from collections.abc import Callable

from . import intents
from .errors import ApiError
from .gate_view import GateView
from .models import Model, Proposal, ProposalDetail, dump
from .sentinel import Sentinel


class Resumed(Model):
    """``{ "gate": Gate, "proposal": Proposal? }`` in the contract: the gate, still paused, and what waits for the key."""

    gate: GateView
    proposal: Proposal | None = None


class GateService:
    """The gate's two writes, for one server. Made once, with the server."""

    def __init__(self, sentinel: Sentinel, proposals, view: Callable[[], GateView], tell: Callable[[dict], None] | None = None) -> None:
        self.sentinel = sentinel
        self.proposals = proposals
        self.view = view
        self.tell = tell  # told the gate as ``GET /gate`` shows it, when it changes (the stream's ``gate`` event)
        self._lock = threading.RLock()
        self._pending: tuple[str, str] | None = None  # the waiting request's id, and the pause (its ``since``) it was made for

    def changed(self) -> None:
        """What the gate shows changed: say so, with the gate as it is now. The Sentinel calls it, so a pause or a resume made
        anywhere in this process (a route, an approval) is told from the one place that makes it. Never raises."""
        if self.tell is not None:
            try:
                self.tell(dump(self.view()))
            except Exception:  # noqa: BLE001 - telling is a bonus: the change has happened whether or not it is told
                pass

    # --- pause ------------------------------------------------------------------------------------------------

    def pause(self, why: str, by: str, device: str) -> GateView:
        """Pause June. Already paused (by anyone, the gate herself included): nothing changes, there is no second line in the
        log and ``since`` stays. ``NotSaved`` (a 503 in words) when the pause couldn't be written yet: it holds all the same."""
        with self._lock:
            if not self.sentinel.paused:
                self.sentinel.pause(why, by=by, kind="device", device=device)
            return self.view()

    # --- resume -----------------------------------------------------------------------------------------------

    def resume(self) -> Resumed:
        """Ask to lift the pause. Not paused: the gate as it is, and nothing to approve. A gate that stopped herself (``problem``)
        is ``409``, with no request: nothing the owner approves would make her able to act."""
        with self._lock:
            now = self.view()
            if not now.paused:
                return Resumed(gate=now)
            if now.problem:
                raise ApiError(409, "conflict", f"June can't act again yet ({now.problem}).")
            return Resumed(gate=now, proposal=self._wait_on(now))

    def _content(self) -> str:
        """What the key signs: the pause it would lift, as JSON, read as it is when it is asked for. A new pause, or the pause
        lifted another way, changes it, and then the approval made for the old one does not run."""
        now = self.view()
        shown = {
            "policy": "gate", "change": "resume", "paused": now.paused, "since": now.since.isoformat() if now.since else "",
            "by": now.by or "", "why": now.why or "",
        }
        return json.dumps(shown, sort_keys=True, ensure_ascii=False, indent=1) + "\n"

    def _wait_on(self, now: GateView) -> Proposal:
        since = now.since.isoformat() if now.since else ""
        if self._pending is not None:
            old_id, old_since = self._pending
            try:
                old = self.proposals.get(old_id)
            except ApiError:
                old = None
            if old is not None and old.status == "waiting":
                if old_since == since:
                    return old  # a second tap on the same pause: the same request
                self.proposals.expire(old_id)  # it was made for a pause that is over
            self._pending = None
        proposal = self._propose(now, since)
        self._pending = (proposal.id, since)
        return proposal

    def _propose(self, now: GateView, since: str) -> Proposal:
        from .brain_watch import said  # late: it imports the server's state

        when = f" since {said(now.since)}" if now.since else ""
        details = [
            ProposalDetail(id="paused_by", label="Paused by", value=now.by or "unknown", editable=False),
            ProposalDetail(id="paused_since", label="Since", value=said(now.since) if now.since else "unknown", editable=False),
            ProposalDetail(id="paused_why", label="Why", value=now.why or "No reason was given", editable=False),
        ]
        proposal = Proposal(
            id=f"prop_gate_{secrets.token_hex(5)}",
            kind="other",
            title="Let June act again",
            summary=f"June has been paused{when}.",
            details=details,
            revision=1,
            can_undo=False,
            status="waiting",
        )

        async def approved() -> tuple[bool, str]:
            return await asyncio.to_thread(self._approved, proposal.id, since)

        return self.proposals.add(
            proposal, action=approved, intent=intents.parts("policy.change", "gate", self._content, at_least="auth"),
        )

    def _approver(self, proposal_id: str) -> tuple[str, str]:
        """The name and the id of the device that approved it, for the log."""
        try:
            who = self.proposals.get(proposal_id).approved_by
        except ApiError:
            return "app", ""
        return (who.name if who and who.name else "app"), (who.device_id if who and who.device_id else "")

    def _approved(self, proposal_id: str, since: str) -> tuple[bool, str]:
        """The owner approved with the key: lift the pause it was made for, unless something changed since."""
        by, device = self._approver(proposal_id)
        with self._lock:
            if self._pending is not None and self._pending[0] == proposal_id:
                self._pending = None
            now = self.view()
            if not now.paused:
                return True, "June was already acting."
            if (now.since.isoformat() if now.since else "") != since:
                return False, "June was paused again after you were asked. Ask again if you want her to act."
            if now.problem:  # it appeared after the question was made: the pause stays, and the words say why
                return False, f"June can't act again yet ({now.problem}), so she is still paused."
            try:
                self.sentinel.resume(by=by, device=device)
            except ValueError as problem:  # the policy file can't be read: nothing was changed
                return False, str(problem)
            return True, "June acts again."

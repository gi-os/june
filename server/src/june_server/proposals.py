"""Proposals and drafts.

A proposal is anything that spends money, sends something as you, books
something, or cannot be undone. The server never does it before you approve.

In this skeleton "doing it" is pretend: after an approval the proposal waits a
moment and then says it is done. Nothing is ordered, booked, sent or paid.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from . import clock
from .errors import ApiError, not_found
from .models import Draft, DraftPatch, Proposal, ProposalDetail, ProposalEdit

DECIDED_AS = {"approve": ("approved", "done", "failed"), "deny": ("denied",)}


class Proposals:
    def __init__(self, delay: float, on_change: Callable[[Proposal], None] | None = None) -> None:
        self._delay = delay
        self._on_change = on_change
        self._items: dict[str, Proposal] = {}
        self._outcomes: dict[str, str] = {}
        self._jobs: set[asyncio.Task] = set()

    def add(self, proposal: Proposal, outcome: str = "Done") -> Proposal:
        self._items[proposal.id] = proposal
        self._outcomes[proposal.id] = outcome
        return proposal

    def _changed(self, proposal: Proposal) -> None:
        if self._on_change:
            self._on_change(proposal)

    def get(self, proposal_id: str) -> Proposal:
        proposal = self._items.get(proposal_id)
        if proposal is None:
            raise not_found("Proposal")
        if proposal.status == "waiting" and proposal.expires_at and proposal.expires_at < clock.now():
            proposal.status = "expired"
            self._changed(proposal)
        return proposal

    def all(self, status: str | None = None) -> list[Proposal]:
        found = [self.get(proposal_id) for proposal_id in list(self._items)]
        return [proposal for proposal in found if status is None or proposal.status == status]

    def expire(self, proposal_id: str) -> None:
        """Withdraw a proposal that is still waiting. It will never run."""
        proposal = self._items.get(proposal_id)
        if proposal is not None and proposal.status == "waiting":
            proposal.status = "expired"
            self._changed(proposal)

    def decide(self, proposal_id: str, decision: str, edits: list[ProposalEdit] | None) -> Proposal:
        """Record your answer. It is taken once; an approval then runs once.

        The answer comes back at once, with status ``approved``; ``done`` (or
        ``failed``) follows when the thing has been done.
        """
        proposal = self.get(proposal_id)
        if proposal.status != "waiting":
            if proposal.status in DECIDED_AS[decision] and not edits:
                return proposal  # the same answer again changes nothing and runs nothing
            raise ApiError(409, "conflict", f"This proposal is already {proposal.status}")
        details = {detail.label: detail for detail in proposal.details}
        for edit in edits or []:
            if edit.label not in details:
                raise ApiError(422, "invalid_request", f"edits: this proposal has no detail called {edit.label}")
        for edit in edits or []:
            details[edit.label].value = edit.value
        if decision == "deny":
            proposal.status = "denied"
            self._changed(proposal)
            return proposal
        proposal.status = "approved"
        self._changed(proposal)
        job = asyncio.create_task(self._do(proposal))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return proposal

    async def _do(self, proposal: Proposal) -> None:
        # Where a real connector will go. For now: wait, then say it is done.
        await asyncio.sleep(self._delay * 4)
        proposal.status = "done"
        proposal.result = self._outcomes.get(proposal.id, "Done")
        self._changed(proposal)

    async def stop(self) -> None:
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)
        self._jobs.clear()


class Drafts:
    def __init__(self, drafts: list[Draft], proposals: Proposals) -> None:
        self._items = {draft.id: draft for draft in drafts}
        self._proposals = proposals
        self._sending: dict[str, str] = {}  # draft id -> the proposal to send it
        self._count = 0

    def link(self, draft_id: str, proposal_id: str) -> None:
        """Say that this proposal, already made, is the sending of this draft."""
        self._sending[draft_id] = proposal_id

    def get(self, draft_id: str) -> Draft:
        draft = self._items.get(draft_id)
        if draft is None:
            raise not_found("Draft")
        return draft

    def patch(self, draft_id: str, patch: DraftPatch) -> Draft:
        draft = self.get(draft_id)
        if patch.text is not None:
            draft.text = patch.text
        if patch.subject is not None:
            draft.subject = patch.subject or None
        if patch.to is not None:
            draft.to = patch.to or None
        draft.updated_at = clock.now()
        # A proposal to send the old words must not send the new ones unseen.
        waiting = self._sending.pop(draft_id, None)
        if waiting:
            self._proposals.expire(waiting)
        return draft

    def send(self, draft_id: str) -> Proposal:
        """Sending as you always needs approval, so this only proposes it."""
        draft = self.get(draft_id)
        if not draft.text.strip():
            raise ApiError(422, "invalid_request", "The draft is empty")
        waiting = self._sending.get(draft_id)
        if waiting and self._proposals.get(waiting).status == "waiting":
            return self._proposals.get(waiting)
        self._count += 1
        to = ", ".join(draft.to or [])
        kind = draft.kind if draft.kind in ("email", "message") else "other"
        details = [ProposalDetail(label="To", value=to)] if to else []
        if draft.subject:
            details.append(ProposalDetail(label="Subject", value=draft.subject))
        proposal = self._proposals.add(
            Proposal(
                id=f"prop_send_{self._count:04d}",
                kind=kind,
                title=f"Send your {draft.kind} to {to}" if to else f"Send your {draft.kind}",
                summary=draft.text if len(draft.text) <= 120 else draft.text[:117] + "...",
                details=details,
                can_undo=False,
                status="waiting",
            ),
            outcome="Sent",
        )
        self._sending[draft_id] = proposal.id
        return proposal

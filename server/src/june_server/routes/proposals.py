"""Actions: proposals you approve or deny, and the drafts June writes for you."""

from fastapi import APIRouter, Depends

from ..deps import OUT, get_state
from ..models import Draft, DraftPatch, Proposal, ProposalDecision, ProposalStatus
from ..state import State

router = APIRouter(tags=["Actions and drafts"])


@router.get("/proposals", response_model=list[Proposal], **OUT)
async def proposals(status: ProposalStatus | None = None, state: State = Depends(get_state)) -> list[Proposal]:
    return state.proposals.all(status)


@router.get("/proposals/{proposal_id}", response_model=Proposal, **OUT)
async def proposal(proposal_id: str, state: State = Depends(get_state)) -> Proposal:
    return state.proposals.get(proposal_id)


@router.post("/proposals/{proposal_id}", response_model=Proposal, **OUT)
async def decide(proposal_id: str, body: ProposalDecision, state: State = Depends(get_state)) -> Proposal:
    decided = state.proposals.decide(proposal_id, body.decision, body.edits)
    state.signals["approvals"] += 1
    state.signals["edits"] += len(body.edits or [])
    return decided


@router.get("/drafts/{draft_id}", response_model=Draft, **OUT)
async def draft(draft_id: str, state: State = Depends(get_state)) -> Draft:
    return state.drafts.get(draft_id)


@router.patch("/drafts/{draft_id}", response_model=Draft, **OUT)
async def edit_draft(draft_id: str, patch: DraftPatch, state: State = Depends(get_state)) -> Draft:
    edited = state.drafts.patch(draft_id, patch)
    state.signals["edits"] += 1
    return edited


@router.post("/drafts/{draft_id}/send", response_model=Proposal, **OUT)
async def send_draft(draft_id: str, state: State = Depends(get_state)) -> Proposal:
    return state.drafts.send(draft_id)

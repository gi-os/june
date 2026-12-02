"""Actions: proposals you approve or deny, and the drafts June writes for you."""

import ipaddress
from decimal import Decimal

from fastapi import APIRouter, Depends, Request

from ..deps import OUT, bearer_token, get_state
from ..errors import ApiError
from ..models import Draft, DraftPatch, Proposal, ProposalDecision, ProposalEdits, ProposalStatus
from ..proposals import Approver
from ..state import State

router = APIRouter(tags=["Actions and drafts"])

# Addresses Tailscale gives out. Traffic between them is encrypted.
TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def came_privately(request: Request) -> bool:
    """True if nobody on the network in between could have read or forged this request:
    it used https, came from this machine, or came over Tailscale."""
    if request.url.scheme in ("https", "wss"):
        return True
    try:
        address = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return False
    return address.is_loopback or any(address in network for network in TAILSCALE)


def may_spend(request: Request, state: State, proposal: Proposal) -> None:
    """Approving a cost is the one thing plain http on the home network is not good enough for."""
    if not came_privately(request):
        raise ApiError(403, "forbidden", "Approving a cost needs Tailscale or https")
    cap = state.settings.actions.daily_spending_cap
    if cap and state.proposals.spent_today() + Decimal(proposal.cost.amount) > Decimal(cap):
        raise ApiError(403, "forbidden", f"That would go past today's spending cap of {cap}")


def approver(request: Request) -> Approver | None:
    """The paired device that is calling, as far as the server knows it.

    The name comes from ``Devices.name_of(token)``. The id comes from ``Devices.id_of(token)`` if the server has one;
    otherwise from ``Devices.listing()`` (where devices have ids), when exactly one device has that name. If neither
    can say, the id is left out.
    """
    token = bearer_token(request.headers.get("authorization"))
    devices = getattr(request.app.state, "devices", None)
    if not token or devices is None:
        return None
    name = devices.name_of(token) or None
    device_id = None
    if hasattr(devices, "id_of"):
        device_id = devices.id_of(token)
    elif name and hasattr(devices, "listing"):
        # Apps that signed in over MCP name themselves, and never approve anything: only paired devices count.
        paired = [device for device in devices.listing() if device.get("via") != "sign_in"]
        same = [device["id"] for device in paired if device.get("device_name") == name and device.get("id")]
        device_id = same[0] if len(same) == 1 else None
    return Approver(device_id=device_id, name=name) if device_id or name else None


@router.get("/proposals", response_model=list[Proposal], **OUT)
async def proposals(status: ProposalStatus | None = None, state: State = Depends(get_state)) -> list[Proposal]:
    return state.proposals.all(status)


@router.get("/proposals/{proposal_id}", response_model=Proposal, **OUT)
async def proposal(proposal_id: str, state: State = Depends(get_state)) -> Proposal:
    return state.proposals.get(proposal_id)


@router.patch("/proposals/{proposal_id}", response_model=Proposal, **OUT)
async def edit(proposal_id: str, body: ProposalEdits, state: State = Depends(get_state)) -> Proposal:
    edited = state.proposals.edit(proposal_id, body.edits)
    state.signals["edits"] += 1
    return edited


@router.post("/proposals/{proposal_id}", response_model=Proposal, **OUT)
async def decide(proposal_id: str, body: ProposalDecision, request: Request, state: State = Depends(get_state)) -> Proposal:
    waiting = state.proposals.get(proposal_id)
    if body.decision == "approve" and waiting.status == "waiting" and waiting.cost:
        may_spend(request, state, waiting)
    decided = state.proposals.decide(proposal_id, body.decision, body.revision, by=approver(request))
    state.signals["approvals"] += 1
    return decided


@router.get("/drafts/{draft_id}", response_model=Draft, **OUT)
async def draft(draft_id: str, state: State = Depends(get_state)) -> Draft:
    return state.styled_draft(state.drafts.open(draft_id))  # looking at it keeps it


@router.patch("/drafts/{draft_id}", response_model=Draft, **OUT)
async def edit_draft(draft_id: str, patch: DraftPatch, state: State = Depends(get_state)) -> Draft:
    edited = state.drafts.patch(draft_id, patch)
    state.signals["edits"] += 1
    return state.styled_draft(edited)


@router.post("/drafts/{draft_id}/send", response_model=Proposal, **OUT)
async def send_draft(draft_id: str, state: State = Depends(get_state)) -> Proposal:
    return state.drafts.send(draft_id)

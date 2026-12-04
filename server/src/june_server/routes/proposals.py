"""Actions: proposals you approve or deny, and the drafts June writes for you."""

import datetime as dt
import ipaddress
import logging
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from .. import intents, signing
from ..deps import OUT, bearer_token, calling_device, get_state
from ..errors import ApiError
from ..models import Draft, DraftPatch, Money, Proposal, ProposalDecision, ProposalEdits, ProposalStatus
from ..proposals import Approver
from ..signing import Approval
from ..state import State
from ..web import access as web

log = logging.getLogger("june.approvals")

router = APIRouter(tags=["Actions and drafts"])

# Addresses Tailscale gives out. Traffic between them is encrypted.
HOME = "june_home"  # ``home_listener.HOME``: the scope mark of the home Wi-Fi listener
TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def came_privately(request: Request) -> bool:
    """True if nobody on the network in between could have read or forged this request:
    it used https, came from this machine, or came over Tailscale. The home Wi-Fi listener (the server's own key, which
    the phone pins) counts from which listener took it, never from a header."""
    if (getattr(request, "scope", None) or {}).get(HOME):  # a stand-in request in a test may have no scope
        return True
    if request.url.scheme in ("https", "wss"):
        return True
    try:
        address = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return False
    return address.is_loopback or any(address in network for network in TAILSCALE)


def sentinel_of(request: Request, state: State):
    """The one Sentinel: its policy file's caps and pause count, not only the config's."""
    return getattr(request.app.state, "sentinel", None) or state.gate.sentinel


def may_spend(request: Request, state: State, proposal: Proposal) -> None:
    """The spending caps, as the Sentinel has them (its policy file's, or else the config's): ``403 over_limit``."""
    if not proposal.cost:
        return
    try:
        amount = Decimal(proposal.cost.amount)
    except InvalidOperation:
        raise ApiError(403, "over_limit", "That cost is not a valid amount") from None
    caps = sentinel_of(request, state).summary()
    per_purchase, per_day = caps.get("per_purchase_cap"), caps.get("daily_spending_cap")
    if per_purchase is not None and amount > Decimal(per_purchase):
        raise ApiError(403, "over_limit", f"That is more than the {per_purchase} limit for one purchase")
    spent = max(Decimal(caps.get("spent_today") or 0), state.proposals.spent_today())
    if per_day is not None and spent + amount > Decimal(per_day):
        raise ApiError(403, "over_limit", f"That would go past today's spending cap of {per_day}")


def first_check(request: Request, decision: str) -> dict | None:
    """Check 1 of an approval: it came over Tailscale, https or this machine, from an ``app`` device.
    Denying needs neither. Returns the calling device."""
    device = calling_device(request)
    if decision != "approve":
        return device
    if not came_privately(request):
        raise ApiError(403, "forbidden", "Approving needs Tailscale, https or this machine")
    if device is not None and device.get("scope") != "app":
        raise ApiError(403, "wrong_scope", "Only a phone or tablet paired as an app can approve")
    return device


def vetting(request: Request, state: State, body, device: dict | None):
    """Checks 2 to 5 for a first approval, run by ``Proposals.decide`` once revision and expiry passed:
    the pause, the signature, the grant and the caps."""
    devices = request.app.state.devices

    def vet(proposal: Proposal) -> Approval:
        kind = proposal.intent.kind if proposal.intent else ""
        if kind not in intents.WHILE_PAUSED and sentinel_of(request, state).paused:
            raise ApiError(409, "paused", "June is paused. Resume her first.")
        approval = signing.check(
            proposal, body, device, devices, always_signed=state.proposals.always_signed(proposal.id),
            passkeys=web.passkeys_for(request),
        )
        if kind in intents.MONEY and approval.grant != "once" and sentinel_of(request, state).just_do_it() is None:
            # Autonomy: grants may spend only up to the daily Just do it limit. With none set, a money grant is refused.
            raise ApiError(422, "invalid_request", "grant: a grant for money needs a daily Just do it limit. Set one in Autonomy first.")
        may_spend(request, state, proposal)
        return approval

    return vet


def grant_maker(state: State, task_id: str | None = None):
    """After a signed approval with a grant: the grant, in the grants store when the server has one."""

    def make(proposal: Proposal, approval: Approval) -> None:
        grants = getattr(state, "grants", None)
        if grants is None or approval.grant == "once" or proposal.intent is None:
            return
        intent = proposal.intent
        until = dt.datetime.fromisoformat(approval.grant_until) if approval.grant_until else None
        cap = Money(amount=approval.grant_cap, currency=intent.currency or "USD") if approval.grant_cap else None
        grants.add(
            kind=intent.kind, target=intent.target, mode=approval.grant, cap=cap, until=until, task_id=task_id, trigger=intent.trigger or "you", source=intent.source,
            approved_by=proposal.approved_by, proposal_id=proposal.id, made_by="device",
        )

    return make


def approver(request: Request) -> Approver | None:
    """The paired device that is calling, as far as the server knows it.

    The name comes from ``Devices.name_of(token)``. The id comes from ``Devices.id_of(token)`` if the server has one;
    otherwise from ``Devices.listing()`` (where devices have ids), when exactly one device has that name. If neither
    can say, the id is left out.
    """
    token = bearer_token(request.headers.get("authorization"))
    devices = getattr(request.app.state, "devices", None)
    if not token and devices is not None and (browser := web.web_device(request)) is not None:
        return Approver(device_id=browser["id"], name=browser.get("device_name") or None)  # a browser: no token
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


@router.get("/proposals/{proposal_id}/content", response_class=PlainTextResponse)
async def content(proposal_id: str, state: State = Depends(get_state)) -> PlainTextResponse:
    """What ``intent.digest`` covers: its SHA-256 is the digest, byte for byte."""
    return PlainTextResponse(state.proposals.content(proposal_id).encode("utf-8"), media_type="text/plain; charset=utf-8")


# An app's file is its maker's text: shown as text only, never run or rendered by a browser that opens it.
FILE_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "no-store"}


@router.get("/proposals/{proposal_id}/files")
async def package_files(proposal_id: str, state: State = Depends(get_state)) -> list[dict]:
    """The files of the package an install or update card pins (``[PackageFile]``); an update marks each ``change``."""
    state.proposals.get(proposal_id)  # an unknown proposal is a 404
    return state.packages.files(proposal_id)


@router.get("/proposals/{proposal_id}/files/{file_path:path}", response_class=PlainTextResponse)
async def package_file(proposal_id: str, file_path: str, old: bool = False, state: State = Depends(get_state)) -> PlainTextResponse:
    """One of those files, from the copy the card pins (``old=true``: the installed version's, for an update)."""
    state.proposals.get(proposal_id)
    data = state.packages.file(proposal_id, file_path, old=old)
    return PlainTextResponse(data, media_type="text/plain; charset=utf-8", headers=FILE_HEADERS)


@router.post("/proposals/{proposal_id}", response_model=Proposal, **OUT)
async def decide(proposal_id: str, body: ProposalDecision, request: Request, state: State = Depends(get_state)) -> Proposal:
    device = first_check(request, body.decision)
    decided = state.proposals.decide(
        proposal_id, body.decision, body.revision, by=approver(request),
        vet=vetting(request, state, body, device), on_approved=grant_maker(state, state.proposals.task_of(proposal_id)),
    )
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

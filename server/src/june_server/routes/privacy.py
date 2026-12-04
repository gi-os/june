"""Privacy: what may go to a cloud agent, and your answer when June asks.

A change that only keeps more at home applies at once. One that lets more through is a ``policy.change`` the owner approves
with the key (contract 0.10): the logic is in ``privacy_service.py``."""

from fastapi import APIRouter, Depends, Request, Response

from ..deps import OUT, get_state
from ..models import ConsentBody, Privacy, PrivacyPatch
from ..privacy_service import PrivacyService
from ..state import State
from .proposals import approver, sentinel_of

router = APIRouter(tags=["Privacy"])


def service(request: Request, state: State = Depends(get_state)) -> PrivacyService:
    """One service for the server, made the first time it is asked for (it keeps the request a looser change waits on)."""
    found = getattr(request.app.state, "privacy_service", None)
    if found is None:
        found = request.app.state.privacy_service = PrivacyService(state.privacy, state.proposals, sentinel_of(request, state))
    return found


def caller(request: Request) -> dict[str, str]:
    """The device that is asking, for the gate's log: its name, and its id when it has one."""
    who = approver(request)
    return {"by": who.name if who and who.name else "app", "device": who.device_id if who and who.device_id else ""}


@router.get("/settings/privacy", response_model=Privacy, **OUT)
def privacy(state: State = Depends(get_state)) -> Privacy:
    return state.privacy.settings


@router.patch("/settings/privacy", response_model=Privacy, **OUT)
def change_privacy(patch: PrivacyPatch, request: Request, found: PrivacyService = Depends(service)) -> Privacy:
    """What only keeps more at home applies at once. What lets more through waits for your key, in ``proposal``."""
    return found.patch(patch, **caller(request))


@router.post("/consents/{consent_id}", status_code=204, response_class=Response)
async def consent(consent_id: str, body: ConsentBody, found: PrivacyService = Depends(service)) -> None:
    """Your answer, for this once. "Don't ask again" lets more through for good, so it waits for your key too."""
    found.answer(consent_id, body.allow, body.remember)


@router.delete("/consents/{consent_id}", status_code=204, response_class=Response)
def take_back(consent_id: str, state: State = Depends(get_state)) -> None:
    """Take back a remembered "don't ask again"."""
    state.privacy.forget_remembered(consent_id)

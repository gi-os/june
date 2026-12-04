"""Privacy: what may go to a cloud agent, and your answer when June asks."""

from fastapi import APIRouter, Depends, Response

from ..deps import OUT, get_state
from ..models import ConsentBody, Privacy, PrivacyPatch
from ..state import State

router = APIRouter(tags=["Privacy"])


@router.get("/settings/privacy", response_model=Privacy, **OUT)
def privacy(state: State = Depends(get_state)) -> Privacy:
    return state.privacy.settings


@router.patch("/settings/privacy", response_model=Privacy, **OUT)
def change_privacy(patch: PrivacyPatch, state: State = Depends(get_state)) -> Privacy:
    return state.change_privacy(patch)  # taking meetings out comes back as a proposal (Face ID) in ``proposal``


@router.post("/consents/{consent_id}", status_code=204, response_class=Response)
async def consent(consent_id: str, body: ConsentBody, state: State = Depends(get_state)) -> None:
    state.privacy.answer(consent_id, body.allow, body.remember)


@router.delete("/consents/{consent_id}", status_code=204, response_class=Response)
def take_back(consent_id: str, state: State = Depends(get_state)) -> None:
    """Take back a remembered "don't ask again"."""
    state.privacy.forget_remembered(consent_id)

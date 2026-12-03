"""An email draft in your own Drafts folder (contract 0.11, "Your Drafts folder"). The logic is ``State.save_to_mail``."""

from fastapi import APIRouter, Depends

from ..deps import OUT, get_state
from ..models import Draft
from ..state import State

# Served now, and left out of the OpenAPI schema until contract 0.11 is on main and lists them (tests/test_contract_doc.py
# checks the schema against docs/api.md). Then drop ``include_in_schema``.
router = APIRouter(tags=["Actions and drafts"], include_in_schema=False)


@router.post("/drafts/{draft_id}/save", response_model=Draft, **OUT)
async def save_draft(draft_id: str, state: State = Depends(get_state)) -> Draft:
    """Put the draft in the Drafts folder of the mail account (the main one). Your own tap is the approval. Saving again
    replaces the copy if it is still there. Other kinds are ``422``."""
    draft, _ = await state.save_to_mail(draft_id, owner=True)
    return state.styled_draft(draft)


@router.delete("/drafts/{draft_id}/save", response_model=Draft, **OUT)
async def remove_copy_draft(draft_id: str, state: State = Depends(get_state)) -> Draft:
    """Undo: take the copy out of the Drafts folder, if it is still there."""
    draft, _ = await state.save_to_mail(draft_id, owner=True, undo=True)
    return state.styled_draft(draft)

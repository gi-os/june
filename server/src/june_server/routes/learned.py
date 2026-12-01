"""Learned: what June changed overnight."""

from fastapi import APIRouter, Depends, Query, Response

from ..deps import OUT, get_state
from ..models import Night
from ..state import State

router = APIRouter(tags=["Learned"])


@router.get("/learned/nights", response_model=list[Night], **OUT)
def nights(
    limit: int = Query(7, ge=1, le=60),
    state: State = Depends(get_state),
) -> list[Night]:
    return state.recent_nights(limit)


@router.post("/learned/changes/{change_id}/undo", status_code=204, response_class=Response)
def undo(change_id: str, state: State = Depends(get_state)) -> None:
    state.undo(change_id)

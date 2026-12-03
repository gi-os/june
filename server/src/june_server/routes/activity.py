"""What June did: every change she made, and Undo."""

from fastapi import APIRouter, Depends, Query

from ..activity import Activity, ActivityPage, UndoBody
from ..deps import OUT, get_state
from ..state import State

router = APIRouter(tags=["What June did"])


@router.get("/activity", response_model=ActivityPage, **OUT)
async def activity(
    before: str | None = None, limit: int = Query(50, ge=1, le=200), state: State = Depends(get_state)
) -> ActivityPage:
    return state.activity.page(before, limit)


@router.post("/activity/{activity_id}/undo", response_model=Activity, **OUT)
async def undo(activity_id: str, body: UndoBody | None = None, state: State = Depends(get_state)) -> Activity:
    return await state.activity.undo(activity_id)

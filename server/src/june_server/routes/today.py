"""Today: the morning brief and thumbs up or down."""

from fastapi import APIRouter, Depends, Response

from .. import sample
from ..deps import OUT, get_state
from ..models import FeedbackBody, Today
from ..state import State

router = APIRouter(tags=["Today"])


@router.get("/today", response_model=Today, **OUT)
def today() -> Today:
    return sample.today()


@router.post("/feedback", status_code=204, response_class=Response)
def feedback(body: FeedbackBody, state: State = Depends(get_state)) -> None:
    state.rate(body.target_type, body.target_id, body.rating)

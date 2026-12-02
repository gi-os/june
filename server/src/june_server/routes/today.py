"""Today: the morning brief, live cards, and thumbs up or down."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse

from .. import clock, sample, sse

from ..deps import OUT, SSE, get_state
from ..models import Card, FeedbackBody, Today, dump
from ..state import State

router = APIRouter(tags=["Today"])

@router.get("/today", response_model=Today, **OUT)
def today(state: State = Depends(get_state)) -> Today:
    if state.real:
        return state.life.today()
    moment = clock.now()
    return Today(
        date=moment.date(),
        greeting=sample.greeting(moment),
        summary=sample.SUMMARY,
        cards=list(state.today.cards.values()),
    )

@router.get("/today/stream", response_class=StreamingResponse, responses=SSE)
async def today_stream(state: State = Depends(get_state)) -> StreamingResponse:
    async def stream() -> AsyncIterator[str]:
        if state.real:
            # Today on a real server comes from your own data, as GET /today has it; the
            # stream's first state must match it, or the app would clear those cards.
            for card in state.life.today().cards:
                yield sse.event("card", dump(card))
        async for item in state.today.follow():
            yield sse.KEEP_ALIVE if item is None else sse.event(*item)

    return sse.response(stream())

@router.post("/cards/{card_id}/actions/{action_id}", response_model=Card, **OUT)
async def card_action(card_id: str, action_id: str, state: State = Depends(get_state)) -> Card:
    return state.today.press(card_id, action_id)

@router.post("/feedback", status_code=204, response_class=Response)
def feedback(body: FeedbackBody, state: State = Depends(get_state)) -> None:
    state.rate(body.target_type, body.target_id, body.rating)

"""Today: the morning brief, live cards, and thumbs up or down."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from .. import clock, sample, sse
from ..deps import OUT, SSE, get_state
from ..models import Card, FeedbackBody, Today
from ..state import State
from ..streams import guarded

router = APIRouter(tags=["Today"])


@router.get("/today", response_model=Today, **OUT)
def today(state: State = Depends(get_state)) -> Today:
    state.stream.release()  # what waited for quiet hours or room
    if state.real:
        today = state.life.today()
        return today.model_copy(update={"cards": state.chat.with_threads(today.cards)})  # each with its side thread
    moment = clock.now()
    return Today(
        date=moment.date(),
        greeting=sample.greeting(moment),
        summary=sample.SUMMARY,
        cards=state.chat.with_threads([*state.today.cards.values(), *state.connectors.cards()]),  # each with its side thread
    )


@router.get("/today/stream", response_class=StreamingResponse, responses=SSE)
async def today_stream(request: Request, state: State = Depends(get_state)) -> StreamingResponse:
    def first_batch() -> list[Card]:
        # On a real server the first batch is Today as GET /today has it, "Waiting on you" cards and all.
        shown = [*state.today.cards.values(), *state.connectors.cards()]  # the sample server's own, and the connectors it suggests
        return state.chat.with_threads(state.life.today().cards) if state.real else state.chat.with_threads(shown)

    first = await run_in_threadpool(first_batch)  # GET /today runs in a thread too: working it out here would hold up every other request

    async def stream() -> AsyncIterator[str]:
        async for item in state.today.follow(first):
            yield sse.KEEP_ALIVE if item is None else sse.event(*item)

    return sse.response(guarded(request, stream()))


@router.post("/cards/{card_id}/actions/{action_id}", response_model=Card, **OUT)
async def card_action(card_id: str, action_id: str, state: State = Depends(get_state)) -> Card:
    if state.connectors.owns_card(card_id):  # a suggested connector: "Not now"
        return state.connectors.press(card_id, action_id, state.today.hide)
    if card_id not in state.today.cards and action_id in ("act_keep", "act_not_now"):
        return state.stream.press(card_id, action_id)  # a follow-up Today makes for itself
    if state.real and card_id not in state.today.cards:
        return await state.press_card(card_id, action_id)  # a card built from your data: Done on a reminder
    return state.today.press(card_id, action_id)


@router.post("/feedback", status_code=204, response_class=Response)
def feedback(body: FeedbackBody, state: State = Depends(get_state)) -> None:
    state.rate(body.target_type, body.target_id, body.rating)

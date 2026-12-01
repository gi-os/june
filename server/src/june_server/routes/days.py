"""Days: the day page."""

import asyncio
import datetime as dt

from fastapi import APIRouter, Depends, Query

from .. import sample
from ..deps import OUT, get_state
from ..errors import ApiError
from ..models import DayPage, DaySummary
from ..state import State

router = APIRouter(tags=["Days"])

MAX_RANGE_DAYS = 366
NOTE_WAIT_SECONDS = 8.0


@router.get("/days", response_model=list[DaySummary], **OUT)
def days(
    first: dt.date = Query(alias="from"),
    last: dt.date = Query(alias="to"),
    state: State = Depends(get_state),
) -> list[DaySummary]:
    if first > last:
        raise ApiError(422, "invalid_request", "from must not be after to")
    if (last - first).days >= MAX_RANGE_DAYS:
        raise ApiError(422, "invalid_request", f"Ask for at most {MAX_RANGE_DAYS} days at a time")
    if state.real:
        return state.life.summaries(first, last)
    result = []
    day = first
    while day <= last:
        page = sample.day_page(day)
        result.append(
            DaySummary(
                date=day,
                entry_count=len(page.entries),
                mood=page.mood.pebble if page.mood else None,
            )
        )
        day += dt.timedelta(days=1)
    return result


@router.get("/days/{date}", response_model=DayPage, **OUT)
async def day(date: dt.date, state: State = Depends(get_state)) -> DayPage:
    if not state.real:
        return sample.day_page(date)
    # June writes its own line for the day. The first look waits a little for it (the app keeps
    # what it got); if the model takes longer it's written in the background for the next look.
    if state.life.needs_note(date):
        task = asyncio.get_running_loop().create_task(state.life.write_note(date))
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=NOTE_WAIT_SECONDS)
        except TimeoutError:
            state.later(task)
    return state.life.day_page(date)

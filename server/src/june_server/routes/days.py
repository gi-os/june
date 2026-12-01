"""Days: the day page."""

import datetime as dt

from fastapi import APIRouter, Query

from .. import sample
from ..deps import OUT
from ..errors import ApiError
from ..models import DayPage, DaySummary

router = APIRouter(tags=["Days"])

MAX_RANGE_DAYS = 366


@router.get("/days", response_model=list[DaySummary], **OUT)
def days(
    first: dt.date = Query(alias="from"),
    last: dt.date = Query(alias="to"),
) -> list[DaySummary]:
    if first > last:
        raise ApiError(422, "invalid_request", "from must not be after to")
    if (last - first).days >= MAX_RANGE_DAYS:
        raise ApiError(422, "invalid_request", f"Ask for at most {MAX_RANGE_DAYS} days at a time")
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
def day(date: dt.date) -> DayPage:
    return sample.day_page(date)

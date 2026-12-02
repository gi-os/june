"""Meetings, and the read-only money view."""

import datetime as dt

from fastapi import APIRouter, Depends, Request, Response

from .. import clock, sample_life
from ..deps import OUT, get_state
from ..errors import ApiError
from ..meetings import MAX_RECORDING_BYTES, RECORDING_TYPE
from ..models import Meeting, MoneyOverview
from ..state import State

router = APIRouter(tags=["Meetings and money"])


@router.get("/meetings", response_model=list[Meeting], **OUT)
def meetings(date: dt.date | None = None, state: State = Depends(get_state)) -> list[Meeting]:
    day = date or clock.today()
    return sorted(state.meetings.on(day) + state.services.on(day), key=lambda meeting: meeting.starts_at)


@router.get("/meetings/{meeting_id}", response_model=Meeting, **OUT)
async def meeting(meeting_id: str, state: State = Depends(get_state)) -> Meeting:
    if state.services.knows(meeting_id):
        return await state.services.get(meeting_id)  # notes are read from the service, not kept
    return state.meetings.get(meeting_id)


@router.post(
    "/meetings/{meeting_id}/recording",
    status_code=202,
    response_class=Response,
    openapi_extra={"requestBody": {"required": True, "content": {RECORDING_TYPE: {"schema": {"type": "string", "format": "binary"}}}}},
)
async def recording(meeting_id: str, request: Request, state: State = Depends(get_state)) -> Response:
    if state.services.knows(meeting_id):
        raise ApiError(409, "conflict", "This meeting is already recorded by your notes service")
    state.meetings.get(meeting_id)  # an unknown meeting is a 404 before any audio is read
    declared = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if declared != RECORDING_TYPE:
        raise ApiError(422, "invalid_request", f"Send the recording with Content-Type {RECORDING_TYPE}")
    too_big = ApiError(422, "invalid_request", "Recordings can be up to 500 MB")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_RECORDING_BYTES:
        raise too_big
    received = 0
    async for chunk in request.stream():
        # The skeleton counts the audio and lets it go: nothing is stored.
        received += len(chunk)
        if received > MAX_RECORDING_BYTES:
            raise too_big
    if not received:
        raise ApiError(422, "invalid_request", "The recording is empty")
    state.meetings.recorded(meeting_id)
    return Response(status_code=202)


@router.get("/money", response_model=MoneyOverview, **OUT)
def money(state: State = Depends(get_state)) -> MoneyOverview:
    if state.real:
        return MoneyOverview(accounts=[], series=[], recent=[])  # nothing connected that knows your money yet
    return sample_life.money_overview()

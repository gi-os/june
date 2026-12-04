"""Meetings, and the read-only money view."""

import contextlib
import datetime as dt

from fastapi import APIRouter, Depends, Request, Response

from .. import clock, sample_life
from ..deps import OUT, get_state
from ..errors import ApiError, not_found
from ..meetings import MAX_RECORDING_BYTES, RECORDING_TYPE
from ..models import Meeting, MoneyOverview, NewMeeting, Transcript, Upload, UploadDone, UploadStart
from ..state import State
from ..streams import ClientGone, DeviceGone, body

router = APIRouter(tags=["Meetings and money"])

PART_TYPE = "application/octet-stream"


@router.get("/meetings", response_model=list[Meeting], **OUT)
def meetings(date: dt.date | None = None, state: State = Depends(get_state)) -> list[Meeting]:
    day = date or clock.today()
    return sorted(state.meetings.on(day) + state.services.on(day), key=lambda meeting: meeting.starts_at)


@router.get("/meetings/{meeting_id}", response_model=Meeting, **OUT)
async def meeting(meeting_id: str, state: State = Depends(get_state)) -> Meeting:
    if state.services.knows(meeting_id):
        return await state.services.get(meeting_id)  # notes are read from the service, not kept
    return state.meetings.get(meeting_id)


def _by(request: Request) -> dict | None:
    """Which device is sending, by id and the name the owner gave it."""
    from ..deps import calling_device

    device = calling_device(request)
    return {"id": device["id"], "name": device.get("device_name") or "a device"} if device else None


def _dropped(state: State) -> None:
    """What June Did says an upload from a removed device was dropped, and nothing else about it."""
    state.activity.record("removed", "An upload from a removed device was dropped")


def mine(state: State, meeting_id: str):
    """The meetings June records herself. A meeting from a notes service is recorded there, so it is a 409."""
    if state.services.knows(meeting_id):
        raise ApiError(409, "conflict", "This meeting is already recorded by your notes service")
    return state.meetings


@router.post("/meetings", response_model=Meeting, **OUT)
async def new_meeting(body: NewMeeting, state: State = Depends(get_state)) -> Meeting:
    return state.meetings.create(body.title, body.starts_at)


@router.get("/meetings/{meeting_id}/transcript", response_model=Transcript, **OUT)
async def transcript(meeting_id: str, state: State = Depends(get_state)) -> Transcript:
    if state.services.knows(meeting_id):
        raise not_found("Transcript")  # a notes service keeps its own
    return state.meetings.transcript(meeting_id)


@router.post("/meetings/{meeting_id}/uploads", response_model=Upload, **OUT)
async def start_upload(meeting_id: str, body: UploadStart, state: State = Depends(get_state)) -> Upload:
    return mine(state, meeting_id).start_upload(meeting_id, body.content_type)


@router.get("/meetings/{meeting_id}/uploads/{upload_id}", response_model=Upload, **OUT)
async def upload(meeting_id: str, upload_id: str, state: State = Depends(get_state)) -> Upload:
    return mine(state, meeting_id).upload(meeting_id, upload_id)


@router.put(
    "/meetings/{meeting_id}/uploads/{upload_id}/parts/{number}",
    response_model=Upload,
    openapi_extra={"requestBody": {"required": True, "content": {PART_TYPE: {"schema": {"type": "string", "format": "binary"}}}}},
    **OUT,
)
async def put_part(meeting_id: str, upload_id: str, number: int, request: Request, state: State = Depends(get_state)) -> Upload:
    meetings = mine(state, meeting_id)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != PART_TYPE:
        raise ApiError(422, "invalid_request", f"Send each part with Content-Type {PART_TYPE}")
    length = request.headers.get("content-length", "")
    try:
        return await meetings.put_part(meeting_id, upload_id, number, body(request), int(length) if length.isdigit() else None)
    except DeviceGone:  # the phone was removed while it sent: the whole upload, parts it already sent too, is taken back
        with contextlib.suppress(ApiError):
            meetings.cancel_upload(meeting_id, upload_id)
        _dropped(state)
        raise
    except ClientGone:  # the phone hung up: nothing to answer, nothing kept
        return Response(status_code=499)


@router.post("/meetings/{meeting_id}/uploads/{upload_id}/done", status_code=202, response_class=Response)
async def finish_upload(meeting_id: str, upload_id: str, body: UploadDone, request: Request, state: State = Depends(get_state)) -> Response:
    await mine(state, meeting_id).finish(meeting_id, upload_id, body.parts, body.sha256, _by(request))
    return Response(status_code=202)


@router.delete("/meetings/{meeting_id}/uploads/{upload_id}", status_code=204, response_class=Response)
async def delete_upload(meeting_id: str, upload_id: str, state: State = Depends(get_state)) -> Response:
    mine(state, meeting_id).cancel_upload(meeting_id, upload_id)
    return Response(status_code=204)


@router.post("/meetings/{meeting_id}/recording/retry", status_code=202, response_class=Response)
async def retry_recording(meeting_id: str, state: State = Depends(get_state)) -> Response:
    mine(state, meeting_id).retry(meeting_id)
    return Response(status_code=202)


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
    length = request.headers.get("content-length", "")
    try:
        if state.meetings.knows(meeting_id):
            await state.meetings.receive_recording(meeting_id, body(request), int(length) if length.isdigit() else None, _by(request))
            return Response(status_code=202)
        too_big = ApiError(422, "invalid_request", "Recordings can be up to 500 MB")
        if length.isdigit() and int(length) > MAX_RECORDING_BYTES:
            raise too_big
        received = 0
        async for chunk in body(request):
            # The skeleton counts the audio and lets it go: nothing is stored.
            received += len(chunk)
            if received > MAX_RECORDING_BYTES:
                raise too_big
    except DeviceGone:  # receive_recording has already taken back its scratch file and the upload it began
        _dropped(state)
        raise
    except ClientGone:
        return Response(status_code=499)
    if not received:
        raise ApiError(422, "invalid_request", "The recording is empty")
    state.meetings.recorded(meeting_id)
    return Response(status_code=202)


@router.get("/money", response_model=MoneyOverview, **OUT)
def money(state: State = Depends(get_state)) -> MoneyOverview:
    if state.real:
        return MoneyOverview(accounts=[], series=[], recent=[])  # nothing connected that knows your money yet
    return sample_life.money_overview()

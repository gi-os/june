"""Images: upload once, then refer to the image by id."""

from typing import Literal

from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool

from ..deps import OUT
from ..models import ImageRef
from ..streams import ClientGone, DeviceGone, body
from ..uploads import CONTENT_TYPES, MAX_BYTES, invalid

router = APIRouter(tags=["Images"])

_IMAGE_BODY = {content_type: {"schema": {"type": "string", "format": "binary"}} for content_type in sorted(CONTENT_TYPES)}
_TOO_BIG = "Images can be up to 15 MB"


@router.post(
    "/uploads",
    response_model=ImageRef,
    openapi_extra={"requestBody": {"required": True, "content": _IMAGE_BODY}},
    **OUT,
)
async def upload(request: Request) -> ImageRef | Response:
    declared = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if declared not in CONTENT_TYPES:
        raise invalid("Send the image bytes with Content-Type image/jpeg, image/png or image/heic")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BYTES:
        raise invalid(_TOO_BIG)
    received = bytearray()
    try:
        async for chunk in body(request):
            received += chunk
            if len(received) > MAX_BYTES:
                raise invalid(_TOO_BIG)
    except DeviceGone:  # the phone was removed while it sent: nothing is kept, and What June Did says so
        request.app.state.june.activity.record("removed", "An upload from a removed device was dropped")
        raise
    except ClientGone:
        return Response(status_code=499)
    if not received:
        raise invalid("The upload is empty")
    # Reading the image takes a moment; keep it off the event loop.
    return await run_in_threadpool(request.app.state.uploads.add, bytes(received))


@router.get(
    "/uploads/{image_id}",
    response_class=Response,
    responses={200: {"description": "The image bytes", "content": {content_type: {} for content_type in sorted(CONTENT_TYPES)}}},
)
def download(image_id: str, request: Request, size: Literal["full", "thumb"] = "full") -> Response:
    data, content_type = request.app.state.uploads.read(image_id, size)
    # An id never points at different bytes, so the app may keep what it fetched.
    return Response(data, media_type=content_type, headers={"Cache-Control": "private, max-age=31536000, immutable"})

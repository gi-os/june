"""Chat: one long conversation."""

import asyncio
import re
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from .. import sse
from ..deps import OUT, SSE, get_state
from ..models import ChatBody, Message, dump
from ..state import State

router = APIRouter(tags=["Chat"])


@router.get("/chat/messages", response_model=list[Message], **OUT)
def messages(
    before: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    state: State = Depends(get_state),
) -> list[Message]:
    return state.messages_before(before, limit)


@router.post("/chat/messages", response_class=StreamingResponse, responses=SSE)
async def send(body: ChatBody, state: State = Depends(get_state)) -> StreamingResponse:
    state.add_your_message(body.text, state.uploads.refs(body.images, "images"))
    reply = state.draft_reply(body.agent)
    pause = state.settings.sample_delay

    async def stream() -> AsyncIterator[str]:
        for tool in reply.tools:
            yield sse.event("tool", dump(tool))
            await asyncio.sleep(pause)
        for ref in reply.memory:
            yield sse.event("memory", dump(ref))
            await asyncio.sleep(pause)
        # A few words at a time, the way a model streams.
        for piece in re.findall(r"\S+\s*", reply.text):
            yield sse.event("delta", {"text": piece})
            await asyncio.sleep(pause / 5)
        for skill in reply.skills:
            yield sse.event("skill", dump(skill))
        state.keep(reply)
        yield sse.event("done", dump(reply))

    return sse.response(stream())

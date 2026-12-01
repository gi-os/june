"""Chat: one long conversation."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from .. import sse
from ..deps import OUT, SSE, get_state
from ..brain import ModelError
from ..models import ChatBody, Message, dump
from ..state import State

router = APIRouter(tags=["Chat"])

KEEP_ALIVE_SECONDS = 15
log = logging.getLogger("june.chat")


@router.get("/chat/messages", response_model=list[Message], **OUT)
def messages(
    before: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    state: State = Depends(get_state),
) -> list[Message]:
    return state.messages_before(before, limit)


@router.post("/chat/messages", response_class=StreamingResponse, responses=SSE)
async def send(body: ChatBody, state: State = Depends(get_state)) -> StreamingResponse:
    images = state.uploads.refs(body.images, "images")
    # Leaving `agent` out means the local model, as it did before `auto`
    # existed: an older app must never find its messages going to the cloud.
    route = state.privacy.route(body.agent or "local", body.text, len(images or []))
    state.add_your_message(body.text, images)
    pause = state.settings.sample_delay

    async def may_use_cloud() -> AsyncIterator[str | bool]:
        """Ask, then wait for the answer. Yields stream lines, then yes or no."""
        consent_id, answer = state.privacy.ask(route.shares)
        asked = {"id": consent_id, "agent": "claude", "reason": route.reason, "shares": route.shares}
        yield sse.event("consent", asked)
        waited = 0
        try:
            while waited < state.privacy.consent_seconds and not state.today.closing:
                try:
                    yield bool(await asyncio.wait_for(asyncio.shield(answer), 1.0))
                    return
                except TimeoutError:
                    waited += 1
                    if waited % KEEP_ALIVE_SECONDS == 0:
                        yield sse.KEEP_ALIVE
        finally:
            state.privacy.forget(consent_id)
        yield False  # no answer in time means no

    async def stream() -> AsyncIterator[str]:
        where = route.where
        if where == "ask":
            where = "local"
            async for item in may_use_cloud():
                if isinstance(item, bool):
                    where = "cloud" if item else "local"
                else:
                    yield item
        if where == "local" and state.brain is not None:
            # The local model, with its tools. Memory, tools and skills are sent as they
            # happen; the reply is checked for bot habits before any of it is sent.
            reply = None
            try:
                async for kind, value in state.think(body.text):
                    if kind == "done":
                        reply = value
                    elif kind == "delta":
                        yield sse.event("delta", {"text": value})
                    else:
                        yield sse.event(kind, dump(value))
            except ModelError as problem:
                log.warning("Chat: %s", problem)
                yield sse.event("error", {"code": "unavailable", "message": "Could not reach the model on the GPU box."})
                return
            state.keep(reply)
            yield sse.event("done", dump(reply))  # the checked reply; the app swaps it in
            return
        if state.real:
            # A real server never answers with sample replies.
            missing = "June has no model set up yet." if where == "local" else "The cloud agent isn't set up yet."
            yield sse.event("error", {"code": "unavailable", "message": missing})
            return
        reply = state.draft_reply(where, body.text)
        # Nothing that sounds like a bot goes out unchecked. A canned reply has
        # nothing to rewrite it, so a hit is only counted and logged.
        reply.text = await state.voice.say(reply.text)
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
        for proposal in reply.proposals or []:
            yield sse.event("proposal", dump(proposal))
        state.keep(reply)
        yield sse.event("done", dump(reply))

    return sse.response(stream())

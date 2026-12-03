"""Chat: one long conversation, side threads, the queue and steer notes (threads.py)."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse

from .. import sse
from ..deps import OUT, SSE, get_state
from ..models import ChatBody, Message, Queue, Steer, SteerBody, TaskSteerBody, Thread, ThreadBody, ThreadPatch
from ..state import State
from ..threads import Reply

router = APIRouter(tags=["Chat"])
# Every route here is async: the queue, the notes and the replies change only on the event loop, never from the
# thread pool FastAPI runs plain functions in.
# The routes contract 0.11 adds stay out of the schema until docs/api.md has them (tests/test_contract_doc.py checks
# the schema against it). Then drop ``include_in_schema``.
new = APIRouter(tags=["Chat"], include_in_schema=False)


def _stream(state: State, reply: Reply | None, first: list[tuple[str, dict]], start: int = 0) -> StreamingResponse:
    """The events that open the stream, then the reply's from ``start`` on, until it ends."""

    async def stream() -> AsyncIterator[str]:
        for name, data in first:
            yield sse.event(name, data)
        if reply is None:
            return
        async for item in reply.follow(start, lambda: state.chat.closing):
            yield sse.KEEP_ALIVE if item is None else sse.event(*item)

    return sse.response(stream())


@router.get("/chat/messages", response_model=list[Message], **OUT)
async def messages(
    before: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    thread: str | None = None,
    state: State = Depends(get_state),
) -> list[Message]:
<<<<<<< 89d607126faae6b5a9666f1b16401b465adabd97
    state.brain_watch.chat_opened()  # load the chat model if the model box last served the other one
    return state.messages_before(before, limit)
=======
    return state.chat.page(state.chat.known(thread), before, limit)
>>>>>>> c8f940328d403466f8c507a3195e32eda96cb23f


@router.post("/chat/messages", response_class=StreamingResponse, responses=SSE)
async def send(body: ChatBody, state: State = Depends(get_state)) -> StreamingResponse:
    images = state.uploads.refs(body.images, "images")
<<<<<<< 89d607126faae6b5a9666f1b16401b465adabd97
    # Leaving `agent` out means the server's own brain: the model at home, as it did before `auto`
    # existed (an older app must never find its messages going to the cloud), or Claude on a
    # server that runs on Claude.
    route = state.privacy.route(body.agent or state.default_agent(), body.text, len(images or []))
    asked = state.add_your_message(body.text, images)
    pause = state.settings.sample_delay
=======
    # Leaving `agent` out means the server's own brain: the model at home, as it did before `auto` existed (an older
    # app must never find its messages going to the cloud), or Claude on a server that runs on Claude. The reply runs
    # in the background: this stream only follows it, so closing it never stops June.
    reply, _ = state.chat.send(body.text, images, body.agent, body.thread)
    return _stream(state, reply, [])
>>>>>>> c8f940328d403466f8c507a3195e32eda96cb23f


<<<<<<< 89d607126faae6b5a9666f1b16401b465adabd97
    async def stream() -> AsyncIterator[str]:
        where = route.where
        if where == "ask":
            where = "local"
            async for item in may_use_cloud():
                if isinstance(item, bool):
                    where = "cloud" if item else "local"
                else:
                    yield item
        brain = state.cloud_brain() if where == "cloud" else state.local_brain
        if brain is not None:
            watch = state.brain_watch  # the model box: gone for a while, slow to start, or fine
            if (gone := await watch.before_turn(asked, brain)) is not None:
                yield sse.event("error", {"code": "unavailable", "message": gone})
                return
            # The model, with its tools. Memory, tools and skills are sent as they
            # happen; the reply is checked for bot habits before any of it is sent.
            # Pictures go only to a cloud model, and only the ones picked for this message.
            reply = None
            try:
                async for kind, value in watch.watching(state.think(body.text, brain, images), brain, asked):
                    if kind == "done":
                        reply = value
                    elif kind == "delta":
                        yield sse.event("delta", {"text": value})
                    else:
                        yield sse.event(kind, dump(value))
            except ModelError as problem:
                log.warning("Chat: %s", problem)
                yield sse.event("error", {"code": "unavailable", "message": await watch.failed_turn(asked, brain, problem)})
                return
            state.keep(reply)
            yield sse.event("done", dump(reply))  # the checked reply; the app swaps it in
            return
        if state.real:
            # A real server never answers with sample replies.
            if where == "local":
                missing = "June has no model at home on this server." if state.on_claude else "June has no model set up yet."
            else:
                missing = state.claude_problem or (
                    "June has no Claude key yet." if state.on_claude else "The cloud agent isn't set up yet."
                )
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
=======
@new.get("/chat/messages/{message_id}/reply", response_class=StreamingResponse, responses=SSE)
async def reply(message_id: str, state: State = Depends(get_state)) -> StreamingResponse:
    following, first = state.chat.follow(message_id)
    start = len(following.events) if following is not None else 0
    return _stream(state, following, first, start)
>>>>>>> c8f940328d403466f8c507a3195e32eda96cb23f


@new.get("/chat/threads", response_model=list[Thread], **OUT)
async def threads(archived: bool = False, state: State = Depends(get_state)) -> list[Thread]:
    return state.chat.all(archived)


@new.post("/chat/threads", response_model=Thread, **OUT)
async def start_thread(body: ThreadBody, state: State = Depends(get_state)) -> Thread:
    return state.chat.start_thread(body.from_.kind, body.from_.id)


@new.patch("/chat/threads/{thread_id}", response_model=Thread, **OUT)
async def patch_thread(thread_id: str, body: ThreadPatch, state: State = Depends(get_state)) -> Thread:
    return state.chat.patch(thread_id, body.title, body.archived)


@new.get("/chat/queue", response_model=Queue, **OUT)
async def queue(thread: str | None = None, state: State = Depends(get_state)) -> Queue:
    return state.chat.queue(thread)


@new.delete("/chat/queue/{message_id}", status_code=204, response_class=Response)
async def take_back(message_id: str, state: State = Depends(get_state)) -> None:
    state.chat.take_back(message_id)


@new.post("/chat/steer", response_model=Steer, **OUT)
async def steer(body: SteerBody, state: State = Depends(get_state)) -> Steer:
    return state.chat.steer(body.text, body.thread)


@new.post("/tasks/{task_id}/steer", response_model=Steer, tags=["Desk"], **OUT)
async def steer_task(task_id: str, body: TaskSteerBody, state: State = Depends(get_state)) -> Steer:
    return state.tasks.get(task_id).steer(body.text)


router.include_router(new)

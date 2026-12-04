"""Chat: one long conversation, side threads, the queue and steer notes (threads.py)."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from .. import sse
from ..deps import OUT, SSE, get_state
from ..models import ChatBody, Message, Queue, Steer, SteerBody, TaskSteerBody, Thread, ThreadBody, ThreadPatch
from ..state import State
from ..streams import guarded
from ..threads import Reply

router = APIRouter(tags=["Chat"])
# Every route here is async: the queue, the notes and the replies change only on the event loop, never from the
# thread pool FastAPI runs plain functions in.
# The routes contract 0.11 adds stay out of the schema until docs/api.md has them (tests/test_contract_doc.py checks
# the schema against it). Then drop ``include_in_schema``.
new = APIRouter(tags=["Chat"], include_in_schema=False)


def _stream(request: Request, state: State, reply: Reply | None, first: list[tuple[str, dict]], start: int = 0) -> StreamingResponse:
    """The events that open the stream, then the reply's from ``start`` on, until it ends."""

    async def stream() -> AsyncIterator[str]:
        for name, data in first:
            yield sse.event(name, data)
        if reply is None:
            return
        async for item in reply.follow(start, lambda: state.chat.closing):
            yield sse.KEEP_ALIVE if item is None else sse.event(*item)

    return sse.response(guarded(request, stream()))


@router.get("/chat/messages", response_model=list[Message], **OUT)
async def messages(
    before: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    thread: str | None = None,
    state: State = Depends(get_state),
) -> list[Message]:
    state.brain_watch.chat_opened()  # load the chat model if the model box last served the other one
    return state.chat.page(state.chat.known(thread), before, limit)


@router.post("/chat/messages", response_class=StreamingResponse, responses=SSE)
async def send(body: ChatBody, request: Request, state: State = Depends(get_state)) -> StreamingResponse:
    images = state.uploads.refs(body.images, "images")
    # Leaving `agent` out means the server's own brain: the model at home, as it did before `auto` existed (an older
    # app must never find its messages going to the cloud), or Claude on a server that runs on Claude. The reply runs
    # in the background: this stream only follows it, so closing it never stops June.
    reply, _ = state.chat.send(body.text, images, body.agent, body.thread)
    return _stream(request, state, reply, [])


@new.get("/chat/messages/{message_id}/reply", response_class=StreamingResponse, responses=SSE)
async def reply(message_id: str, request: Request, state: State = Depends(get_state)) -> StreamingResponse:
    following, first = state.chat.follow(message_id)
    start = len(following.events) if following is not None else 0
    return _stream(request, state, following, first, start)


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

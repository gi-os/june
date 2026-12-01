"""Desk: agents and tasks."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse

from .. import sample, sse
from ..config import Settings
from ..deps import OUT, SSE, get_settings, get_state
from ..errors import ApiError
from ..models import Agent, DecisionBody, Task, TaskBody
from ..state import State

router = APIRouter(tags=["Desk"])


@router.get("/agents", response_model=list[Agent], **OUT)
def agents(settings: Settings = Depends(get_settings)) -> list[Agent]:
    return sample.agents(settings)


@router.get("/tasks", response_model=list[Task], **OUT)
def tasks(state: State = Depends(get_state)) -> list[Task]:
    return state.tasks.all()


@router.post("/tasks", response_model=Task, **OUT)
async def create_task(body: TaskBody, state: State = Depends(get_state)) -> Task:
    agent = next((agent for agent in sample.agents(state.settings) if agent.id == body.agent_id), None)
    if agent is None:
        raise ApiError(422, "invalid_request", "agent_id: no such agent")
    if not agent.ready:
        raise ApiError(409, "conflict", f"{agent.name} is not ready")
    state.uploads.refs(body.images, "images")  # the scripted agent ignores them, but they must exist
    return state.tasks.create(body.title, agent.id, agent.model)


@router.get("/tasks/{task_id}/events", response_class=StreamingResponse, responses=SSE)
async def task_events(task_id: str, state: State = Depends(get_state)) -> StreamingResponse:
    state.tasks.get(task_id)  # an unknown task is a 404, not an empty stream

    async def stream() -> AsyncIterator[str]:
        async for item in state.tasks.follow(task_id):
            yield sse.KEEP_ALIVE if item is None else sse.event(*item)

    return sse.response(stream())


@router.post(
    "/tasks/{task_id}/approvals/{approval_id}",
    status_code=204,
    response_class=Response,
)
async def decide(
    task_id: str,
    approval_id: str,
    body: DecisionBody,
    state: State = Depends(get_state),
) -> None:
    state.tasks.decide(task_id, approval_id, body.decision)
    state.signals["approvals"] += 1

"""Desk: agents and tasks."""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import StreamingResponse

from .. import sse
from ..deps import OUT, SSE, get_state
from ..errors import ApiError
from ..models import Agent, DecisionBody, ProposalDecision, Task, TaskBody
from ..state import State
from ..streams import guarded
from .proposals import approver, first_check, vetting

router = APIRouter(tags=["Desk"])


@router.get("/agents", response_model=list[Agent], **OUT)
def agents(state: State = Depends(get_state)) -> list[Agent]:
    return state.agents()


@router.get("/tasks", response_model=list[Task], **OUT)
def tasks(state: State = Depends(get_state)) -> list[Task]:
    return state.tasks.all()


@router.post("/tasks", response_model=Task, **OUT)
async def create_task(body: TaskBody, state: State = Depends(get_state)) -> Task:
    agent = next((agent for agent in state.agents() if agent.id == body.agent_id), None)
    if agent is None:
        raise ApiError(422, "invalid_request", "agent_id: no such agent")
    if not agent.ready:
        raise ApiError(409, "conflict", state.why_not_ready(agent))
    state.uploads.refs(body.images, "images")  # the agents don't look at them yet, but they must exist
    if state.real:
        return state.start_task(body.title, agent, body.prompt)
    return state.tasks.create(body.title, agent.id, agent.model)


@router.post("/tasks/{task_id}/stop", response_model=Task, **OUT)
async def stop_task(task_id: str, body: dict = Body(default_factory=dict), state: State = Depends(get_state)) -> Task:
    """Stop a task before its next step. It ends failed, with a last step that says you stopped it. A task that has
    already ended is returned as it is."""
    state.tasks.get(task_id)  # an unknown task is a 404
    return state.stop_task(task_id)


@router.get("/tasks/{task_id}/events", response_class=StreamingResponse, responses=SSE)
async def task_events(task_id: str, request: Request, state: State = Depends(get_state)) -> StreamingResponse:
    state.tasks.get(task_id)  # an unknown task is a 404, not an empty stream

    async def stream() -> AsyncIterator[str]:
        async for item in state.tasks.follow(task_id):
            yield sse.KEEP_ALIVE if item is None else sse.event(*item)

    return sse.response(guarded(request, stream()))


@router.post(
    "/tasks/{task_id}/approvals/{approval_id}",
    status_code=204,
    response_class=Response,
)
async def decide(
    task_id: str,
    approval_id: str,
    body: DecisionBody,
    request: Request,
    state: State = Depends(get_state),
) -> None:
    """For apps from before signed approvals. An approval here is the proposal on the approval event, decided
    unsigned: a device without keys may, until signed only is on. Denying works for any device."""
    proposal_id = state.tasks.proposal_of(task_id, approval_id)
    if proposal_id is None or not state.proposals.has(proposal_id):
        # An approval from before proposals (a task kept from an older server): unsigned rules all the same.
        if body.decision == "approve":
            device = first_check(request, "approve")
            if device is None or not request.app.state.devices.can_approve(device) or device.get("keys"):
                raise ApiError(403, "signature_required", "Approve this from an updated June app.")
        state.tasks.decide(task_id, approval_id, body.decision)
        state.signals["approvals"] += 1
        return
    unsigned = ProposalDecision(decision=body.decision, revision=state.proposals.get(proposal_id).revision)
    device = first_check(request, body.decision)
    state.proposals.decide(
        proposal_id, unsigned.decision, unsigned.revision, by=approver(request), vet=vetting(request, state, unsigned, device),
    )
    state.signals["approvals"] += 1

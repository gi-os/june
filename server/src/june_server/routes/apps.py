"""Apps (contract 0.9): the small apps June makes, drawn on the phone from blocks.

Making, changing and removing an app by chat asks for approval; using one never does. The code runs in
a sandbox, so each call here waits on a thread and not on the event loop.
"""

import asyncio

from fastapi import APIRouter, Depends, Response

from .. import gate as hands
from ..app_models import ActionBody, ActionResult, AppSummary, AppView
from ..deps import OUT, get_state
from ..errors import ApiError
from ..state import State

router = APIRouter(tags=["Apps"])


async def running(state: State, app_id: str, what: str, work):
    """Run an app for the owner (it is code, so it passes the gate as ``app.run``). Its answer goes to their screen, never to a model."""
    acted = await state.gate.act("app.run", app_id, "", None, hands.app(what, work), says="")
    if not acted.ran:
        raise ApiError(409, "conflict", acted.why_not or "June isn't running apps right now.")
    return acted.value


@router.get("/apps", response_model=list[AppSummary], **OUT)
async def apps(state: State = Depends(get_state)) -> list[AppSummary]:
    return await asyncio.to_thread(state.apps.summaries)


@router.get("/apps/{app_id}", response_model=AppView, **OUT)
async def app_view(app_id: str, state: State = Depends(get_state)) -> AppView:
    return await running(state, app_id, "open an app", lambda: state.apps.get(app_id))


@router.post("/apps/{app_id}/refresh", response_model=AppView, **OUT)
async def refresh(app_id: str, state: State = Depends(get_state)) -> AppView:
    return await running(state, app_id, "refresh an app", lambda: state.apps.refresh(app_id))


@router.post("/apps/{app_id}/actions/{action_id}", response_model=ActionResult, **OUT)
async def act(app_id: str, action_id: str, body: ActionBody | None = None, state: State = Depends(get_state)) -> ActionResult:
    values = body.values if body else None
    return await running(state, app_id, "press an app's button", lambda: state.apps.act(app_id, action_id, values))


@router.delete("/apps/{app_id}", status_code=204, response_class=Response)
async def remove(app_id: str, state: State = Depends(get_state)) -> Response:
    await asyncio.to_thread(state.apps.remove, app_id)
    return Response(status_code=204)

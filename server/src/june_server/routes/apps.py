"""Apps (contract 0.9): the small apps June makes, drawn on the phone from blocks.

Making, changing and removing an app by chat asks for approval; using one never does. The code runs in
a sandbox, so each call here waits on a thread and not on the event loop.
"""

import asyncio

from fastapi import APIRouter, Depends, Response

from ..app_models import ActionBody, ActionResult, AppSummary, AppView
from ..deps import OUT, get_state
from ..state import State

router = APIRouter(tags=["Apps"])


@router.get("/apps", response_model=list[AppSummary], **OUT)
async def apps(state: State = Depends(get_state)) -> list[AppSummary]:
    return await asyncio.to_thread(state.apps.summaries)


@router.get("/apps/{app_id}", response_model=AppView, **OUT)
async def app_view(app_id: str, state: State = Depends(get_state)) -> AppView:
    return await asyncio.to_thread(state.apps.get, app_id)


@router.post("/apps/{app_id}/refresh", response_model=AppView, **OUT)
async def refresh(app_id: str, state: State = Depends(get_state)) -> AppView:
    return await asyncio.to_thread(state.apps.refresh, app_id)


@router.post("/apps/{app_id}/actions/{action_id}", response_model=ActionResult, **OUT)
async def act(app_id: str, action_id: str, body: ActionBody | None = None, state: State = Depends(get_state)) -> ActionResult:
    return await asyncio.to_thread(state.apps.act, app_id, action_id, body.values if body else None)


@router.delete("/apps/{app_id}", status_code=204, response_class=Response)
async def remove(app_id: str, state: State = Depends(get_state)) -> Response:
    await asyncio.to_thread(state.apps.remove, app_id)
    return Response(status_code=204)

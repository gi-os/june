"""Apps (contract 0.9): the small apps June makes, drawn on the phone from blocks.

Making, changing and removing an app by chat asks for approval; using one never does. The code runs in
a sandbox, so each call here waits on a thread and not on the event loop.

Since 0.11 an installed package (``app_packages``) is an app too: these routes hand its id to ``state.packages``.
Its view runs in its workroom room, as ``app.run`` like a 0.9 app; a paused one, or one that needs a workroom this
server lacks, shows its last good view without running.
"""

import asyncio

from fastapi import APIRouter, Depends, Response

from .. import gate as hands
from ..app_packages.packages import unset
from ..app_packages.runtime import RunFailed
from ..app_models import ActionBody, ActionResult, AppSummary, AppView, actions_in, check_values, clean_blocks
from ..deps import OUT, get_state
from ..errors import ApiError, not_found
from ..state import State

router = APIRouter(tags=["Apps"])


async def running(state: State, app_id: str, what: str, work):
    """Run an app for the owner (it is code, so it passes the gate as ``app.run``). Its answer goes to their screen, never to a model."""
    acted = await state.gate.act("app.run", app_id, "", None, hands.app(what, work), says="")
    if not acted.ran:
        raise ApiError(409, "conflict", acted.why_not or "June isn't running apps right now.")
    return acted.value


async def package_view(state: State, app_id: str, action: str | None = None, values: dict | None = None) -> AppView:
    """An installed package's view. Its view part runs, as ``app.run``, unless the app is paused or has no view, or this
    server can't run it, or a required setting isn't set yet: then opening it shows the last good view, with ``problem``
    saying why. An action never comes back as the last view when it didn't run: it is a ``409`` that says why, so the
    phone keeps what was typed."""
    packages = state.packages
    record = packages.get(app_id)
    manifest = packages.store.manifest(record)
    if record.paused and action:
        raise ApiError(409, "paused", f"{record.name} is paused")
    runs = bool(manifest.view) and packages.status(record, manifest) not in ("paused", "needs_workroom") and not unset(record, manifest)
    if action and not runs:
        why = packages.view(app_id).get("problem") or ("It has no page" if not manifest.view else "It can't run on this server")
        raise ApiError(409, "conflict", f"{record.name} can't do that now: {why[0].lower()}{why[1:]}")
    if action:  # as for a 0.9 app: an action the last view offers, with its form's values checked (a 422 names the field)
        known = actions_in(clean_blocks(packages.store.view(app_id))[0])
        if action not in known:
            raise not_found("Action")
        values = check_values(known[action], values)
    if runs:
        try:
            acted = await state.gate.act("app.run", app_id, "", None, hands.app_view(packages, app_id, action, values, strict=bool(action)), says="")
        except RunFailed as problem:  # only an action's run raises: the owner's values weren't taken
            raise ApiError(409, "conflict", f"{record.name} couldn't do that: {str(problem).rstrip('.')[:160]}") from None
        if not acted.ran:
            raise ApiError(409, "conflict", acted.why_not or "June isn't running apps right now.")
    return AppView.model_validate(packages.view(app_id))


@router.get("/apps", response_model=list[AppSummary], **OUT)
async def apps(state: State = Depends(get_state)) -> list[AppSummary]:
    made = await asyncio.to_thread(state.apps.summaries)
    installed = [AppSummary.model_validate(state.packages.summary(record.install_id)) for record in state.packages.store.all() if record.install_id.startswith("app_")]
    return sorted([*made, *installed], key=lambda app: app.updated_at, reverse=True)  # most recently updated first


@router.get("/apps/{app_id}", response_model=AppView, **OUT)
async def app_view(app_id: str, state: State = Depends(get_state)) -> AppView:
    if state.packages.store.has(app_id):
        return await package_view(state, app_id)
    return await running(state, app_id, "open an app", lambda: state.apps.get(app_id))


@router.post("/apps/{app_id}/refresh", response_model=AppView, **OUT)
async def refresh(app_id: str, state: State = Depends(get_state)) -> AppView:
    if state.packages.store.has(app_id):
        return await package_view(state, app_id)
    return await running(state, app_id, "refresh an app", lambda: state.apps.refresh(app_id))


@router.post("/apps/{app_id}/actions/{action_id}", response_model=ActionResult, **OUT)
async def act(app_id: str, action_id: str, body: ActionBody | None = None, state: State = Depends(get_state)) -> ActionResult:
    values = body.values if body else None
    if state.packages.store.has(app_id):
        return ActionResult(view=await package_view(state, app_id, action_id, values or {}))
    return await running(state, app_id, "press an app's button", lambda: state.apps.act(app_id, action_id, values))


@router.delete("/apps/{app_id}", status_code=204, response_class=Response)
async def remove(app_id: str, state: State = Depends(get_state)) -> Response:
    if state.packages.store.has(app_id):
        await state.packages.remove(app_id)  # the owner's own delete is the approval; What June Did keeps an Undo
    else:
        await asyncio.to_thread(state.apps.remove, app_id)
    return Response(status_code=204)

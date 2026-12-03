"""App packages (contract 0.11, "App packages"): the catalog, installing, modes and pauses, accounts and keys.

Served now, and left out of the OpenAPI schema until contract 0.11 (PR 139) is on main and lists them
(``tests/test_contract_doc.py`` checks the schema against docs/api.md). Then drop ``include_in_schema``.

``GET /apps``, ``GET /apps/{id}`` and ``DELETE /apps/{id}`` belong to the 0.9 apps (``routes/apps.py``). They don't
hand ids of packages to ``state.packages`` (``summary``, ``view``, ``remove``) yet, so a package's view is at
``GET /apps/{id}/about``. This router must come before ``routes/apps.py`` in ``routes/__init__.py``, so
``/apps/catalog`` and ``/apps/install`` aren't taken for an app id.
"""

from fastapi import APIRouter, Body, Depends, Request, Response

from ..deps import get_state
from ..errors import ApiError
from ..state import State
from .proposals import came_privately

router = APIRouter(tags=["Apps"], include_in_schema=False)


@router.get("/apps/catalog")
async def catalog(state: State = Depends(get_state)) -> list[dict]:
    """What this release's catalog holds, each with what its install card would show. A catalog whose signature or
    serial doesn't check lists nothing."""
    return state.packages.catalog_entries()


@router.post("/apps/install")
async def install(body: dict = Body(...), state: State = Depends(get_state)):
    """The install card for a catalog app: an ``app.install`` proposal, signed with Face ID."""
    return await state.packages.install_from_catalog(str(body.get("package_id") or ""), body.get("version"))


@router.get("/apps/{app_id}/about")
async def about(app_id: str, state: State = Depends(get_state)) -> dict:
    """A package's ``AppView``, with ``about``: drawn again first when its settings changed."""
    return await state.packages.view_now(app_id)


@router.patch("/apps/{app_id}")
async def patch_app(app_id: str, body: dict = Body(...), state: State = Depends(get_state)) -> dict:
    """Mode, pause, notes muted and settings. Less applies at once; more comes back as a ``policy.change`` proposal."""
    return await state.packages.change(app_id, body)


@router.post("/apps/{app_id}/accounts")
async def add_account(app_id: str, body: dict = Body(...), state: State = Depends(get_state)) -> dict:
    """A new account, read only. ``allow_changes`` adds a ``policy.change`` proposal that sets it to ask once signed."""
    return state.packages.add_account(app_id, str(body.get("kind") or ""), body.get("label"), bool(body.get("allow_changes")))


@router.put("/apps/{app_id}/accounts/{account_id}/key", status_code=204)
async def put_key(app_id: str, account_id: str, request: Request, body: dict = Body(...), state: State = Depends(get_state)) -> Response:
    """The account's key, once. It goes to the key store; no route returns it."""
    if not came_privately(request):
        raise ApiError(403, "forbidden", "Send a key over Tailscale, https or this machine")
    state.packages.put_key(app_id, account_id, str(body.get("key") or ""))
    return Response(status_code=204)


@router.patch("/apps/{app_id}/accounts/{account_id}")
async def patch_account(app_id: str, account_id: str, body: dict = Body(...), state: State = Depends(get_state)) -> dict:
    return state.packages.patch_account(app_id, account_id, body)


@router.delete("/apps/{app_id}/accounts/{account_id}", status_code=204)
async def remove_account(app_id: str, account_id: str, state: State = Depends(get_state)) -> Response:
    """Signs the account out: its key goes, and so do its grants."""
    state.packages.remove_account(app_id, account_id)
    return Response(status_code=204)


# --- notes from apps and links (contract 0.11, "Notes from apps") ---


@router.get("/apps/{app_id}/notes")
async def notes(app_id: str, before: str | None = None, limit: int = 50, state: State = Depends(get_state)) -> dict:
    """The app's notes from the last 30 days, newest first."""
    return state.packages.notes(app_id, before, limit)


@router.get("/apps/{app_id}/links")
async def links(app_id: str, state: State = Depends(get_state)) -> list[dict]:
    return state.packages.about(app_id)["links"]


@router.post("/apps/{app_id}/links")
async def make_link(app_id: str, body: dict = Body(...), state: State = Depends(get_state)):
    """An ``app.link`` proposal: once only, signed with Face ID."""
    return await state.packages.acting.propose_link(app_id, str(body.get("to") or ""), str(body.get("account") or ""))


@router.delete("/apps/{app_id}/links/{link_id}", status_code=204)
async def remove_link(app_id: str, link_id: str, state: State = Depends(get_state)) -> Response:
    """It ends at once: it only takes power away."""
    state.packages.acting.remove_link(app_id, link_id)
    return Response(status_code=204)

"""Profile and instructions (contract 0.11): two short texts the owner writes and June always has in view."""

from fastapi import APIRouter, Depends, Request

from ..deps import OUT, bearer_token, calling_device, get_state
from ..errors import ApiError
from ..models import Pinned, PinnedPatch
from ..state import State

# Served now, and left out of the OpenAPI schema until contract 0.11 (PR 139) is on main and lists it
# (tests/test_contract_doc.py checks the schema against docs/api.md). Then drop ``include_in_schema``.
#
# Not on the shared ``require_device`` router: a ``PATCH`` from an ``mcp`` or ``read`` device is allowed here and
# becomes a proposal (contract 0.11), where everywhere else those tokens are refused.
router = APIRouter(tags=["Settings"], include_in_schema=False)


def device_scope(request: Request) -> str:
    """The calling device's scope (``app``, ``read`` or ``mcp``). 401 for a missing or unknown token."""
    device = calling_device(request)
    if device is None or not bearer_token(request.headers.get("authorization")):
        raise ApiError(401, "unauthorized", "Missing or unknown device token", headers={"WWW-Authenticate": "Bearer"})
    return device.get("scope") or "app"


@router.get("/settings/pinned", response_model=Pinned, **OUT)
async def get_pinned(request: Request, state: State = Depends(get_state)) -> Pinned:
    # An ``mcp`` token only reaches /mcp, so it can't read: the stricter reading of "anything else".
    if device_scope(request) == "mcp":
        raise ApiError(403, "wrong_scope", "This token is for June's tools only")
    return state.pinned.view()


@router.patch("/settings/pinned", response_model=Pinned, **OUT)
async def patch_pinned(body: PinnedPatch, request: Request, state: State = Depends(get_state)) -> Pinned:
    """From an ``app`` device, applied at once. From any other device each changed text becomes a ``pinned.write``
    proposal (the whole new text, the change marked) and the answer lists what waits. An ``mcp`` device never sees
    the text itself, only that proposals wait."""
    scope = device_scope(request)
    edits = {name: text for name in ("profile", "instructions") if (text := getattr(body, name)) is not None}
    if scope == "app":
        state.pinned.owner_edit(edits)
        return state.pinned.view()
    from ..pinned import clean  # check every text before any proposal is made: a failed request changes nothing

    cleaned = {name: clean(name, text) for name, text in edits.items()}
    for name, text in cleaned.items():
        await state.pinned.propose(name, text, by="mcp" if scope == "mcp" else "a read-only device")
    return state.pinned.view(seen=scope != "mcp")

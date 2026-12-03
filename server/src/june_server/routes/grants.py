"""Grants (contract 0.10): the approvals that cover more than one action, and ending one."""

from fastapi import APIRouter, Depends, Response

from ..deps import get_state
from ..errors import ApiError
from ..state import State

# Served now, and left out of the OpenAPI schema until contract 0.10 (PR 124) is on main and lists them
# (tests/test_contract_doc.py checks the schema against docs/api.md). Then drop ``include_in_schema``.
router = APIRouter(tags=["Actions and drafts"], include_in_schema=False)


@router.get("/grants")
async def grants(state: State = Depends(get_state)) -> list[dict]:
    """The grants still in force, newest first."""
    return [grant.api() for grant in state.grants.active()]


@router.delete("/grants/{grant_id}", status_code=204)
async def end_grant(grant_id: str, state: State = Depends(get_state)) -> Response:
    """It ends at once. A token is enough: it only takes power away."""
    if not state.grants.revoke(grant_id, by="app"):
        raise ApiError(404, "not_found", "No grant in force by that id")
    return Response(status_code=204)

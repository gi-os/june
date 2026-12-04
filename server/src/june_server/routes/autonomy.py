"""Autonomy (contract 0.10): how much June does on her own, per group of actions. The logic is in ``autonomy.py``."""

from fastapi import APIRouter, Depends, Request

from ..autonomy import AutonomyPatch, AutonomyService, AutonomyView, Changed
from ..errors import ApiError
from .proposals import approver

# Served now, and left out of the OpenAPI schema until contract 0.10 (PR 124) is on main and lists them
# (tests/test_contract_doc.py checks the schema against docs/api.md). Then drop ``include_in_schema``.
router = APIRouter(tags=["Autonomy"], include_in_schema=False)


def service(request: Request) -> AutonomyService:
    """The server's one service (made with the app): it keeps the proposal a looser change waits on."""
    found = getattr(request.app.state, "autonomy_service", None)
    if found is None:
        raise ApiError(503, "unavailable", "June's autonomy settings aren't available on this server")
    return found


@router.get("/settings/autonomy", response_model=AutonomyView, response_model_exclude_none=True)
def autonomy(found: AutonomyService = Depends(service)) -> AutonomyView:
    return found.view()


@router.patch("/settings/autonomy", response_model=Changed, response_model_exclude_none=True)
def change_autonomy(body: AutonomyPatch, request: Request, found: AutonomyService = Depends(service)) -> Changed:
    """What makes June do less applies at once. What makes her do more comes back as a ``policy.change`` proposal."""
    who = approver(request)
    return found.patch(body, by=(who.name if who and who.name else "app"))

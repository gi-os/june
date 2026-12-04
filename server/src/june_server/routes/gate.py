"""The gate (contract 0.10): what it is doing now, its log, and pausing and resuming it.

``GET /gate`` and ``GET /gate/audit``: any token that may read may call them (an ``app`` or a ``read`` device); an ``mcp``
token is refused like everywhere under ``/v1``. ``POST /gate/pause`` and ``POST /gate/resume`` need an ``app`` token: pausing
only takes power away, and resuming waits for the owner's key (``gate_service.py``)."""

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from ..deps import OUT, get_state
from ..errors import ApiError
from ..gate_service import GateService, Resumed
from ..gate_view import AuditPage, GateView, audit_page, gate_view
from ..models import Body
from ..state import State
from .proposals import approver, sentinel_of

router = APIRouter(tags=["The gate"])


class PauseBody(Body):
    why: str | None = Field(None, max_length=2000)


def service(request: Request) -> GateService:
    """The server's one gate service (made with the app)."""
    return request.app.state.gate_service


@router.get("/gate", response_model=GateView, **OUT)
def gate(request: Request, state: State = Depends(get_state)) -> GateView:
    return gate_view(sentinel_of(request, state), request.app.state.devices, state.settings.actions.currency)


@router.get("/gate/audit", response_model=AuditPage, **OUT)
def audit(
    request: Request, before: int | None = Query(None, ge=1), limit: int = Query(50, ge=1, le=200), state: State = Depends(get_state),
) -> AuditPage:
    """The log, newest first: ``limit`` lines (50, at most 200) with a ``seq`` below ``before``."""
    try:
        return audit_page(sentinel_of(request, state), before, limit, state.settings.actions.currency)
    except OSError:
        raise ApiError(503, "unavailable", "June can't read her log right now.") from None


@router.post("/gate/pause", response_model=GateView, **OUT)
def pause(request: Request, body: PauseBody | None = None, found: GateService = Depends(service)) -> GateView:
    """Pause June: a running task stops before its next step. It needs no signature. Already paused: the gate as it is."""
    who = approver(request)
    return found.pause((body.why if body else None) or "", by=who.name if who and who.name else "app", device=who.device_id if who and who.device_id else "")


@router.post("/gate/resume", response_model=Resumed, **OUT)
def resume(found: GateService = Depends(service)) -> Resumed:
    """Ask to lift the pause: the gate, still paused, and a ``policy.change`` the owner approves with the key."""
    return found.resume()

"""The gate (contract 0.10): what it is doing now, and its log. The read side: ``GET /gate`` and ``GET /gate/audit``.

Pause and resume are not here. Any token that may read may call these (an ``app`` or a ``read`` device); an ``mcp`` token is
refused like everywhere under ``/v1``."""

from fastapi import APIRouter, Depends, Query, Request

from ..deps import OUT, get_state
from ..errors import ApiError
from ..gate_view import AuditPage, GateView, audit_page, gate_view
from ..state import State
from .proposals import sentinel_of

router = APIRouter(tags=["The gate"])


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

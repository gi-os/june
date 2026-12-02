"""Pairing and status."""

from fastapi import APIRouter, Depends, Request, Response

from .. import __version__, sample
from ..config import Settings
from ..deps import OUT, bearer_token, get_settings
from ..models import PairBody, PairResult, Status

open_router = APIRouter(tags=["Pairing and status"])
router = APIRouter(tags=["Pairing and status"])


@open_router.post("/pair", response_model=PairResult, **OUT)
def pair(body: PairBody, request: Request) -> PairResult:
    where = request.client.host if request.client else ""
    token = request.app.state.devices.pair(body.code, body.device_name, where)
    return PairResult(token=token)


@router.delete("/pair", status_code=204, response_class=Response)
def unpair(request: Request) -> None:
    """Forget the token that makes this call. It stops working at once."""
    request.app.state.devices.revoke(bearer_token(request.headers.get("authorization")))


@router.get("/status", response_model=Status, **OUT)
def status(request: Request, settings: Settings = Depends(get_settings)) -> Status:
    if settings.source is None:
        # No config file: a laptop trying the server out. Show sample machines.
        return sample.status(__version__, settings)
    return request.app.state.probes.status(__version__)

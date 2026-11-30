"""Pairing and status."""

from fastapi import APIRouter, Depends, Request

from .. import __version__, sample
from ..config import Settings
from ..deps import OUT, get_settings
from ..models import PairBody, PairResult, Status

open_router = APIRouter(tags=["Pairing and status"])
router = APIRouter(tags=["Pairing and status"])


@open_router.post("/pair", response_model=PairResult, **OUT)
def pair(body: PairBody, request: Request) -> PairResult:
    token = request.app.state.devices.pair(body.code, body.device_name)
    return PairResult(token=token)


@router.get("/status", response_model=Status, **OUT)
def status(settings: Settings = Depends(get_settings)) -> Status:
    return sample.status(__version__, settings)

"""Pairing and status."""

from fastapi import APIRouter, Depends, Request, Response

from .. import CONTRACT_VERSION, __version__, sample, signing
from ..config import Settings
from ..deps import OUT, bearer_token, get_settings
from ..models import PairBody, PairResult, Status

open_router = APIRouter(tags=["Pairing and status"])
router = APIRouter(tags=["Pairing and status"])


@open_router.post("/pair", response_model=PairResult, **OUT)
def pair(body: PairBody, request: Request) -> PairResult:
    """Trade the pairing code for a token. With ``keys``, the device signs its approvals; a new ``app`` device that
    signs waits for one you already use to let it in, unless none signs yet (then the code is the proof)."""
    keys = signing.keys_from(body.keys)
    devices = request.app.state.devices
    where = request.client.host if request.client else ""
    token = devices.pair(body.code, body.device_name, where, scope=body.scope, keys=keys)
    record = devices.record(token)
    proposal_id = None
    if keys and record["scope"] == "app" and not record["let_in"]:
        proposal_id = signing.ask_to_let_in(request.app.state.june.proposals, devices, record).id
    return PairResult(
        token=token, device_id=record["id"], scope=record["scope"],
        can_approve=devices.can_approve(devices.record(token)), proposal_id=proposal_id,
    )


@router.delete("/pair", status_code=204, response_class=Response)
def unpair(request: Request) -> None:
    """Forget the token that makes this call. It stops working at once."""
    request.app.state.devices.revoke(bearer_token(request.headers.get("authorization")))


@router.get("/status", response_model=Status, **OUT)
def status(request: Request, settings: Settings = Depends(get_settings)) -> Status:
    if settings.source is None:
        # No config file: a laptop trying the server out. Show sample machines.
        found = sample.status(__version__, settings)
    else:
        found = request.app.state.probes.status(__version__)
    return found.model_copy(update={"contract": CONTRACT_VERSION})

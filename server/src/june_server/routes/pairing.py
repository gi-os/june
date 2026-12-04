"""Pairing and status."""

from fastapi import APIRouter, Depends, Request, Response

from .. import CONTRACT_VERSION, __version__, sample, signing
from ..config import Settings
from ..deps import OUT, bearer_token, get_settings
from ..errors import ApiError
from ..models import PairBody, PairResult, Status
from ..web import access as web
from .proposals import came_privately

open_router = APIRouter(tags=["Pairing and status"])
router = APIRouter(tags=["Pairing and status"])


@open_router.post("/pair", response_model=PairResult, **OUT)
def pair(body: PairBody, request: Request, response: Response) -> PairResult:
    """Trade the pairing code for a token. With ``keys``, the device signs its approvals; a new ``app`` device that
    signs waits for one you already use to let it in, unless none signs yet (then the code is the proof).
    A browser (``client: web``) gets a session cookie instead of a token, and makes its passkey next.

    The code is the only proof, so it must not cross a network anyone could read: the request has to come over
    https, from this machine or over Tailscale, as an approval does (contract, Basics). That is checked first, before
    the code, so a refused request spends no guess and says nothing about whether the code was right."""
    if not came_privately(request):
        raise ApiError(403, "forbidden", "Pairing needs Tailscale, https or this machine")
    if body.client == "web":
        return _pair_browser(body, request, response)
    keys = signing.keys_from(body.keys)
    devices = request.app.state.devices
    where = request.client.host if request.client else ""
    token = devices.pair(body.code, body.device_name, where, scope=body.scope, keys=keys)
    record = devices.record(token)
    proposal_id = None
    if record["scope"] == "app" and not record["let_in"]:
        proposal_id = signing.ask_to_let_in(request.app.state.june.proposals, devices, record).id
    return PairResult(
        token=token, device_id=record["id"], scope=record["scope"],
        can_approve=devices.can_approve(devices.record(token)), proposal_id=proposal_id,
    )


def _pair_browser(body: PairBody, request: Request, response: Response) -> PairResult:
    """A browser pairs: no token in the answer, a session cookie instead. It can't approve until it has a passkey
    (``POST /web/passkey``) and, if a device that signs is already paired, until that device lets it in."""
    web.same_site(request)
    web.needs_place(request)  # passkeys need the https address (or localhost): pairing here would lead nowhere
    if body.scope not in ("app", "read"):
        raise ApiError(422, "invalid_request", "A browser pairs as app or read")
    if body.keys is not None:
        raise ApiError(422, "invalid_request", "A browser has a passkey, not keys")
    devices = request.app.state.devices
    where = request.client.host if request.client else ""
    token = devices.pair(body.code, body.device_name, where, scope=body.scope, client="web")
    record = devices.record(token)
    # The token is never given out: only its hash is kept, and nothing can use it. The browser has the cookie.
    del token
    web.set_cookie(response, request.app.state.web_sessions.start(record["id"]))
    return PairResult(device_id=record["id"], scope=record["scope"], can_approve=False)


@router.delete("/pair", status_code=204, response_class=Response)
def unpair(request: Request) -> Response:
    """Forget the token that makes this call. It stops working at once. A browser is unpaired the same way: its
    session and its passkey end at once."""
    token = bearer_token(request.headers.get("authorization"))
    done = Response(status_code=204)
    if token:
        request.app.state.devices.revoke(token)
        return done
    device = web.web_device(request)
    if device is not None:
        request.app.state.devices.revoke_id(device["id"], by=device.get("device_name") or "itself", actor=device["id"])
        request.app.state.web_sessions.end_device(device["id"])
    web.clear_cookie(done)
    return done


@router.get("/status", response_model=Status, **OUT)
def status(request: Request, settings: Settings = Depends(get_settings)) -> Status:
    if settings.source is None:
        # No config file: a laptop trying the server out. Show sample machines.
        found = sample.status(__version__, settings)
    else:
        found = request.app.state.probes.status(__version__)
    return found.model_copy(update={"contract": CONTRACT_VERSION})

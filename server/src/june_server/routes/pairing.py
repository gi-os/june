"""Pairing and status."""

from fastapi import APIRouter, Depends, Request, Response

from .. import CONTRACT_VERSION, __version__, sample, signing, waiting
from ..config import Settings
from ..deps import OUT, bearer_token, get_settings
from ..errors import ApiError
from ..models import PairBody, PairResult, PairStatus, Status
from ..web import access as web
from .proposals import came_privately

open_router = APIRouter(tags=["Pairing and status"])
router = APIRouter(tags=["Pairing and status"])


@open_router.post("/pair", response_model=PairResult, **OUT)
def pair(body: PairBody, request: Request, response: Response) -> PairResult:
    """Trade the pairing code for a token. With ``keys``, the device signs its approvals. While a device that signs is
    paired, a new device of any kind waits (``waiting: true``): its token opens nothing but ``GET /pair`` until the owner
    approves it, and it has no request to follow (the owner's phone gets the request). With no device that signs yet the
    code is the proof. A browser (``client: web``) gets a session cookie instead of a token, and makes its passkey next.

    The code is the only proof, so it must not cross a network anyone could read: the request has to come over
    https, from this machine or over Tailscale, as an approval does (contract, Basics). That is checked first, before
    the code, so a refused request spends no guess and says nothing about whether the code was right."""
    if not came_privately(request):
        raise ApiError(403, "forbidden", "Pairing needs Tailscale, https or this machine")
    if body.client == "web":
        if request.scope.get("june_home"):  # the home Wi-Fi listener serves the app only (contract: Home Wi-Fi)
            raise ApiError(403, "forbidden", "Use the June app at home, or Tailscale for a browser")
        return _pair_browser(body, request, response)
    keys = signing.keys_from(body.keys)
    devices = request.app.state.devices
    where = request.client.host if request.client else ""
    token = devices.pair(body.code, body.device_name, where, scope=body.scope, keys=keys, reached=_reached(request))
    record = devices.record(token)
    if record["held"]:
        signing.ask_to_let_in(request.app.state.june.proposals, devices, record)  # for the owner's phones, not for this device
    return PairResult(
        token=token, device_id=record["id"], scope=record["scope"],
        can_approve=devices.can_approve(devices.record(token)), waiting=True if record["held"] else None,
    )


def _reached(request: Request) -> str:
    if request.scope.get("june_home"):  # the home Wi-Fi listener (home_listener.HOME): known from the listener, never a header
        return "home Wi-Fi"
    return waiting.reached_by(
        request.url.scheme, request.client.host if request.client else None, request.headers,
        waiting.public_hosts(request.app.state.settings), waiting.tailnet_names(request.app.state.settings),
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
    token = devices.pair(body.code, body.device_name, where, scope=body.scope, client="web", reached=_reached(request))
    record = devices.record(token)
    # The token is never given out: only its hash is kept, and nothing can use it. The browser has the cookie.
    del token
    web.set_cookie(response, request.app.state.web_sessions.start(record["id"]))
    return PairResult(device_id=record["id"], scope=record["scope"], can_approve=False, waiting=True if record["held"] else None)


@open_router.get("/pair", response_model=PairStatus, **OUT)
def pair_status(request: Request) -> PairStatus:
    """The calling device's own status, and nothing else: ``waiting`` until the owner decides (with when the wait ends and
    its check code), ``approved``, or ``denied`` or ``expired`` for a device that was removed (the last fifty are
    remembered). The one route a device that waits, or was turned down, may call, whatever its scope. Not behind
    ``require_device``: that one turns such devices away."""
    devices = request.app.state.devices
    token = bearer_token(request.headers.get("authorization"))
    value = token or web.cookie(request)
    record = devices.record(token) if token else web.web_device(request)
    if record is not None:
        standing = devices.standing_of(record)  # a device whose hour is over is removed here, and told so below
        if standing != "ended":
            ends = record["wait_until"] if record["held"] else (record.get("approved_at") or record["paired_at"])
            return PairStatus(
                state="waiting" if record["held"] else "approved", ends_at=_moment(ends), name=record["device_name"],
                check_code=record.get("check_code"),
            )
    found = devices.ended(value)
    if found is None:
        raise ApiError(401, "unauthorized", "Missing or unknown device token", headers={"WWW-Authenticate": "Bearer"})
    return PairStatus(state=found["state"], ends_at=_moment(found["at"]), name=found["name"])


def _moment(stamp: str):
    import datetime as dt  # a time that can't be read is now: the status always answers

    try:
        return dt.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return dt.datetime.now().astimezone()


@router.delete("/pair", status_code=204, response_class=Response)
def unpair(request: Request) -> Response:
    """Forget the token that makes this call. It stops working at once. A browser is unpaired the same way: its
    session and its passkey end at once. A device that waits for its owner's OK may do this too, for itself: it is removed as a
    denial removes it (its status says ``denied``, the request on the owner's phones is withdrawn), and the gate's log says it
    was its own doing."""
    token = bearer_token(request.headers.get("authorization"))
    done = Response(status_code=204)
    devices = request.app.state.devices
    device = devices.record(token) if token else web.web_device(request)
    if device is not None and device["held"]:
        devices.revoke_id(device["id"], because="denied", by=device.get("device_name") or "itself", actor=device["id"])
        if not token:
            web.clear_cookie(done)
        return done
    if token:
        devices.revoke(token)
        return done
    if device is not None:
        devices.revoke_id(device["id"], by=device.get("device_name") or "itself", actor=device["id"])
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

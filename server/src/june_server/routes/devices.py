"""Devices: every phone, tablet or program that holds a token, and what it may do (contract 0.10)."""

import datetime as dt

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.convertors import Convertor, register_url_convertor

from .. import signing
from ..devices import signs
from ..deps import OUT, bearer_token, calling_device
from ..errors import ApiError, not_found
from ..models import Device, DeviceKeys, DevicePasskey

router = APIRouter(tags=["Devices"])


class DeviceId(Convertor):
    """Only a device id (``dev_…``) matches ``/devices/{device_id}``, so ``/devices/push`` and ``/devices/keys``
    reach their own routes whatever order the routers are in."""

    regex = "dev_[A-Za-z0-9_-]+"

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("device_id", DeviceId())


def shown(devices, record: dict, me: dict | None) -> Device:
    """A device as the app sees it: never its keys or its token. A device that waits shows ``waiting``, and its request
    only to the owner's other devices (``me`` is who asks): it follows nothing itself."""
    return Device(
        id=record["id"],
        name=record["device_name"] or "Device",
        scope=record["scope"],
        paired_at=_time(record["paired_at"]) or dt.datetime.now().astimezone(),
        last_seen_at=_time(record["last_seen"]),
        signs=bool(record.get("keys")) or (record.get("client") == "web" and signs(record)),  # a browser: its passkey
        can_approve=devices.can_approve(record),
        this_device=True if me and me["id"] == record["id"] else None,
        proposal_id=None if me and me["id"] == record["id"] and record["held"] else (record.get("waiting_on") if not record.get("let_in") else None),
        waiting=True if record["held"] else None,
        client="web" if record.get("client") == "web" else None,  # left out: ios
        passkey=_passkey(record.get("passkey")),
    )


def _passkey(passkey: dict | None) -> DevicePasskey | None:
    if not passkey:
        return None
    return DevicePasskey(fingerprint=passkey["fingerprint"], provider=passkey.get("provider"))


def _time(text: str) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
    return moment.replace(second=0) if moment else None  # to the minute


@router.get("/devices", response_model=list[Device], **OUT)
def devices(request: Request) -> list[Device]:
    registry, me = request.app.state.devices, calling_device(request)
    return [shown(registry, record, me) for record in registry.records()]


@router.put("/devices/keys", response_model=Device, **OUT)
def add_keys(body: DeviceKeys, request: Request) -> Device:
    """Keys for a device that has none, sent once. Taken at once if no device signs yet; otherwise the
    device waits for one that signs to let it in. A device that waits for its owner's OK may send only the keys it paired
    with: that changes nothing, and the answer is its status (``GET /pair``). Other keys are refused like any route."""
    registry = request.app.state.devices
    if (calling_device(request) or {}).get("client") == "web":
        raise ApiError(409, "conflict", "A browser's passkey is its key.")
    keys = signing.keys_from(body)
    token = bearer_token(request.headers.get("authorization")) or ""
    if registry.is_waiting(token):
        if (registry.record(token) or {}).get("keys") != keys:
            raise ApiError(403, "not_approved", signing.WAITING)
        from .pairing import pair_status  # the same answer as GET /pair

        return JSONResponse(pair_status(request).model_dump(mode="json", exclude_none=True))  # type: ignore[return-value]
    waiting = (registry.record(token) or {}).get("waiting_on")
    record = registry.set_keys(token, keys)
    if waiting:  # a let-in asked without keys: the new one shows them, so the old one can't be approved
        request.app.state.june.proposals.expire(waiting)
    if record["scope"] == "app" and not record["let_in"]:
        signing.ask_to_let_in(request.app.state.june.proposals, registry, record)
        record = registry.record(token)
    return shown(registry, record, record)


@router.delete("/devices/{device_id:device_id}", status_code=204, response_class=Response)
def unpair(device_id: str, request: Request) -> None:
    """Unpair a device. It only takes power away, so any app device may unpair any other."""
    me = calling_device(request) or {}  # who asked: its name and id go in the gate's log
    if request.app.state.devices.revoke_id(device_id, by=me.get("device_name") or "app", actor=me.get("id") or "") is None:
        raise not_found("Device")

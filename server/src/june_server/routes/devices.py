"""Devices: every phone, tablet or program that holds a token, and what it may do (contract 0.10)."""

import datetime as dt

from fastapi import APIRouter, Request, Response
from starlette.convertors import Convertor, register_url_convertor

from .. import signing
from ..deps import OUT, calling_device
from ..errors import not_found
from ..models import Device, DeviceKeys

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
    """A device as the app sees it: never its keys or its token."""
    return Device(
        id=record["id"],
        name=record["device_name"] or "Device",
        scope=record["scope"],
        paired_at=_time(record["paired_at"]) or dt.datetime.now().astimezone(),
        last_seen_at=_time(record["last_seen"]),
        signs=bool(record.get("keys")),
        can_approve=devices.can_approve(record),
        this_device=True if me and me["id"] == record["id"] else None,
        proposal_id=record.get("waiting_on") if not record.get("let_in") else None,
    )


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
    device waits for one that signs to let it in."""
    registry = request.app.state.devices
    keys = signing.keys_from(body)
    token = request.headers.get("authorization", "").partition(" ")[2].strip()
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
    if request.app.state.devices.revoke_id(device_id) is None:
        raise not_found("Device")

"""On the phone: what the server asks the phone to do (docs/api.md, "On the phone")."""

from fastapi import APIRouter, Depends, Request, Response

from ..deps import OUT, bearer_token, get_state
from ..errors import ApiError
from ..models import PhoneTask, PhoneTaskReport
from ..state import State

router = APIRouter(tags=["On the phone"])


def device_key(request: Request, state: State) -> str:
    key = request.app.state.devices.key_of(bearer_token(request.headers.get("authorization")) or "")
    if key is None:  # the token was checked already: it can only be one that was taken back meanwhile
        raise ApiError(401, "unauthorized", "Missing or unknown device token", headers={"WWW-Authenticate": "Bearer"})
    return key


@router.get("/phone/tasks", response_model=list[PhoneTask], **OUT)
def tasks(request: Request, state: State = Depends(get_state)) -> list[dict]:
    key = device_key(request, state)
    state.phone.polled(key)  # an app that asks for its tasks is one that does them (see PhoneTasks.eligible)
    return state.phone.waiting(key)  # what was given to this device, whoever is newest now


@router.post("/phone/tasks/{task_id}", status_code=204, response_class=Response)
def report(task_id: str, body: PhoneTaskReport, request: Request, state: State = Depends(get_state)) -> None:
    state.phone.report(device_key(request, state), task_id, body.status, body.external_id, body.error)

"""Notifications: the phone's push token, what June may notify about, and quiet hours."""

from fastapi import APIRouter, Depends, Request, Response

from ..deps import OUT, bearer_token, get_state
from ..errors import ApiError, not_found
from ..push import NotificationPatch, NotificationSettings, PushRegistration
from ..state import State

router = APIRouter(tags=["Notifications"])


@router.put("/devices/push", status_code=204, response_class=Response)
def register_push(body: PushRegistration, request: Request, state: State = Depends(get_state)) -> None:
    """The push token belongs to the paired device that sends it. Sending it again replaces it."""
    token = bearer_token(request.headers.get("authorization"))
    # Checked again where it is stored, together with unpairing: a phone unpaired meanwhile gets no push token kept.
    if not request.app.state.devices.while_known(token, lambda: state.notifier.store.register(token, body.token, body.environment, body.fetches)):
        raise ApiError(401, "unauthorized", "Missing or unknown device token", headers={"WWW-Authenticate": "Bearer"})


@router.delete("/devices/push", status_code=204, response_class=Response)
def forget_push(request: Request, state: State = Depends(get_state)) -> None:
    state.notifier.store.unregister(bearer_token(request.headers.get("authorization")))


@router.get("/notifications", response_model=NotificationSettings, **OUT)
def notification_settings(state: State = Depends(get_state)) -> NotificationSettings:
    return state.notifier.store.settings


@router.patch("/notifications", response_model=NotificationSettings, **OUT)
def change_notification_settings(body: NotificationPatch, state: State = Depends(get_state)) -> NotificationSettings:
    return state.notifier.store.patch(body)


# Not in the schema until the 0.10 text is on main (docs/api.md, "Private notifications"): the words of a private push,
# for the phone's notification extension. Kept at home for 24 hours.
@router.get("/notifications/{notification_id}", include_in_schema=False)
def notification_words(notification_id: str, request: Request, state: State = Depends(get_state)) -> dict:
    # Only a paired device with a push registration (the phone these words were sent for): anything else is a 404, whatever
    # token it came with.
    found = state.notifier.words.get(notification_id) if state.notifier.may_fetch(bearer_token(request.headers.get("authorization"))) else None
    if found is None:
        raise not_found("Notification")
    return found

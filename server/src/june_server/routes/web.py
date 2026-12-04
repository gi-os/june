"""The web client's own routes (contract 0.11, Web client): its passkey, and signing in and out.

Pairing a browser is ``POST /pair`` with ``client: web`` (routes/pairing.py). These routes check the session
themselves, not through ``require_device``: a ``read`` browser may use them too, to make its passkey and sign in
again, and two of them need no sign-in at all. Every one that isn't a ``GET`` must come from the web client itself
(``X-June: 1`` and its own ``Origin``), signed in or not.
"""

from fastapi import APIRouter, Request, Response

from ..devices import TOO_LATE
from ..errors import ApiError
from ..intents import b64url
from ..models import Device, PasskeyBody, SessionBody
from .. import signing
from ..web import access, webauthn
from ..web.approve import COPIED, refusal
from .devices import shown

# Served now, and left out of the OpenAPI schema until contract 0.11 (PR 139) is on main and lists them
# (tests/test_contract_doc.py checks the schema against docs/api.md). Then drop ``include_in_schema``.
router = APIRouter(prefix="/web", tags=["Web client"], include_in_schema=False)

TIMEOUT_MS = 5 * 60 * 1000  # a challenge is good for 5 minutes


def _sessions(request: Request):
    return request.app.state.web_sessions


@router.post("/passkey/options")
def passkey_options(request: Request) -> dict:
    """Options for ``navigator.credentials.create()``: this browser's one passkey."""
    device = access.signed_in(request)
    where = access.needs_place(request)
    registry, sessions = request.app.state.devices, _sessions(request)
    if device.get("passkey"):
        raise ApiError(409, "conflict", "This browser already has a passkey.")
    if not registry.may_enroll(device):
        raise ApiError(409, "conflict", TOO_LATE)
    name = device.get("device_name") or "Browser"
    taken = [record["passkey"] for record in registry.records() if record.get("passkey")]
    return {
        "rp": {"id": where.rp_id, "name": "June"},
        "user": {"id": b64url(sessions.user_id()), "name": name, "displayName": name},
        "challenge": sessions.challenge("create", device["id"]),
        "pubKeyCredParams": [{"type": "public-key", "alg": alg} for alg in webauthn.ALGORITHMS],
        "timeout": TIMEOUT_MS,
        "excludeCredentials": [
            {"type": "public-key", "id": passkey["credential_id"], **({"transports": passkey["transports"]} if passkey.get("transports") else {})}
            for passkey in taken
        ],
        "authenticatorSelection": {"residentKey": "required", "userVerification": "required"},
        "attestation": "none",
    }


@router.post("/passkey", response_model=Device, response_model_exclude_none=True)
def passkey(body: PasskeyBody, request: Request) -> Device:
    """Keep this browser's passkey, once it passes the contract's checks. If a device that signs is already paired,
    this browser waits for it to let it in (a ``device.add`` proposal)."""
    device = access.signed_in(request)
    where = access.needs_place(request)
    registry = request.app.state.devices
    if device.get("passkey"):
        raise ApiError(409, "conflict", "This browser already has a passkey.")
    if not registry.may_enroll(device):
        raise ApiError(409, "conflict", TOO_LATE)
    response = body.credential.get("response") if isinstance(body.credential, dict) else None
    try:
        raw = webauthn.unb64url((response or {}).get("clientDataJSON"))
    except (ValueError, TypeError):
        raise ApiError(403, "bad_signature", "That passkey answer can't be read.") from None
    challenge = webauthn.challenge_of(raw)
    if not _sessions(request).take("create", challenge, device["id"]):
        raise ApiError(403, "bad_signature", "That passkey request ran out. Try again.")
    try:
        made = webauthn.check_registration(body.credential, challenge=challenge, origin=where.origin, rp_id=where.rp_id)
    except webauthn.Refused as problem:
        raise refusal(problem) from None
    record = registry.set_passkey(device["id"], made.kept())
    if record["held"] or (record["scope"] == "app" and not record["let_in"]):
        signing.ask_to_let_in(request.app.state.june.proposals, registry, record)
        record = registry.by_id(device["id"]) or record
    return shown(registry, record, record)


@router.post("/session/options")
def session_options(request: Request) -> dict:
    """Options for ``navigator.credentials.get()``, to sign in again. No sign-in needed; nothing about you in it."""
    access.same_site(request)
    where = access.needs_place(request)
    return {
        "challenge": _sessions(request).challenge("session"),
        "rpId": where.rp_id,
        "userVerification": "required",
        "timeout": TIMEOUT_MS,
    }


@router.post("/session", response_model=Device, response_model_exclude_none=True)
def sign_in(body: SessionBody, request: Request, response: Response) -> Device:
    """Sign in with a passkey: checked as an approval is, against a sign-in challenge. Sets the cookie."""
    access.same_site(request)
    where = access.needs_place(request)
    assertion = body.assertion.model_dump()
    try:
        challenge = webauthn.challenge_of(webauthn.unb64url(assertion["client_data_json"]))
    except ValueError:
        challenge = None
    if not _sessions(request).take("session", challenge):
        raise ApiError(403, "bad_signature", "That sign-in ran out. Try again.")
    registry = request.app.state.devices
    device = registry.by_passkey(assertion["credential_id"])
    if device is None:
        raise ApiError(403, "bad_signature", "That passkey isn't one of June's browsers. Pair this browser first.")
    if device["passkey"].get("stopped"):
        raise ApiError(403, "bad_signature", COPIED)
    if device["held"]:  # waiting for the owner's OK: nothing to sign in to
        raise ApiError(403, "not_approved", signing.WAITING)
    try:
        count = webauthn.check_assertion(
            assertion, device["passkey"], challenge=challenge, origin=where.origin, rp_id=where.rp_id, user_verified=True,
        )
    except webauthn.CopiedPasskey:
        access.copied(request.app, device)
        raise ApiError(403, "bad_signature", COPIED) from None
    except webauthn.Refused as problem:
        raise refusal(problem) from None
    if not registry.passkey_used(device["id"], count):
        access.copied(request.app, device)
        raise ApiError(403, "bad_signature", COPIED)
    access.set_cookie(response, _sessions(request).start(device["id"]))
    record = registry.by_id(device["id"]) or device
    return shown(registry, record, record)


@router.delete("/session", status_code=204, response_class=Response)
def sign_out(request: Request) -> Response:
    """Sign this browser out. It stays paired; ``DELETE /pair`` unpairs it. ``503`` if that couldn't be saved: the
    cookie stops working now either way, and trying again saves it."""
    value = access.cookie(request)
    if value:
        access.same_site(request)
        _sessions(request).end(value)
    done = Response(status_code=204)
    access.clear_cookie(done)
    return done

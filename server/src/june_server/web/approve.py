"""Approving from a browser (contract 0.11, Web client, Approving).

The browser signs the same bytes the phone does, through its passkey: the WebAuthn challenge is the SHA-256 of
those bytes, which the server rebuilds from its own intent and the body's decision and grant fields. In place of
0.10's check 4, ``webauthn.check_assertion`` runs the contract's five checks in order. Anything wrong is
``403 bad_signature``; a sign count that went backwards also stops the browser approving and puts a card on Today.
A browser never approves unsigned, whatever signed only says.
"""

from __future__ import annotations

from .. import clock, intents
from ..errors import ApiError
from ..signing import Approval
from . import webauthn

# What the browser is told when a check fails. The code is always bad_signature; the reason stays in the server.
WHY = {
    "credential": "That passkey isn't this browser's.",
    "type": "That passkey answer isn't for an approval.",
    "challenge": "That passkey answer is for something else. Look at the proposal again.",
    "origin": "That passkey answer came from another site.",
    "cross_origin": "That passkey answer came from inside another site.",
    "rp_id": "That passkey is for another site.",
    "user_present": "The passkey didn't check that you were there.",
    "user_verified": "This needs your passkey with a fingerprint, face or PIN.",
    "signature": "The passkey's signature doesn't match this proposal.",
}
COPIED = "This browser's passkey may have been copied, so it can't approve. Unpair it and pair it again."


def refusal(problem: webauthn.Refused) -> ApiError:
    return ApiError(403, "bad_signature", WHY.get(problem.reason, "That passkey answer can't be checked."))


def check_passkey(proposal, body, device: dict, devices, passkeys) -> Approval:
    """Checks 3 and 4 of an approval for a browser, then the grant: raise the error that applies, or say who approved."""
    intent = proposal.intent
    grant = body.grant or "once"
    name = device.get("device_name") or None
    if body.assertion is None:
        raise ApiError(403, "signature_required", "Approve with this browser's passkey.")
    if body.signature is not None:
        raise ApiError(403, "bad_signature", "A browser approves with its passkey, not a signature.")
    passkey = device.get("passkey")
    if not passkey:
        raise ApiError(403, "signature_required", "Make a passkey on this browser first.")
    if not device.get("let_in"):
        raise ApiError(403, "signature_required", "This browser can't approve yet. Let it in from a device you already use.")
    if passkey.get("stopped"):
        raise ApiError(403, "bad_signature", COPIED)
    if body.signed_with not in ("tap", "auth"):
        raise ApiError(403, "bad_signature", "Say which check was made: tap or auth.")
    if intent.tier == "auth" and body.signed_with != "auth":
        raise ApiError(403, "bad_signature", WHY["user_verified"])
    if passkeys is None:
        raise ApiError(403, "bad_signature", "Open June at its https address to approve.")
    signed = intents.signed_bytes(intent, body.decision, grant, body.grant_until, body.grant_cap)
    try:
        count = webauthn.check_assertion(
            body.assertion.model_dump(), passkey, challenge=webauthn.approval_challenge(signed),
            origin=passkeys.origin, rp_id=passkeys.rp_id, user_verified=body.signed_with == "auth",
        )
    except webauthn.CopiedPasskey:
        passkeys.copied(device)
        raise ApiError(403, "bad_signature", COPIED) from None
    except webauthn.Refused as problem:
        raise refusal(problem) from None
    if not devices.passkey_used(device["id"], count):  # another answer got there first with this count
        passkeys.copied(device)
        raise ApiError(403, "bad_signature", COPIED)
    if problem := intents.grant_problem(intent.kind, grant, body.grant_until, body.grant_cap, clock.now()):
        raise ApiError(422, "invalid_request", problem)
    return Approval(
        device["id"], name, body.signed_with, signature=body.assertion.signature, nonce=intent.nonce, grant=grant,
        grant_until=body.grant_until, grant_cap=body.grant_cap,
    )

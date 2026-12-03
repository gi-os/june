"""A phone that signs its approvals, as contract 0.10 says an app must (for tests that play the phone).

It makes its own two P-256 keys and signs the intent's fields plus the decision and the grant, as one
canonical JSON object written with ``json.dumps`` (the contract's Python recipe), not with the server's code.
"""

from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Phone:
    """An iPhone with June 0.10: a tap key and an auth key, made for this server."""

    def __init__(self) -> None:
        self.tap = ec.generate_private_key(ec.SECP256R1())
        self.auth = ec.generate_private_key(ec.SECP256R1())

    def keys(self) -> dict:
        def point(key) -> str:
            return b64url(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))

        return {"tap": point(self.tap), "auth": point(self.auth)}

    def sign(self, intent: dict, decision: str = "approve", key: str = "auth", **grant) -> str:
        fields = {**intent, "decision": decision, "grant": grant.pop("grant", "once"), **grant}
        message = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        der = getattr(self, key).sign(message, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def signed_approval(client, proposal_id: str, code: str) -> object:
    """Approve with a phone that signs: one is paired on ``client``'s server the first time (the first phone
    that signs is let in at once), then it signs the intent the server shows."""
    phone = getattr(client, "signing_phone", None)
    if phone is None:
        phone = Phone()
        paired = client.post("/v1/pair", json={"code": code, "device_name": "Signing phone", "keys": phone.keys()}).json()
        phone.token = paired["token"]
        client.signing_phone = phone
    auth = {"Authorization": f"Bearer {phone.token}"}
    seen = client.get(f"/v1/proposals/{proposal_id}", headers=auth).json()
    body = {"decision": "approve", "revision": seen["revision"], "signature": phone.sign(seen["intent"]), "signed_with": "auth", "grant": "once"}
    return client.post(f"/v1/proposals/{proposal_id}", json=body, headers=auth)

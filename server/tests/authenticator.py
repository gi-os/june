"""A passkey in software, for tests that play a browser (contract 0.11, Web client).

It makes its own key (ES256, Ed25519 or RS256), answers ``navigator.credentials.create()`` with a
``RegistrationResponseJSON`` and ``navigator.credentials.get()`` with an ``Assertion``, as a browser and an
authenticator would together. It writes its own CBOR and its own client data, and never uses the server's code,
so a mistake on one side can't hide one on the other. Every field it signs can be bent, to test each refusal.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

ES256, EDDSA, RS256 = -7, -8, -257
UP, UV, AT = 0x01, 0x04, 0x40


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def cbor(value) -> bytes:
    """CBOR for what WebAuthn uses: whole numbers, bytes, text, lists and maps."""

    def head(major: int, number: int) -> bytes:
        if number < 24:
            return bytes([major << 5 | number])
        for info, size, form in ((24, 1, ">B"), (25, 2, ">H"), (26, 4, ">I"), (27, 8, ">Q")):
            if number < 1 << (8 * size):
                return bytes([major << 5 | info]) + struct.pack(form, number)
        raise ValueError(number)

    if isinstance(value, bool):
        return bytes([0xF5 if value else 0xF4])
    if isinstance(value, int):
        return head(0, value) if value >= 0 else head(1, -1 - value)
    if isinstance(value, bytes):
        return head(2, len(value)) + value
    if isinstance(value, str):
        raw = value.encode()
        return head(3, len(raw)) + raw
    if isinstance(value, list):
        return head(4, len(value)) + b"".join(cbor(item) for item in value)
    if isinstance(value, dict):
        return head(5, len(value)) + b"".join(cbor(key) + cbor(item) for key, item in value.items())
    raise TypeError(type(value))


class Authenticator:
    """One passkey. ``counts``: whether its sign count goes up with each use (a synced passkey's stays 0)."""

    def __init__(self, alg: int = ES256, *, counts: bool = True, aaguid: bytes = bytes(16)) -> None:
        self.alg = alg
        if alg == ES256:
            self.key = ec.generate_private_key(ec.SECP256R1())
        elif alg == EDDSA:
            self.key = ed25519.Ed25519PrivateKey.generate()
        else:
            self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.credential_id = os.urandom(32)
        self.counts = counts
        self.count = 0
        self.aaguid = aaguid

    @property
    def id(self) -> str:
        return b64url(self.credential_id)

    def cose(self) -> bytes:
        public = self.key.public_key()
        if self.alg == ES256:
            numbers = public.public_numbers()
            return cbor({1: 2, 3: ES256, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})
        if self.alg == EDDSA:
            from cryptography.hazmat.primitives import serialization

            raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
            return cbor({1: 1, 3: EDDSA, -1: 6, -2: raw})
        numbers = public.public_numbers()
        return cbor({1: 3, 3: RS256, -1: numbers.n.to_bytes(256, "big"), -2: numbers.e.to_bytes(3, "big")})

    def fingerprint(self) -> str:
        return hashlib.sha256(self.cose()).hexdigest()

    def _sign(self, message: bytes) -> bytes:
        if self.alg == ES256:
            return self.key.sign(message, ec.ECDSA(hashes.SHA256()))
        if self.alg == EDDSA:
            return self.key.sign(message)
        return self.key.sign(message, padding.PKCS1v15(), hashes.SHA256())

    def _next_count(self, count: int | None) -> int:
        if count is not None:
            return count
        if self.counts:
            self.count += 1
        return self.count

    @staticmethod
    def client_data(kind: str, challenge: str, origin: str, cross_origin=None) -> bytes:
        data = {"type": kind, "challenge": challenge, "origin": origin}
        if cross_origin is not None:
            data["crossOrigin"] = cross_origin
        return json.dumps(data, separators=(",", ":")).encode()

    def create(
        self, options: dict, *, origin: str = "https://june.example", rp_id: str | None = None, flags: int = UP | UV,
        kind: str = "webauthn.create", cross_origin=None, challenge: str | None = None,
    ) -> dict:
        """``navigator.credentials.create()`` with these options, as ``toJSON()`` gives it."""
        rp_id = rp_id or options["rp"]["id"]
        count = self._next_count(None)
        attested = self.aaguid + len(self.credential_id).to_bytes(2, "big") + self.credential_id + self.cose()
        data = hashlib.sha256(rp_id.encode()).digest() + bytes([flags | AT]) + count.to_bytes(4, "big") + attested
        client = self.client_data(kind, challenge or options["challenge"], origin, cross_origin)
        return {
            "id": self.id, "rawId": self.id, "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client),
                "attestationObject": b64url(cbor({"fmt": "none", "attStmt": {}, "authData": data})),
                "transports": ["internal", "hybrid"],
            },
            "authenticatorAttachment": "platform", "clientExtensionResults": {},
        }

    def get(
        self, challenge: str, *, origin: str = "https://june.example", rp_id: str = "june.example", flags: int = UP | UV,
        kind: str = "webauthn.get", cross_origin=None, count: int | None = None, credential_id: str | None = None,
    ) -> dict:
        """``navigator.credentials.get()``, as the contract's ``Assertion``."""
        count = self._next_count(count)
        data = hashlib.sha256(rp_id.encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
        client = self.client_data(kind, challenge, origin, cross_origin)
        signature = self._sign(data + hashlib.sha256(client).digest())
        return {
            "credential_id": credential_id or self.id, "authenticator_data": b64url(data),
            "client_data_json": b64url(client), "signature": b64url(signature),
        }


def challenge_for(intent: dict, decision: str = "approve", **grant) -> str:
    """The approval challenge as a browser works it out: SHA-256 of the canonical bytes (the contract's Python recipe)."""
    fields = {**intent, "decision": decision, "grant": grant.pop("grant", "once"), **grant}
    message = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return b64url(hashlib.sha256(message).digest())

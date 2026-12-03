"""WebAuthn checks for the web client (contract 0.11, Web client): a passkey does in a browser what the
Secure Enclave keys do on the phone.

Written on ``cryptography`` rather than a WebAuthn library. June asks for no attestation (``attestation: none``),
so there are no certificate chains to check: what is left is a small part of CBOR, three kinds of COSE key, the
authenticator data's fixed layout, the client data's four fields and one signature. Each check below maps to a
numbered line of the contract, in its order, so a reader can hold one against the other.

Everything here raises ``Refused`` with a short ``reason`` (``origin``, ``rp_id``, ``signature``…). The routes turn
any of them into ``403 bad_signature``; tests read the reason to know which check caught it.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

from ..intents import b64url, unb64url

# COSE algorithm ids the server offers, in its order of preference (contract: ES256, Ed25519, RS256).
ES256, EDDSA, RS256 = -7, -8, -257
ALGORITHMS = (ES256, EDDSA, RS256)

# Authenticator data flags.
UP, UV, AT, ED = 0x01, 0x04, 0x40, 0x80

MOST_CBOR_DEPTH = 8
MOST_CREDENTIAL_ID = 1023  # the most WebAuthn allows
MOST_RSA_BITS = 8192

# What a passkey's AAGUID says about where it lives. Taken from the passkey providers' own published ids. With
# attestation "none" nothing proves it: it is a label for you, never a reason to trust a passkey more.
PROVIDERS = {
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": "iCloud Keychain",
    "dd4ec289-e01d-41c9-bb89-70fa845d4bf2": "iCloud Keychain",
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": "Google Password Manager",
    "adce0002-35bc-c60a-648b-0b25f1f05503": "Chrome on Mac",
    "08987058-cadc-4b81-b6e1-30de50dcbe96": "Windows Hello",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": "Windows Hello",
    "6028b017-b1d4-4c02-b4b3-afcdafc96bb2": "Windows Hello",
    "bada5566-a7aa-401f-bd96-45619a55120d": "1Password",
    "d548826e-79b4-db40-a3d8-11116f7e8349": "Bitwarden",
    "531126d6-e717-415c-9320-3d9aa6981239": "Dashlane",
    "53414d53-554e-4700-0000-000000000000": "Samsung Pass",
    "50726f74-6f6e-5061-7373-50726f746f6e": "Proton Pass",
    "fdb141b2-5d84-443e-8a35-4698c205a502": "KeePassXC",
}


class Refused(ValueError):
    """A WebAuthn answer that failed a check. ``reason`` names the check."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CopiedPasskey(Refused):
    """The sign count went backwards: the passkey may have been copied."""

    def __init__(self) -> None:
        super().__init__("sign_count")


# --- CBOR, the part WebAuthn uses (RFC 8949) ------------------------------------------------------


def cbor_decode(data: bytes, offset: int = 0, depth: int = 0) -> tuple[object, int]:
    """One CBOR item at ``offset``: whole numbers, byte and text strings, arrays, maps, true, false and null.
    Returns it and where it ends. Indefinite lengths, tags and floats are refused, as CTAP2 never sends them."""
    if depth > MOST_CBOR_DEPTH:
        raise Refused("cbor")
    if offset >= len(data):
        raise Refused("cbor")
    first = data[offset]
    major, info = first >> 5, first & 0x1F
    offset += 1
    if info < 24:
        value = info
    elif info in (24, 25, 26, 27):
        size = 1 << (info - 24)
        if offset + size > len(data):
            raise Refused("cbor")
        value = int.from_bytes(data[offset:offset + size], "big")
        offset += size
    else:
        raise Refused("cbor")  # reserved, or an indefinite length
    if major == 0:
        return value, offset
    if major == 1:
        return -1 - value, offset
    if major in (2, 3):
        if offset + value > len(data):
            raise Refused("cbor")
        raw = data[offset:offset + value]
        offset += value
        if major == 2:
            return bytes(raw), offset
        try:
            return raw.decode("utf-8"), offset
        except UnicodeDecodeError:
            raise Refused("cbor") from None
    if major == 4:
        if value > len(data) - offset:  # each item takes at least a byte
            raise Refused("cbor")
        items = []
        for _ in range(value):
            item, offset = cbor_decode(data, offset, depth + 1)
            items.append(item)
        return items, offset
    if major == 5:
        if value * 2 > len(data) - offset:
            raise Refused("cbor")
        found: dict = {}
        for _ in range(value):
            key, offset = cbor_decode(data, offset, depth + 1)
            if not isinstance(key, (int, str)) or isinstance(key, bool) or key in found:
                raise Refused("cbor")
            found[key], offset = cbor_decode(data, offset, depth + 1)
        return found, offset
    if major == 7 and info in (20, 21, 22):
        return {20: False, 21: True, 22: None}[info], offset
    raise Refused("cbor")  # tags, floats, other simple values


def cbor_whole(data: bytes) -> object:
    """CBOR that is exactly one item, with nothing after it."""
    value, end = cbor_decode(data)
    if end != len(data):
        raise Refused("cbor")
    return value


# --- COSE keys (RFC 9053) -------------------------------------------------------------------------


def cose_key(raw: bytes):
    """The public key in a COSE_Key, and its algorithm: ES256 on P-256, EdDSA on Ed25519 or RS256.
    Anything else, or a key that doesn't match its algorithm, is refused."""
    found = cbor_whole(raw)
    if not isinstance(found, dict):
        raise Refused("public_key")
    kty, alg = found.get(1), found.get(3)
    try:
        if alg == ES256 and kty == 2 and found.get(-1) == 1:
            x, y = found.get(-2), found.get(-3)
            if not (isinstance(x, bytes) and isinstance(y, bytes) and len(x) == 32 and len(y) == 32):
                raise Refused("public_key")
            return alg, ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + x + y)
        if alg == EDDSA and kty == 1 and found.get(-1) == 6:
            x = found.get(-2)
            if not (isinstance(x, bytes) and len(x) == 32):
                raise Refused("public_key")
            return alg, ed25519.Ed25519PublicKey.from_public_bytes(x)
        if alg == RS256 and kty == 3:
            n, e = found.get(-1), found.get(-2)
            if not (isinstance(n, bytes) and isinstance(e, bytes) and n and e):
                raise Refused("public_key")
            modulus, exponent = int.from_bytes(n, "big"), int.from_bytes(e, "big")
            if not 2048 <= modulus.bit_length() <= MOST_RSA_BITS or exponent < 3 or exponent % 2 == 0:
                raise Refused("public_key")
            return alg, rsa.RSAPublicNumbers(exponent, modulus).public_key()
    except (ValueError, UnsupportedAlgorithm) as problem:
        if isinstance(problem, Refused):
            raise
        raise Refused("public_key") from None  # not a point on the curve, say
    raise Refused("public_key")


def verify(public_key: bytes, signature: bytes, message: bytes) -> bool:
    """Whether ``signature`` over ``message`` verifies with this COSE key, by its own algorithm."""
    alg, key = cose_key(public_key)
    try:
        if alg == ES256:
            key.verify(signature, message, ec.ECDSA(hashes.SHA256()))  # DER, as authenticators send it
        elif alg == EDDSA:
            key.verify(signature, message)
        else:
            key.verify(signature, message, padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError):
        return False
    return True


def fingerprint(public_key: bytes) -> str:
    """What the owner compares when a browser is let in: SHA-256 of the passkey's public key in COSE form, hex."""
    return hashlib.sha256(public_key).hexdigest()


# --- authenticator data and client data -----------------------------------------------------------


@dataclass(frozen=True)
class AuthenticatorData:
    rp_id_hash: bytes
    flags: int
    sign_count: int
    aaguid: bytes | None = None
    credential_id: bytes | None = None
    public_key: bytes | None = None  # COSE, as the authenticator wrote it

    @property
    def user_present(self) -> bool:
        return bool(self.flags & UP)

    @property
    def user_verified(self) -> bool:
        return bool(self.flags & UV)


def authenticator_data(data: bytes) -> AuthenticatorData:
    """Read authenticator data: the rp id hash, the flags, the sign count, and when the AT flag is set the
    credential (AAGUID, id, public key). Extensions are read past and ignored. Nothing may follow."""
    if len(data) < 37:
        raise Refused("authenticator_data")
    rp_id_hash, flags, sign_count = data[:32], data[32], int.from_bytes(data[33:37], "big")
    offset = 37
    aaguid = credential_id = public_key = None
    if flags & AT:
        if len(data) < offset + 18:
            raise Refused("authenticator_data")
        aaguid = data[offset:offset + 16]
        size = int.from_bytes(data[offset + 16:offset + 18], "big")
        offset += 18
        if size == 0 or size > MOST_CREDENTIAL_ID or len(data) < offset + size:
            raise Refused("authenticator_data")
        credential_id = data[offset:offset + size]
        offset += size
        _, end = cbor_decode(data, offset)
        public_key, offset = data[offset:end], end
    if flags & ED:
        extensions, offset = cbor_decode(data, offset)
        if not isinstance(extensions, dict):
            raise Refused("authenticator_data")
    if offset != len(data):
        raise Refused("authenticator_data")
    return AuthenticatorData(rp_id_hash, flags, sign_count, aaguid, credential_id, public_key)


def client_data(raw: bytes, kind: str, challenge: str, origin: str) -> None:
    """The client data's ``type``, ``challenge`` (base64url) and ``origin``, and ``crossOrigin`` absent or false."""
    try:
        found = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refused("client_data") from None
    if not isinstance(found, dict) or found.get("type") != kind:
        raise Refused("type")
    said = found.get("challenge")
    if not isinstance(said, str) or not secrets.compare_digest(said.encode(), challenge.encode()):
        raise Refused("challenge")
    if found.get("origin") != origin:
        raise Refused("origin")
    if found.get("crossOrigin", False) is not False:
        raise Refused("cross_origin")


def challenge_of(raw: bytes) -> str | None:
    """The challenge a client data says it answers, before it is checked: to find which challenge to check it against."""
    try:
        found = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    said = found.get("challenge") if isinstance(found, dict) else None
    return said if isinstance(said, str) and len(said) <= 128 else None


def rp_id_hash(rp_id: str) -> bytes:
    return hashlib.sha256(rp_id.encode("ascii")).digest()


def _bytes(text: object, reason: str) -> bytes:
    try:
        return unb64url(text)  # type: ignore[arg-type]
    except ValueError:
        raise Refused(reason) from None


# --- registering a passkey (navigator.credentials.create) -----------------------------------------


@dataclass(frozen=True)
class NewPasskey:
    """A passkey that passed registration: what the server keeps."""

    credential_id: str  # base64url
    public_key: str  # COSE, base64url
    alg: int
    sign_count: int
    aaguid: str
    fingerprint: str
    provider: str | None
    transports: list[str]

    def kept(self) -> dict:
        found = {
            "credential_id": self.credential_id, "public_key": self.public_key, "alg": self.alg,
            "sign_count": self.sign_count, "aaguid": self.aaguid, "fingerprint": self.fingerprint,
            "provider": self.provider, "transports": self.transports,
        }
        return {key: value for key, value in found.items() if value is not None}


TRANSPORTS = {"usb", "nfc", "ble", "smart-card", "hybrid", "internal"}


def check_registration(credential: dict, *, challenge: str, origin: str, rp_id: str) -> NewPasskey:
    """``POST /web/passkey``: the contract's checks on a ``RegistrationResponseJSON``. ``type`` ``webauthn.create``,
    the challenge, the origin, the rp id hash, and user present and user verified. The attestation statement is not
    read: June asked for none."""
    if not isinstance(credential, dict) or credential.get("type") != "public-key":
        raise Refused("credential")
    response = credential.get("response")
    if not isinstance(response, dict):
        raise Refused("credential")
    raw_id = _bytes(credential.get("rawId", credential.get("id")), "credential")
    if credential.get("id") is not None and _bytes(credential.get("id"), "credential") != raw_id:
        raise Refused("credential")
    client_data(_bytes(response.get("clientDataJSON"), "client_data"), "webauthn.create", challenge, origin)
    attestation = cbor_whole(_bytes(response.get("attestationObject"), "attestation"))
    if not isinstance(attestation, dict) or not isinstance(attestation.get("authData"), bytes):
        raise Refused("attestation")
    found = authenticator_data(attestation["authData"])
    if not secrets.compare_digest(found.rp_id_hash, rp_id_hash(rp_id)):
        raise Refused("rp_id")
    if not found.user_present:
        raise Refused("user_present")
    if not found.user_verified:
        raise Refused("user_verified")
    if found.credential_id is None or found.public_key is None or found.aaguid is None:
        raise Refused("attestation")
    if found.credential_id != raw_id:
        raise Refused("credential")
    alg, _ = cose_key(found.public_key)
    aaguid = str(uuid.UUID(bytes=found.aaguid))
    said = response.get("transports")
    transports = sorted({item for item in said if item in TRANSPORTS}) if isinstance(said, list) else []
    return NewPasskey(
        credential_id=b64url(found.credential_id), public_key=b64url(found.public_key), alg=alg,
        sign_count=found.sign_count, aaguid=aaguid, fingerprint=fingerprint(found.public_key),
        provider=PROVIDERS.get(aaguid), transports=transports,
    )


# --- using it (navigator.credentials.get) ---------------------------------------------------------


def check_assertion(
    assertion: dict, passkey: dict, *, challenge: str, origin: str, rp_id: str, user_verified: bool,
) -> int:
    """An ``Assertion`` against a stored passkey, in the contract's order (Web client, Approving):

    1. ``credential_id`` is this passkey;
    2. the client data: ``webauthn.get``, the challenge, the origin, and no ``crossOrigin``;
    3. the authenticator data: the rp id hash, user present, and user verified when ``user_verified``;
    4. the signature, over ``authenticator_data ‖ SHA-256(client_data_json)``;
    5. the sign count: when the stored one or the new one isn't 0, the new one is higher.

    Returns the new sign count, for the caller to keep. ``CopiedPasskey`` when only the sign count is wrong."""
    said = _bytes(assertion.get("credential_id"), "credential")
    if not secrets.compare_digest(said, _bytes(passkey.get("credential_id"), "credential")):
        raise Refused("credential")
    raw_client = _bytes(assertion.get("client_data_json"), "client_data")
    client_data(raw_client, "webauthn.get", challenge, origin)
    raw_data = _bytes(assertion.get("authenticator_data"), "authenticator_data")
    found = authenticator_data(raw_data)
    if not secrets.compare_digest(found.rp_id_hash, rp_id_hash(rp_id)):
        raise Refused("rp_id")
    if not found.user_present:
        raise Refused("user_present")
    if user_verified and not found.user_verified:
        raise Refused("user_verified")
    signature = _bytes(assertion.get("signature"), "signature")
    if not verify(_bytes(passkey.get("public_key"), "public_key"), signature, raw_data + hashlib.sha256(raw_client).digest()):
        raise Refused("signature")
    stored = int(passkey.get("sign_count") or 0)
    if (stored != 0 or found.sign_count != 0) and found.sign_count <= stored:
        raise CopiedPasskey()
    return found.sign_count


def approval_challenge(signed: bytes) -> str:
    """The challenge for an approval: SHA-256 of the bytes the phone would sign, in base64url (43 characters)."""
    return b64url(hashlib.sha256(signed).digest())


def new_challenge() -> str:
    """32 random bytes, base64url."""
    return b64url(secrets.token_bytes(32))

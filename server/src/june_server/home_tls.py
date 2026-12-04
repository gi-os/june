"""Home Wi-Fi without Tailscale: the server's own key, pinned by the phone at pairing (issue 475, contract: Home Wi-Fi).

With "Home network only" the server makes a P-256 key and a self-signed certificate for it, and serves ``https`` with
them on the network. The phone pins the key (``pin``, the SHA-256 of the certificate's SubjectPublicKeyInfo) from the
pairing link and checks it on every connection, so names and dates in the certificate don't matter to it.

- The key and the certificate are in ``<data_dir>/secrets/tls/``: the folder is mode 700, the files 600. The key is
  never logged, sent or shown. Only the pin and its fingerprint are shown.
- The server answers to a neutral name, ``june-`` and four random characters, under ``.local``. The machine's own
  name is never used.
- The certificate names that name and the Wi-Fi addresses, and lasts two years. It is made again from the same key a
  month before it runs out, or when the addresses change. A new key (``rotate``) means every phone pairs again.

``typed_string`` is what the app shows when the code is typed instead of scanned, and ``june pair`` shows under the QR.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import ipaddress
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .home import write_private

FOLDER = ("secrets", "tls")
LIFETIME = dt.timedelta(days=730)  # two years
RENEW_BEFORE = dt.timedelta(days=30)  # a new certificate from the same key a month before the old one runs out
NAME_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i: read aloud and typed without mix-ups
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford's base32: no I, L, O or U
SPKI_HEADER = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")  # a P-256 SubjectPublicKeyInfo, before the point


class KeyUnusable(Exception):
    """The key file is there but can't be used. It is never replaced by itself: a new key means every phone pairs again,
    so that happens only when there is no key file, or after ``june tls rotate``."""


@dataclass(frozen=True)
class HomeKey:
    """What the listener and ``june pair`` need. ``pin`` and ``name`` may be shown; the key file is never read out."""

    name: str  # the neutral name, without ``.local``
    key_file: Path
    cert_file: Path
    pin: str  # SHA-256 of the SubjectPublicKeyInfo, 64 lowercase hex characters
    spki: bytes

    @property
    def host(self) -> str:
        return f"{self.name}.local"

    def base(self, port: int) -> str:
        """The address a phone pairs with: the neutral name, never an address that may change."""
        return f"https://{self.host}:{port}"


def folder(data_dir: Path) -> Path:
    return data_dir.joinpath(*FOLDER)


def neutral_name() -> str:
    return "june-" + "".join(secrets.choice(NAME_LETTERS) for _ in range(4))


def spki_of(cert: x509.Certificate) -> bytes:
    return cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def pin_of(spki: bytes) -> str:
    return hashlib.sha256(spki).hexdigest()


def spki_from_point(point: bytes) -> bytes:
    """The SubjectPublicKeyInfo of a P-256 key from its uncompressed point (``0x04 ‖ X ‖ Y``), as the app builds it."""
    if len(point) != 65 or point[0] != 4:
        raise ValueError("not an uncompressed P-256 point")
    return SPKI_HEADER + point


def typed_string(code: str, spki: bytes) -> str:
    """The string to compare when the code is typed: the first 60 bits of HMAC-SHA256(code, SPKI) in Crockford's base32,
    most significant first, as ``XXXX-XXXX-XXXX``. It depends on the one-time code, so it can't be made ahead of time."""
    digest = hmac.new(code.encode("utf-8"), spki, hashlib.sha256).digest()
    bits = int.from_bytes(digest[:8], "big") >> 4  # 64 bits, then the first 60
    letters = "".join(CROCKFORD[(bits >> (55 - 5 * i)) & 31] for i in range(12))
    return "-".join(letters[i : i + 4] for i in range(0, 12, 4))


def fingerprint(pin: str) -> str:
    """The key's fingerprint, as Settings and ``june doctor`` show it: the first 32 hex characters of the pin, in eight
    groups of four."""
    return " ".join(pin[i : i + 4] for i in range(0, 32, 4))


def _names(cert: x509.Certificate) -> tuple[set[str], set[str]]:
    try:
        alt = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return set(), set()
    return set(alt.get_values_for_type(x509.DNSName)), {str(a) for a in alt.get_values_for_type(x509.IPAddress)}


def _certificate(key: ec.EllipticCurvePrivateKey, name: str, addresses: list[str], now: dt.datetime) -> x509.Certificate:
    host = f"{name}.local"
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    alt = [x509.DNSName(host), *(x509.IPAddress(ipaddress.ip_address(a)) for a in addresses)]
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + LIFETIME)
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False, key_agreement=False,
            key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False,
        ), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )


def _load_key(path: Path) -> ec.EllipticCurvePrivateKey | None:
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        return None
    return key if isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1) else None


def ensure(data_dir: Path, addresses: list[str], now: dt.datetime | None = None) -> HomeKey:
    """The server's key and a certificate for it, made when missing. The key is kept as long as it is there and readable:
    a new one means every phone pairs again, so it is made only when there is none (or with ``rotate``). The certificate
    is made again from the same key when it runs out within a month or the addresses changed."""
    now = now or dt.datetime.now(dt.UTC)
    where = folder(data_dir)
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(where, 0o700)
    key_file, cert_file, name_file = where / "key.pem", where / "cert.pem", where / "name"
    name = _read(name_file)
    if not _good_name(name):
        name = neutral_name()
        write_private(name_file, name + "\n")
    key = _load_key(key_file)
    if key is None and (key_file.exists() or key_file.is_symlink()):
        raise KeyUnusable(f"the key file in {where} can't be read or isn't a P-256 key. Fix it, or make a new one with june tls rotate")
    if key is None:
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        write_private(key_file, pem.decode())
    cert = _load_cert(cert_file)
    wanted = sorted({str(ipaddress.ip_address(a)) for a in addresses})
    if (
        cert is None
        or spki_of(cert) != key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        or cert.not_valid_after_utc - now < RENEW_BEFORE
        or _names(cert) != ({f"{name}.local"}, set(wanted))
    ):
        cert = _certificate(key, name, wanted, now)
        write_private(cert_file, cert.public_bytes(serialization.Encoding.PEM).decode())
    spki = spki_of(cert)
    return HomeKey(name=name, key_file=key_file, cert_file=cert_file, pin=pin_of(spki), spki=spki)


def current(data_dir: Path) -> HomeKey | None:
    """The key the server made, read without making anything (``june pair``, ``june doctor``, ``june tls show``), or None.
    Only the certificate is read, never the key."""
    where = folder(data_dir)
    name, cert = _read(where / "name"), _load_cert(where / "cert.pem")
    if not _good_name(name) or cert is None:
        return None
    spki = spki_of(cert)
    return HomeKey(name=name, key_file=where / "key.pem", cert_file=where / "cert.pem", pin=pin_of(spki), spki=spki)


def usable(data_dir: Path) -> bool:
    """A key and certificate the server can serve with: made, and the key file a P-256 key."""
    home = current(data_dir)
    return home is not None and _load_key(home.key_file) is not None


def ready(data_dir: Path, on: bool, container: bool) -> bool:
    """Whether a phone pairs here over https with the server's own key pinned: home Wi-Fi on, not in a container (the
    server can't tell who calls behind published ports, so it never serves home Wi-Fi there), and a usable key. A key
    that is missing or can't be used falls back to what plain http says."""
    return on and not container and usable(data_dir)


def rotate(data_dir: Path) -> None:
    """``june tls rotate``: a new key (and so a new certificate) at the next start. Every phone pairs again."""
    where = folder(data_dir)
    for file in ("key.pem", "cert.pem"):
        (where / file).unlink(missing_ok=True)


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _good_name(name: str) -> bool:
    return len(name) == 9 and name.startswith("june-") and all(ch in NAME_LETTERS for ch in name[5:])


def _load_cert(path: Path) -> x509.Certificate | None:
    try:
        return x509.load_pem_x509_certificate(path.read_bytes())
    except (OSError, ValueError):
        return None

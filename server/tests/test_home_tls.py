"""Home Wi-Fi: the server's own key, its pin and the string for a typed code (issue 475, contract: Home Wi-Fi)."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import ipaddress
import stat
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from june_server import home_tls
from june_server.pair_page import pairing_link

LOCAL = ".local"

# The shared fixture: the same values are checked by the app's tests. The key is made from a public phrase, so it is
# nobody's secret; only its public half and what comes of it are written here.
FIXTURE_KEY = ec.derive_private_key(int.from_bytes(hashlib.sha256(b"june home wi-fi fixture").digest(), "big"), ec.SECP256R1())
FIXTURE_CODE = "482913"
FIXTURE_PIN = "f33a689999fff1c871f686b4be282c8ff2b4800fbb28807afbe9f56c995ef406"
FIXTURE_STRING = "TM7C-T0Q0-HVSQ"
FIXTURE_FINGERPRINT = "f33a 6899 99ff f1c8 71f6 86b4 be28 2c8f"


def point(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def spki(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def test_the_fixture():
    """The values the app's tests check against. Printed by ``pytest -s`` so they can be copied to docs/fixtures."""
    der = spki(FIXTURE_KEY)
    assert len(der) == 91 and home_tls.spki_from_point(point(FIXTURE_KEY)) == der  # the app builds the SPKI from the point
    pin = home_tls.pin_of(der)
    assert len(pin) == 64 and pin == hashlib.sha256(der).hexdigest()
    shown = home_tls.typed_string(FIXTURE_CODE, der)
    assert len(shown) == 14 and shown[4] == shown[9] == "-"
    assert (pin, shown, home_tls.fingerprint(pin)) == (FIXTURE_PIN, FIXTURE_STRING, FIXTURE_FINGERPRINT)
    print({"point": point(FIXTURE_KEY).hex(), "spki": der.hex(), "pin": pin, "code": FIXTURE_CODE, "string": shown,
           "fingerprint": home_tls.fingerprint(pin)})


def test_the_typed_string_is_the_first_60_bits_in_crockford_base32():
    der = spki(FIXTURE_KEY)
    bits = int.from_bytes(hmac.new(FIXTURE_CODE.encode(), der, hashlib.sha256).digest(), "big") >> (256 - 60)
    letters = "".join("0123456789ABCDEFGHJKMNPQRSTVWXYZ"[(bits >> (5 * (11 - i))) & 31] for i in range(12))
    assert home_tls.typed_string(FIXTURE_CODE, der) == f"{letters[:4]}-{letters[4:8]}-{letters[8:]}"
    assert not set(home_tls.typed_string(FIXTURE_CODE, der)) & set("ILOU")


def test_another_code_or_another_key_gives_another_string():
    der, other = spki(FIXTURE_KEY), spki(ec.generate_private_key(ec.SECP256R1()))
    assert home_tls.typed_string(FIXTURE_CODE, der) == home_tls.typed_string(FIXTURE_CODE, der)
    assert home_tls.typed_string("482914", der) != home_tls.typed_string(FIXTURE_CODE, der)
    assert home_tls.typed_string(FIXTURE_CODE, other) != home_tls.typed_string(FIXTURE_CODE, der)


def test_the_fingerprint_is_the_first_128_bits_of_the_pin_in_groups():
    pin = home_tls.pin_of(spki(FIXTURE_KEY))
    shown = home_tls.fingerprint(pin)
    assert shown.split(" ") == [pin[i : i + 4] for i in range(0, 32, 4)]


@pytest.mark.parametrize("bad", [b"", b"\x04" + b"\x00" * 63, b"\x02" + b"\x00" * 64])
def test_only_an_uncompressed_point_makes_an_spki(bad):
    with pytest.raises(ValueError):
        home_tls.spki_from_point(bad)


DOC_V4 = ipaddress.ip_address("203.0.113.7")  # documentation ranges only
ADDRESSES = [str(DOC_V4), str(ipaddress.IPv6Address(0x20010DB8 << 96 | 7))]
MOVED = [str(DOC_V4 + 1)]


def test_the_key_and_certificate_are_made_once_and_kept_private(tmp_path):
    home = home_tls.ensure(tmp_path, ADDRESSES)
    where = home_tls.folder(tmp_path)
    assert stat.S_IMODE(where.stat().st_mode) == 0o700
    for file in (home.key_file, home.cert_file, where / "name"):
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert home.name.startswith("june-") and len(home.name) == 9 and home.host == f"{home.name}.local"
    cert = x509.load_pem_x509_certificate(home.cert_file.read_bytes())
    alt = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert alt.get_values_for_type(x509.DNSName) == [home.host]
    assert sorted(str(a) for a in alt.get_values_for_type(x509.IPAddress)) == sorted(ADDRESSES)
    assert home.pin == home_tls.pin_of(home_tls.spki_of(cert))
    assert dt.timedelta(days=729) < cert.not_valid_after_utc - cert.not_valid_before_utc < dt.timedelta(days=731)
    again = home_tls.ensure(tmp_path, ADDRESSES)
    assert (again.pin, again.name, again.cert_file.read_bytes()) == (home.pin, home.name, home.cert_file.read_bytes())


def test_new_addresses_or_a_certificate_near_its_end_keep_the_key(tmp_path):
    home = home_tls.ensure(tmp_path, ADDRESSES)
    before = home.cert_file.read_bytes()
    moved = home_tls.ensure(tmp_path, MOVED)
    assert moved.pin == home.pin and moved.cert_file.read_bytes() != before  # same key, so phones notice nothing
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=710)
    renewed = home_tls.ensure(tmp_path, MOVED, now=later)
    cert = x509.load_pem_x509_certificate(renewed.cert_file.read_bytes())
    assert renewed.pin == home.pin and cert.not_valid_after_utc > later + dt.timedelta(days=700)


def test_rotate_makes_a_new_key_and_so_a_new_pin(tmp_path):
    home = home_tls.ensure(tmp_path, ADDRESSES)
    home_tls.rotate(tmp_path)
    assert home_tls.ensure(tmp_path, ADDRESSES).pin != home.pin


def test_the_pairing_link_carries_the_neutral_name_and_the_pin(tmp_path):
    home = home_tls.ensure(tmp_path, ADDRESSES)
    link = pairing_link("123456", host="0.0.0.0", port=8787, home=home)
    assert link.startswith("june://pair?")
    asked = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
    assert asked == {"server": f"https://{home.name}.local:8787", "code": "123456", "pin": home.pin}


# --- june pair, june tls, june doctor, the name on the network ---


def test_current_reads_the_certificate_only_and_makes_nothing(tmp_path):
    assert home_tls.current(tmp_path) is None and not home_tls.folder(tmp_path).exists()
    made = home_tls.ensure(tmp_path, ADDRESSES)
    seen = home_tls.current(tmp_path)
    assert (seen.name, seen.pin, seen.spki) == (made.name, made.pin, made.spki)


def test_the_name_is_announced_with_the_systems_tool():
    from june_server.home_listener import announcer

    mac = announcer("june-k7qd", [str(DOC_V4)], 8787, which=lambda name: f"/usr/bin/{name}" if name == "dns-sd" else None)
    assert mac == ["/usr/bin/dns-sd", "-P", "June", "_june._tcp", "local", "8787", "june-k7qd" + LOCAL, str(DOC_V4)]
    linux = announcer("june-k7qd", [ADDRESSES[1], str(DOC_V4)], 8787, which=lambda name: f"/usr/bin/{name}" if name == "avahi-publish" else None)
    assert linux == ["/usr/bin/avahi-publish", "-a", "-R", "june-k7qd" + LOCAL, str(DOC_V4)]
    assert announcer("june-k7qd", [str(DOC_V4)], 8787, which=lambda name: None) is None
    assert announcer("june-k7qd", [], 8787) is None


def test_june_tls_shows_the_fingerprint_and_rotates_only_when_asked(tmp_path, monkeypatch, capsys):
    from june_server import cli

    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\nhome_wifi = true\n')
    assert cli.tls(["show", "--config", str(config)]) == 1  # no key yet
    made = home_tls.ensure(tmp_path / "data", ADDRESSES)
    assert cli.tls(["show", "--config", str(config)]) == 0
    assert home_tls.fingerprint(made.pin) in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert cli.tls(["rotate", "--config", str(config)]) == 1 and home_tls.current(tmp_path / "data").pin == made.pin
    assert cli.tls(["rotate", "--config", str(config), "--yes"]) == 0
    assert home_tls.ensure(tmp_path / "data", ADDRESSES).pin != made.pin


def test_june_pair_shows_the_pinned_link_and_the_typed_string(tmp_path):
    from june_server.wizard import Wizard

    said = []
    wizard = Wizard.__new__(Wizard)
    wizard.say = lambda text="": said.append(text)
    wizard.t = type("T", (), {"color": False})()
    made = home_tls.ensure(tmp_path, ADDRESSES)
    link = pairing_link("123456", host="0.0.0.0", home=made)
    wizard.show_link(link, first=True, code="123456", typed=home_tls.typed_string("123456", made.spki))
    text = "\n".join(said)
    assert f"pin={made.pin}" in text and home_tls.typed_string("123456", made.spki) in text


def test_june_doctor_checks_the_key(tmp_path):
    import os

    from june_server.doctor import Doctor
    from june_server import home as config_files

    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\nhome_wifi = true\n')
    from types import SimpleNamespace

    doctor = Doctor.__new__(Doctor)
    doctor.t = SimpleNamespace(container=False)
    doctor.view = config_files.load_view(config)
    assert [line.state for line in doctor.home_wifi()] == ["warn"]  # no key yet
    made = home_tls.ensure(tmp_path / "data", ADDRESSES)
    assert doctor.home_wifi()[0].state == "ok" and home_tls.fingerprint(made.pin) in doctor.home_wifi()[0].text
    os.chmod(made.key_file, 0o644)
    assert doctor.home_wifi()[0].state == "fail"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\nhome_wifi = true\npublic_url = "https://june.example.org"\n')
    doctor.view = config_files.load_view(config)
    assert [line.state for line in doctor.home_wifi()] == ["warn"]
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    doctor.view = config_files.load_view(config)
    assert doctor.home_wifi() == []


@pytest.mark.parametrize("damage", ["garbage", "other curve", "unreadable"])
def test_a_key_file_that_cant_be_used_is_left_alone(tmp_path, damage):
    import os

    home = home_tls.ensure(tmp_path, ADDRESSES)
    if damage == "garbage":
        home.key_file.write_text("not a key")
    elif damage == "other curve":
        other = ec.generate_private_key(ec.SECP384R1())
        home.key_file.write_bytes(other.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    else:
        os.chmod(home.key_file, 0)
    before = home.key_file.read_bytes() if damage != "unreadable" else None
    try:
        with pytest.raises(home_tls.KeyUnusable):
            home_tls.ensure(tmp_path, ADDRESSES)
        if before is not None:
            assert home.key_file.read_bytes() == before  # never replaced by itself
    finally:
        os.chmod(home.key_file, 0o600)
    home_tls.rotate(tmp_path)  # only rotate (or no file at all) makes a new key
    assert home_tls.ensure(tmp_path, ADDRESSES).pin != home.pin

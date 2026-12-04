"""The web client (contract 0.11): a browser pairs, makes a passkey, signs in with a cookie and approves with the
passkey.

These tests play the browser with ``authenticator.Authenticator``, a passkey in software that writes its own CBOR
and client data. Each ``Browser`` keeps its own cookie. The server's https address is ``https://june.example``.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import contract
from authenticator import EDDSA, ES256, RS256, UP, UV, Authenticator, challenge_for, cbor
from conftest import PAIR_CODE
from helpers import fails, ok
from phone import Phone
from june_server import intents
from june_server.app import create_app
from june_server.models import Intent
from june_server.web import webauthn
from june_server.web.sessions import COOKIE, Sessions

ORIGIN = "https://june.example"
RP_ID = "june.example"
FROM_CLIENT = {"X-June": "1", "Origin": ORIGIN}
STATIC = Path(__file__).resolve().parent.parent / "src" / "june_server" / "web" / "static"

DEVICE = {
    **contract.DEVICE,
    "client": contract.Opt(contract.OneOf("ios", "web")),
    "passkey": contract.Opt({"fingerprint": contract.digest_hex, "provider": contract.Opt(contract.text)}),
}


class Browser:
    """One browser: its own cookie, and the web client's headers on every request unless told otherwise."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.cookie: str | None = None
        self.passkey: Authenticator | None = None
        self.id: str | None = None

    def request(self, method: str, path: str, body: dict | None = None, *, headers: dict | None = None, same_site: bool = True):
        sent = dict(FROM_CLIENT) if same_site else {}
        sent.update(headers or {})
        if self.cookie:
            sent["Cookie"] = f"{COOKIE}={self.cookie}"
        self.client.cookies.clear()
        response = self.client.request(method, path, json=body, headers=sent)
        self.client.cookies.clear()
        for line in response.headers.get_list("set-cookie"):
            name, _, rest = line.partition("=")
            if name == COOKIE:
                value = rest.split(";")[0]
                self.cookie = None if "max-age=0" in line.lower() else value
        return response

    def get(self, path: str, **more):
        return self.request("GET", path, **more)

    def post(self, path: str, body: dict | None = None, **more):
        return self.request("POST", path, body if body is not None else {}, **more)

    def delete(self, path: str, **more):
        return self.request("DELETE", path, **more)

    def me(self) -> dict:
        return next(item for item in ok(self.get("/v1/devices"), [DEVICE]) if item.get("this_device"))


class Phone10:
    """A phone that signs (contract 0.10), on the same server, by its token."""

    def __init__(self, client: TestClient) -> None:
        self.client, self.phone = client, Phone()
        paired = self.client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone", "keys": self.phone.keys()})
        assert paired.status_code == 200, paired.text
        self.token, self.id = paired.json()["token"], paired.json()["device_id"]

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, path: str):
        self.client.cookies.clear()
        return self.client.get(path, headers=self.headers())

    def approve(self, proposal_id: str, decision: str = "approve"):
        seen = self.get(f"/v1/proposals/{proposal_id}").json()
        body = {"decision": decision, "revision": seen["revision"]}
        if decision == "approve":
            body.update(signature=self.phone.sign(seen["intent"]), signed_with="auth", grant="once")
        self.client.cookies.clear()
        return self.client.post(f"/v1/proposals/{proposal_id}", json=body, headers=self.headers())


@pytest.fixture
def web_settings(settings):
    return dataclasses.replace(settings, server=dataclasses.replace(settings.server, public_url=ORIGIN))


@pytest.fixture
def server(web_settings):
    with TestClient(create_app(web_settings), base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
        yield client


def pair(server: TestClient, name: str = "Work laptop", scope: str | None = None) -> Browser:
    browser = Browser(server)
    body = {"code": PAIR_CODE, "device_name": name, "client": "web", **({"scope": scope} if scope else {})}
    paired = browser.post("/v1/pair", body)
    assert paired.status_code == 200, paired.text
    browser.paired = paired.json()
    browser.id = browser.paired["device_id"]
    return browser


def test_a_browser_cannot_pair_over_plain_http_from_the_network(web_settings):
    """With an https address set, a request that still came over plain http from another machine is not private.
    It has the web client's headers, which a program can send too."""
    app = create_app(web_settings)
    body = {"code": PAIR_CODE, "device_name": "Work laptop", "client": "web"}
    outside = TestClient(app, client=("203.0.113.7", 50000))  # plain http, not this machine, not Tailscale
    refused = fails(outside.post("/v1/pair", json=body, headers=FROM_CLIENT), 403, "forbidden")
    assert "Pairing needs Tailscale, https or this machine" in refused["error"]["message"]
    assert app.state.devices.records() == []
    # Over https the same browser pairs, as in every test below.
    with TestClient(app, base_url=ORIGIN, client=("203.0.113.7", 50000)) as over_https:
        assert over_https.post("/v1/pair", json=body, headers=FROM_CLIENT).status_code == 200


def register(browser: Browser, passkey: Authenticator | None = None, **bend):
    options = browser.post("/v1/web/passkey/options")
    assert options.status_code == 200, options.text
    passkey = passkey or Authenticator()
    browser.passkey = passkey
    return browser.post("/v1/web/passkey", {"credential": passkey.create(options.json(), **bend)})


def ready(server: TestClient, name: str = "Work laptop", passkey: Authenticator | None = None) -> Browser:
    """A browser that paired and made its passkey."""
    browser = pair(server, name)
    ok(register(browser, passkey), DEVICE)
    return browser


def request_for(owner, browser: Browser) -> str:
    """The id of the owner's request to approve a browser that waits (``owner`` has ``get`` and a token): the browser itself is
    given none, the owner's list has it."""
    listed = ok(owner.get("/v1/devices"), [DEVICE])
    return next(item for item in listed if item["id"] == browser.id)["proposal_id"]


def let_in(phone: Phone10, browser: Browser) -> None:
    """The owner approves a browser that made its passkey, and its cookie works from then on."""
    ok(phone.approve(request_for(phone, browser)), contract.PROPOSAL)
    assert _until(lambda: browser.get("/v1/devices").status_code == 200)


def approve(browser: Browser, proposal_id: str, *, signed_with: str = "auth", flags: int = UP | UV, sign: dict | None = None, **bend):
    seen = browser.get(f"/v1/proposals/{proposal_id}").json()
    assertion = browser.passkey.get(challenge_for(sign or seen["intent"]), flags=flags, **bend)
    body = {"decision": "approve", "revision": seen["revision"], "grant": "once", "signed_with": signed_with, "assertion": assertion}
    return browser.post(f"/v1/proposals/{proposal_id}", body)


def sign_in(browser: Browser, **bend):
    options = browser.post("/v1/web/session/options").json()
    return browser.post("/v1/web/session", {"assertion": browser.passkey.get(options["challenge"], **bend)})


# --- the challenge ------------------------------------------------------------------------------------------


def test_the_approval_challenge_is_the_contracts_test_vector():
    intent = Intent(
        v=1, proposal_id="prop_7kq2", revision=2, kind="purchase", tier="auth", target="Café Rouge", origin="https://shop.example",
        amount="6.75", currency="USD", digest="7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa",
        expires_at="2026-12-02T09:00:00-05:00", nonce="jzocXnudL0Bho8Xn-bHT5Q",
    )
    assert webauthn.approval_challenge(intents.signed_bytes(intent, "approve")) == "WBOPCuITbMYFakHhcCz73POpsbl5ihithGFOlOH33mM"
    # A browser works it out the same way, from the intent the server shows.
    assert challenge_for(intent.model_dump(exclude_none=True)) == "WBOPCuITbMYFakHhcCz73POpsbl5ihithGFOlOH33mM"


# --- pairing and the passkey --------------------------------------------------------------------------------


def test_a_browser_pairs_without_a_token_and_gets_the_session_cookie(server):
    browser = Browser(server)
    paired = browser.post("/v1/pair", {"code": PAIR_CODE, "device_name": "Work laptop", "client": "web"})
    assert paired.status_code == 200, paired.text
    body = paired.json()
    assert "token" not in body and body["can_approve"] is False and body["scope"] == "app" and "proposal_id" not in body
    line = paired.headers["set-cookie"]
    parts = [part.strip().lower() for part in line.split(";")]
    assert line.startswith(f"{COOKIE}=") and "secure" in parts and "httponly" in parts and "samesite=strict" in parts
    assert "path=/" in parts and "max-age=2592000" in parts and not any(part.startswith("domain") for part in parts)
    me = browser.me()
    assert me["client"] == "web" and me["signs"] is False and me["can_approve"] is False and "passkey" not in me
    # No bearer token works for it: there is none.
    server.cookies.clear()
    fails(server.get("/v1/devices"), 401, "unauthorized")


def test_pairing_a_browser_needs_the_web_clients_own_origin(server, settings, tmp_path):
    body = {"code": PAIR_CODE, "device_name": "Work laptop", "client": "web"}
    browser = Browser(server)
    fails(browser.post("/v1/pair", body, same_site=False), 403, "forbidden")
    fails(browser.post("/v1/pair", body, headers={"Origin": "https://evil.example"}), 403, "forbidden")
    fails(browser.post("/v1/pair", body, headers={"X-June": "0"}), 403, "forbidden")
    fails(browser.post("/v1/pair", {**body, "scope": "mcp"}), 422, "invalid_request")
    fails(browser.post("/v1/pair", {**body, "keys": Phone().keys()}), 422, "invalid_request")
    # Without an https address, only localhost on this machine is a place passkeys work.
    settings = dataclasses.replace(settings, server=dataclasses.replace(settings.server, data_dir=tmp_path / "plain"))
    with TestClient(create_app(settings), base_url="http://june-box:8787", client=("127.0.0.1", 50000)) as plain:
        refused = plain.post("/v1/pair", json=body, headers={"X-June": "1", "Origin": "http://june-box:8787"})
        fails(refused, 403, "forbidden")
    with TestClient(create_app(settings), base_url="http://localhost:8787", client=("127.0.0.1", 50000)) as local:
        taken = local.post("/v1/pair", json=body, headers={"X-June": "1", "Origin": "http://localhost:8787"})
        assert taken.status_code == 200, taken.text


def test_passkey_options_are_the_contracts(server):
    first = ready(server, "Laptop")
    browser = pair(server, "Desktop")
    answer = browser.post("/v1/web/passkey/options")
    assert answer.status_code == 200, answer.text
    options = answer.json()  # WebAuthn's own JSON form, in camelCase
    assert set(options) == {
        "rp", "user", "challenge", "pubKeyCredParams", "timeout", "excludeCredentials", "authenticatorSelection", "attestation",
    }
    assert set(options["user"]) == {"id", "name", "displayName"}
    assert options["rp"] == {"id": RP_ID, "name": "June"}
    assert len(base64.urlsafe_b64decode(options["user"]["id"] + "==")) == 16
    assert len(base64.urlsafe_b64decode(options["challenge"] + "=")) == 32
    assert [item["alg"] for item in options["pubKeyCredParams"]] == [ES256, EDDSA, RS256]
    assert {item["type"] for item in options["pubKeyCredParams"]} == {"public-key"}
    assert options["authenticatorSelection"] == {"residentKey": "required", "userVerification": "required"}
    assert options["attestation"] == "none"
    assert [item["id"] for item in options["excludeCredentials"]] == [first.passkey.id]
    # user.id is the same for every browser: the server keeps it for you.
    again = browser.post("/v1/web/passkey/options").json()
    assert again["user"]["id"] == options["user"]["id"] and again["challenge"] != options["challenge"]


@pytest.mark.parametrize("alg", [ES256, EDDSA, RS256])
def test_a_first_browser_makes_a_passkey_and_approves_at_once(server, alg):
    browser = pair(server)
    passkey = Authenticator(alg, aaguid=bytes.fromhex("08987058cadc4b81b6e130de50dcbe96"))
    device = ok(register(browser, passkey), DEVICE)
    assert device["signs"] is True and device["can_approve"] is True and device["client"] == "web"
    assert device["passkey"] == {"fingerprint": passkey.fingerprint(), "provider": "Windows Hello"}
    # On a new server whose first app device is a browser, signed only turns on with its passkey.
    assert server.app.state.devices.moving.signed_only is True
    approved = ok(approve(browser, "prop_latte"), contract.PROPOSAL)
    assert approved["status"] == "approved"
    assert approved["approved_by"]["device_id"] == browser.id and approved["approved_by"]["signed_with"] == "auth"
    assert approved["approved_by"]["name"] == "Work laptop"
    kept = server.app.state.june.proposals.approval("prop_latte")
    assert kept["device_id"] == browser.id and kept["nonce"] == approved["intent"]["nonce"]


def test_one_passkey_per_browser(server):
    browser = ready(server)
    fails(browser.post("/v1/web/passkey/options"), 409, "conflict")
    other = pair(server, "Second")
    options = other.post("/v1/web/passkey/options").json()
    # A passkey another browser already has is refused too.
    fails(other.post("/v1/web/passkey", {"credential": browser.passkey.create(options)}), 409, "conflict")
    # A browser's passkey is its key: no phone keys on top.
    fails(browser.request("PUT", "/v1/devices/keys", Phone().keys()), 409, "conflict")


@pytest.mark.parametrize(
    ("bend", "reason"),
    [
        ({"origin": "https://evil.example"}, "origin"),
        ({"rp_id": "evil.example"}, "rp_id"),
        ({"cross_origin": True}, "cross_origin"),
        ({"kind": "webauthn.get"}, "type"),
        ({"flags": UP}, "user_verified"),
        ({"flags": UV}, "user_present"),
        ({"challenge": "A" * 43}, "challenge"),
    ],
)
def test_a_passkey_that_fails_a_check_is_not_kept(server, bend, reason):
    browser = pair(server)
    refused = register(browser, **bend)
    fails(refused, 403, "bad_signature")
    me = browser.me()
    assert "passkey" not in me and me["can_approve"] is False
    options = browser.post("/v1/web/passkey/options").json()  # a new try works
    assert register_with(browser, options).status_code == 200


def register_with(browser: Browser, options: dict):
    browser.passkey = Authenticator()
    return browser.post("/v1/web/passkey", {"credential": browser.passkey.create(options)})


def test_a_passkey_is_made_within_ten_minutes_of_pairing_or_not_at_all(server):
    """Until a browser has its passkey its cookie stands in for the pairing code, so it is good no longer than the
    code was: a copy taken later can't make a passkey of its own."""
    browser = pair(server)
    devices = server.app.state.devices
    options = browser.post("/v1/web/passkey/options").json()
    real = devices._epoch
    devices._epoch = lambda: real() + 11 * 60
    try:
        fails(browser.post("/v1/web/passkey", {"credential": Authenticator().create(options)}), 409, "conflict")
        fails(browser.post("/v1/web/passkey/options"), 409, "conflict")
    finally:
        devices._epoch = real
    me = browser.me()
    assert "passkey" not in me and me["can_approve"] is False
    assert devices.may_enroll(devices.by_id(browser.id))


def test_a_registration_challenge_is_good_once_and_for_this_browser_only(server):
    browser = pair(server)
    other = pair(server, "Other")
    options = browser.post("/v1/web/passkey/options").json()
    passkey = Authenticator()
    fails(other.post("/v1/web/passkey", {"credential": passkey.create(options)}), 403, "bad_signature")
    fails(browser.post("/v1/web/passkey", {"credential": passkey.create(options)}), 403, "bad_signature")  # used up


def test_the_registration_checks_each_say_why(server):
    """Each check names itself, so the tests above know which one caught the answer."""
    options = {"rp": {"id": RP_ID}, "challenge": "c" * 43}
    good = Authenticator().create(options)
    assert webauthn.check_registration(good, challenge="c" * 43, origin=ORIGIN, rp_id=RP_ID).fingerprint
    for bend, reason in [({"origin": "https://evil.example"}, "origin"), ({"rp_id": "evil.example"}, "rp_id"),
                         ({"cross_origin": True}, "cross_origin"), ({"flags": UP}, "user_verified")]:
        with pytest.raises(webauthn.Refused) as caught:
            webauthn.check_registration(Authenticator().create(options, **bend), challenge="c" * 43, origin=ORIGIN, rp_id=RP_ID)
        assert caught.value.reason == reason


# --- a second browser waits to be let in ----------------------------------------------------------------------


def test_a_browser_waits_for_a_device_that_signs_to_let_it_in(server):
    phone = Phone10(server)
    browser = pair(server)
    assert browser.paired["can_approve"] is False and "proposal_id" not in browser.paired and browser.paired["waiting"] is True
    passkey = Authenticator(aaguid=bytes.fromhex("fbfc3007154e4ecc8c0b6e020557d7bd"))
    device = ok(register(browser, passkey), DEVICE)
    assert device["signs"] is True and device["can_approve"] is False and device["waiting"] is True and "proposal_id" not in device
    asked = request_for(phone, browser)
    let_in = phone.get(f"/v1/proposals/{asked}").json()
    assert let_in["tier"] == "auth" and let_in["intent"]["kind"] == "device.add" and let_in["intent"]["target"] == browser.id
    content = phone.get(f"/v1/proposals/{asked}/content").text
    assert f"Passkey: {passkey.fingerprint()}" in content and "Passkey provider: iCloud Keychain" in content
    assert "Name: Work laptop" in content and "Scope: app" in content and "Client: web browser" in content
    fails(browser.get("/v1/proposals/prop_latte"), 403, "not_approved")  # not let in yet: it opens nothing
    ok(phone.approve(asked), contract.PROPOSAL)
    assert _until(lambda: browser.get("/v1/devices").status_code == 200 and browser.me()["can_approve"])
    ok(approve(browser, "prop_latte"), contract.PROPOSAL)


def test_saying_no_to_a_browser_unpairs_it_and_ends_its_session(server):
    phone = Phone10(server)
    browser = pair(server)
    ok(register(browser), DEVICE)
    ok(phone.approve(request_for(phone, browser), "deny"), contract.PROPOSAL)
    assert _until(lambda: browser.get("/v1/devices").status_code == 403)  # its session ended: it is told it wasn't approved
    assert fails(browser.get("/v1/devices"), 403, "not_approved")["error"]["message"] == "This device wasn't approved. Pair again."


def test_an_app_browser_can_let_a_new_phone_in(server):
    browser = ready(server)
    phone = Phone()
    paired = server.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone", "keys": phone.keys()}).json()
    assert paired["can_approve"] is False and paired["waiting"] is True and "proposal_id" not in paired
    asked = request_for(browser, SimpleNamespace(id=paired["device_id"]))
    ok(approve(browser, asked), contract.PROPOSAL)
    token = paired["token"]

    def can_approve_now():
        listed = server.get("/v1/devices", headers={"Authorization": f"Bearer {token}"})
        return listed.status_code == 200 and next(item for item in listed.json() if item["id"] == paired["device_id"])["can_approve"]

    assert _until(can_approve_now)


# --- never unsigned -----------------------------------------------------------------------------------------


def test_a_cookie_alone_cant_approve(server):
    browser = ready(server)
    seen = browser.get("/v1/proposals/prop_latte").json()
    refused = browser.post("/v1/proposals/prop_latte", {"decision": "approve", "revision": seen["revision"]})
    fails(refused, 403, "signature_required")
    # Nor with a phone's kind of signature in place of the passkey.
    signature = Phone().sign(seen["intent"])
    body = {"decision": "approve", "revision": seen["revision"], "signature": signature, "signed_with": "auth"}
    fails(browser.post("/v1/proposals/prop_latte", body), 403, "signature_required")
    assert browser.get("/v1/proposals/prop_latte").json()["status"] == "waiting"
    # Denying needs nothing more, as for a phone.
    denied = browser.post("/v1/proposals/prop_latte", {"decision": "deny", "revision": seen["revision"]})
    assert ok(denied, contract.PROPOSAL)["status"] == "denied"


def test_a_browser_cant_loosen_a_privacy_setting_without_its_passkey(server):
    browser = ready(server)
    answer = browser.request("PATCH", "/v1/settings/privacy", {"cloud": "allowed"})
    assert answer.status_code == 200, answer.text
    request = answer.json()["proposal"]
    assert answer.json()["cloud"] == "ask" and request["tier"] == "auth"  # letting more through waits for the key
    refused = browser.post(f"/v1/proposals/{request['id']}", {"decision": "approve", "revision": request["revision"]})
    fails(refused, 403, "signature_required")  # a cookie alone can't say yes
    assert browser.get("/v1/settings/privacy").json()["cloud"] == "ask"
    assert approve(browser, request["id"]).status_code == 200  # its passkey can
    assert _until(lambda: browser.get("/v1/settings/privacy").json()["cloud"] == "allowed")


def test_a_browser_never_approves_unsigned_and_never_counts_as_an_unsigned_approver(settings):
    # A server that had a phone without keys before signed approvals: signed only stays off, so that phone may
    # approve unsigned. A browser may not, with or without a passkey.
    settings = dataclasses.replace(settings, server=dataclasses.replace(settings.server, public_url=ORIGIN))
    with TestClient(create_app(settings), base_url=ORIGIN, client=("127.0.0.1", 50000)) as server:
        old = server.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Old iPhone"}).json()
        devices = server.app.state.devices
        assert devices.moving.signed_only is False and devices.unsigned_approvers() == 1
        browser = pair(server)
        assert devices.unsigned_approvers() == 1 and browser.me()["can_approve"] is False
        seen = browser.get("/v1/proposals/prop_table").json()
        fails(browser.post("/v1/proposals/prop_table", {"decision": "approve", "revision": seen["revision"]}), 403, "signature_required")
        assert old["can_approve"] is True


# --- every way an approval's passkey answer is wrong ---------------------------------------------------------


@pytest.mark.parametrize(
    ("bend", "why"),
    [
        ({"origin": "https://evil.example"}, "origin"),
        ({"rp_id": "evil.example"}, "rp id"),
        ({"cross_origin": True}, "cross origin"),
        ({"flags": UP}, "user verified missing on auth"),
        ({"flags": UV}, "user present missing"),
        ({"kind": "webauthn.create"}, "type"),
    ],
)
def test_a_wrong_passkey_answer_is_bad_signature(server, bend, why):
    browser = ready(server)
    fails(approve(browser, "prop_latte", **bend), 403, "bad_signature")
    assert browser.get("/v1/proposals/prop_latte").json()["status"] == "waiting", why


def test_an_answer_over_other_bytes_is_bad_signature(server):
    browser = ready(server)
    seen = browser.get("/v1/proposals/prop_latte").json()
    for changed in ({"amount": "0.01"}, {"target": "Other shop"}, {"nonce": "AAAAAAAAAAAAAAAAAAAAAA"}, {"revision": 99}):
        fails(approve(browser, "prop_latte", sign={**seen["intent"], **changed}), 403, "bad_signature")
    # The grant is in the bytes too: an answer for "once" doesn't cover "until".
    assertion = browser.passkey.get(challenge_for(seen["intent"]))
    body = {"decision": "approve", "revision": seen["revision"], "grant": "until", "grant_until": (dt.datetime.now().astimezone() + dt.timedelta(hours=6)).isoformat(timespec="seconds"),
            "signed_with": "auth", "assertion": assertion}
    fails(browser.post("/v1/proposals/prop_latte", body), 403, "bad_signature")


def test_another_devices_passkey_or_a_broken_signature_is_bad_signature(server):
    browser = ready(server, "One")
    other = ready(server, "Two")
    seen = browser.get("/v1/proposals/prop_latte").json()
    theirs = other.passkey.get(challenge_for(seen["intent"]))
    body = {"decision": "approve", "revision": seen["revision"], "grant": "once", "signed_with": "auth", "assertion": theirs}
    fails(browser.post("/v1/proposals/prop_latte", body), 403, "bad_signature")
    # My credential id on their signature: the signature doesn't verify with my key.
    fails(browser.post("/v1/proposals/prop_latte", {**body, "assertion": {**theirs, "credential_id": browser.passkey.id}}), 403, "bad_signature")
    mine = browser.passkey.get(challenge_for(seen["intent"]))
    broken = base64.urlsafe_b64decode(mine["signature"] + "==")
    mine["signature"] = base64.urlsafe_b64encode(broken[:-1] + bytes([broken[-1] ^ 1])).rstrip(b"=").decode()
    fails(browser.post("/v1/proposals/prop_latte", {**body, "assertion": mine}), 403, "bad_signature")


def test_tap_proposals_take_a_passkey_without_user_verified_but_auth_ones_dont(server):
    browser = ready(server)
    ok(approve(browser, "prop_table", signed_with="tap", flags=UP), contract.PROPOSAL)
    fails(approve(browser, "prop_latte", signed_with="tap", flags=UP | UV), 403, "bad_signature")  # auth needs auth
    fails(approve(browser, "prop_latte", signed_with="auth", flags=UP), 403, "bad_signature")
    ok(approve(browser, "prop_latte"), contract.PROPOSAL)


def test_a_replayed_answer_runs_nothing_and_counts_for_nothing_else(server):
    browser = ready(server)
    seen = browser.get("/v1/proposals/prop_latte").json()
    assertion = browser.passkey.get(challenge_for(seen["intent"]))
    body = {"decision": "approve", "revision": seen["revision"], "grant": "once", "signed_with": "auth", "assertion": assertion}
    first = ok(browser.post("/v1/proposals/prop_latte", body), contract.PROPOSAL)
    again = ok(browser.post("/v1/proposals/prop_latte", body), contract.PROPOSAL)  # the same decision: as it is now
    assert again["approved_by"] == first["approved_by"]
    other = browser.get("/v1/proposals/prop_landlord_email").json()
    fails(browser.post("/v1/proposals/prop_landlord_email", {**body, "revision": other["revision"]}), 403, "bad_signature")


def test_a_sign_count_that_goes_back_stops_the_browser_and_puts_a_card_on_today(server):
    browser = ready(server)
    phone_view = browser  # Today is read by the same browser before it is stopped
    ok(approve(browser, "prop_table", signed_with="tap"), contract.PROPOSAL)  # count 2
    copied = approve(browser, "prop_latte", count=1)  # a copy of the passkey, behind the real one
    fails(copied, 403, "bad_signature")
    devices = server.app.state.devices
    record = devices.by_id(browser.id)
    assert record["passkey"]["stopped"] is True and devices.can_approve(record) is False
    card = server.app.state.june.today.cards[f"card_passkey_{browser.id}"]
    assert "Work laptop" in card.title and card.actions[0].target == "june://devices"
    # Stopped: no approving, even with a good count, and no signing in with it again.
    assert phone_view.get("/v1/devices").status_code == 401  # signed out
    fails(sign_in(browser, count=10), 403, "bad_signature")


def test_a_stopped_browser_stays_signed_out_after_a_restart_even_if_its_sign_ins_werent_saved(server, web_settings, monkeypatch):
    browser = ready(server)
    other_session = browser.cookie
    sessions = server.app.state.web_sessions
    monkeypatch.setattr(sessions, "_save", lambda: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    ok(approve(browser, "prop_table", signed_with="tap"), contract.PROPOSAL)  # count 2, kept in devices.json
    fails(approve(browser, "prop_latte", count=1), 403, "bad_signature")
    monkeypatch.undo()
    # A restart: the sessions file still has the sign-in, since it couldn't be written. It must not come back.
    server.app.state.web_sessions = Sessions(web_settings.server.data_dir)
    assert server.app.state.web_sessions.device_of(other_session) == browser.id
    browser.cookie = other_session
    fails(browser.get("/v1/devices"), 401, "unauthorized")


def test_signing_out_is_saved_or_says_so(server, monkeypatch):
    browser = ready(server)
    copied = browser.cookie
    sessions = server.app.state.web_sessions
    monkeypatch.setattr("june_server.web.sessions.write_private", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    fails(browser.delete("/v1/web/session"), 503, "unavailable")
    fails(browser.get("/v1/devices"), 401, "unauthorized")  # it ended now, all the same
    assert Sessions(sessions._dir.parent).device_of(copied) == browser.id  # but the file still has it
    monkeypatch.undo()
    browser.cookie = copied
    assert browser.delete("/v1/web/session").status_code == 204  # trying again writes it
    assert Sessions(sessions._dir.parent).device_of(copied) is None


def test_synced_passkeys_that_always_send_zero_are_allowed(server):
    browser = ready(server, passkey=Authenticator(counts=False))
    ok(approve(browser, "prop_table", signed_with="tap"), contract.PROPOSAL)
    ok(approve(browser, "prop_latte"), contract.PROPOSAL)
    assert server.app.state.devices.by_id(browser.id)["passkey"]["sign_count"] == 0


# --- the session ----------------------------------------------------------------------------------------------


def test_requests_with_the_cookie_need_x_june_and_the_clients_origin(server):
    browser = ready(server)
    today = browser.get("/v1/today", same_site=False)  # a GET needs neither
    assert today.status_code == 200
    body = {"target_type": "card", "target_id": today.json()["cards"][0]["id"], "rating": "up"}
    fails(browser.post("/v1/feedback", body, same_site=False), 403, "forbidden")
    fails(browser.post("/v1/feedback", body, headers={"X-June": "0"}), 403, "forbidden")
    fails(browser.post("/v1/feedback", body, headers={"Origin": "https://evil.example"}), 403, "forbidden")
    fails(browser.post("/v1/feedback", body, headers={"Origin": "null"}), 403, "forbidden")
    assert browser.post("/v1/feedback", body).status_code == 204
    fails(browser.delete("/v1/pair", same_site=False), 403, "forbidden")
    fails(browser.post("/v1/web/session/options", same_site=False), 403, "forbidden")


def test_the_server_sends_no_cors_headers(server):
    browser = ready(server)
    for response in (
        browser.get("/v1/today", headers={"Origin": "https://evil.example"}),
        browser.request("OPTIONS", "/v1/feedback", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}),
    ):
        assert not any(name.lower().startswith("access-control-") for name in response.headers), response.headers


def test_signing_out_and_in_again_with_the_passkey(server):
    browser = ready(server)
    assert browser.delete("/v1/web/session").status_code == 204
    assert browser.cookie is None
    fails(browser.get("/v1/devices"), 401, "unauthorized")
    device = ok(sign_in(browser), DEVICE)
    assert device["id"] == browser.id and device["this_device"] is True and browser.cookie
    ok(approve(browser, "prop_latte"), contract.PROPOSAL)


def test_signing_in_checks_the_passkey_as_an_approval_does(server):
    browser = ready(server)
    browser.delete("/v1/web/session")
    for bend in ({"flags": UP}, {"origin": "https://evil.example"}, {"rp_id": "evil.example"}, {"cross_origin": True}):
        fails(sign_in(browser, **bend), 403, "bad_signature")
    stranger = Browser(server)
    stranger.passkey = Authenticator()
    fails(sign_in(stranger), 403, "bad_signature")  # not one of June's passkeys
    # A sign-in challenge is good once.
    options = browser.post("/v1/web/session/options").json()
    ok(browser.post("/v1/web/session", {"assertion": browser.passkey.get(options["challenge"])}), DEVICE)
    fails(browser.post("/v1/web/session", {"assertion": browser.passkey.get(options["challenge"])}), 403, "bad_signature")
    # An approval's answer is no sign-in.
    seen = browser.get("/v1/proposals/prop_latte").json()
    fails(browser.post("/v1/web/session", {"assertion": browser.passkey.get(challenge_for(seen["intent"]))}), 403, "bad_signature")


def test_session_options_need_no_sign_in_and_say_nothing_about_you(server):
    ready(server)
    answer = Browser(server).post("/v1/web/session/options")
    assert answer.status_code == 200, answer.text
    options = answer.json()
    assert set(options) == {"challenge", "rpId", "userVerification", "timeout"}  # no credential ids: nothing about you
    assert options["rpId"] == RP_ID and options["userVerification"] == "required"
    assert len(base64.urlsafe_b64decode(options["challenge"] + "=")) == 32


def test_unpairing_ends_the_session_at_once(server):
    phone = Phone10(server)
    browser = ready(server)
    let_in(phone, browser)
    server.cookies.clear()
    assert server.delete(f"/v1/devices/{browser.id}", headers=phone.headers()).status_code == 204
    fails(browser.get("/v1/devices"), 401, "unauthorized")
    # And a browser can unpair itself, even while it waits for the phone's OK (it only takes power away): the cookie is cleared and stops working.
    waiting_one = ready(server, "Waiting")
    assert waiting_one.delete("/v1/pair").status_code == 204 and waiting_one.cookie is None
    other = ready(server, "Other")
    let_in(phone, other)
    value = other.cookie
    assert other.delete("/v1/pair").status_code == 204 and other.cookie is None
    other.cookie = value
    fails(other.get("/v1/devices"), 401, "unauthorized")
    assert all(item["id"] != other.id for item in phone.get("/v1/devices").json())


def test_a_session_lasts_30_days_from_sign_in_and_7_days_unused(tmp_path):
    now = [1_000_000.0]
    sessions = Sessions(tmp_path, epoch=lambda: now[0])
    day = 24 * 3600
    value = sessions.start("dev_one")
    assert sessions.device_of(value) == "dev_one"
    now[0] += 7 * day - 60
    assert sessions.device_of(value) == "dev_one"  # used: the 7 days start again
    for _ in range(3):
        now[0] += 6 * day
        assert sessions.device_of(value) == "dev_one"
    now[0] += 6 * day  # 31 days after sign-in, though used every 6
    assert sessions.device_of(value) is None
    idle = sessions.start("dev_two")
    now[0] += 7 * day
    assert sessions.device_of(idle) is None
    # Only a hash of the cookie is kept on disk.
    kept = sessions.start("dev_three")
    assert kept not in (tmp_path / "web" / "sessions.json").read_text()
    assert Sessions(tmp_path, epoch=lambda: now[0]).device_of(kept) == "dev_three"  # and it outlives a restart


def test_a_read_browser_makes_a_passkey_to_sign_in_but_never_approves(server):
    phone = Phone10(server)  # a device that signs: a read browser waits for its OK like any other
    browser = pair(server, "Kitchen screen", scope="read")
    device = ok(register(browser), DEVICE)
    assert device["scope"] == "read" and device["can_approve"] is False and "proposal_id" not in device
    fails(browser.get("/v1/today"), 403, "not_approved")
    let_in(phone, browser)
    assert browser.get("/v1/today").status_code == 200
    fails(browser.post("/v1/feedback", {"target_type": "card", "target_id": "c", "rating": "up"}), 403, "wrong_scope")
    fails(approve(browser, "prop_latte"), 403, "wrong_scope")
    browser.delete("/v1/web/session")
    ok(sign_in(browser), DEVICE)


def test_the_live_browser_takes_no_cookie(server):
    """The live view types into signed-in pages, past every approval: a cookie alone never opens it, even from the
    web client's own page."""
    browser = ready(server)
    cookie = {"Cookie": f"{COOKIE}={browser.cookie}"}
    for headers in (cookie, {**cookie, "Origin": ORIGIN}, {**cookie, "Origin": "https://evil.example"}):
        server.cookies.clear()
        with pytest.raises(WebSocketDisconnect) as closed:
            with server.websocket_connect("/v1/browser/live", headers=headers):
                pass
        assert closed.value.code == 1008


# --- the client itself --------------------------------------------------------------------------------------


def test_the_client_is_served_with_a_strict_content_policy(server):
    page = server.get("/web/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    policy = page.headers["content-security-policy"]
    assert "default-src 'self'" in policy and "unsafe-inline" not in policy and "unsafe-eval" not in policy
    assert "frame-ancestors 'none'" in policy and "require-trusted-types-for 'script'" in policy
    assert page.headers["x-content-type-options"] == "nosniff"
    for name in ("app.js", "api.js", "passkey.js", "views.js", "style.css"):
        served = server.get(f"/web/{name}")
        assert served.status_code == 200 and served.headers["content-security-policy"] == policy
    fails(server.get("/web/../pyproject.toml"), 404, "not_found")
    fails(server.get("/web/sessions.py"), 404, "not_found")
    redirect = server.get("/web", follow_redirects=False)
    assert redirect.status_code == 308 and redirect.headers["location"] == "web/"


def test_the_client_has_a_screen_for_a_browser_that_waits_and_one_for_a_browser_turned_down():
    """A browser that waits for its owner's OK can ask only GET /pair and make its passkey (issue 651). The client reads its
    status when a call answers ``not_approved`` and shows the check code to compare, then the ending, with the server's words."""
    text = (STATIC / "app.js").read_text()
    assert 'get("pair")' in text and "not_approved" in text and "paired.waiting" in text and "me.waiting" in text
    assert "Waiting for approval on your other phone" in text and "This device wasn't approved. Pair again." in text
    assert "found.check_code" in text and "Pair again" in text
    assert ".code {" in (STATIC / "style.css").read_text()


def test_the_client_has_no_inline_code_and_nothing_from_other_sites():
    html = (STATIC / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html), "every script is a file"
    assert "<style" not in html and not re.search(r"\sstyle=", html) and not re.search(r"\son[a-z]+=", html)
    for path in STATIC.iterdir():
        text = path.read_text()
        assert not re.search(r"(?:src|href)=\"(?:https?:)?//", text), path.name
        assert not re.search(r"url\(\s*['\"]?(?:https?:)?//", text), path.name
        if path.suffix == ".js":
            assert not re.search(r"\b(innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval|new Function)\b", text), path.name
            assert not re.search(r"\bimport\s*\(?\s*['\"]https?:", text), path.name


def _until(ready, tries: int = 300):
    import time

    for _ in range(tries):
        found = ready()
        if found:
            return found
        time.sleep(0.01)
    return ready()


# --- the CBOR and COSE the checks read ----------------------------------------------------------------------


def test_cbor_refuses_what_ctap2_never_sends():
    assert webauthn.cbor_whole(cbor({1: 2, "a": [b"x", -7, True]})) == {1: 2, "a": [b"x", -7, True]}
    for bad in (
        b"\x9f\x01\xff",  # an indefinite-length array
        b"\xc0\x01",  # a tag
        b"\xfa\x00\x00\x00\x00",  # a float
        b"\xa2\x01\x01\x01\x02",  # the same key twice
        cbor(1) + b"\x00",  # something after the item
        b"\x5a\xff\xff\xff\xff",  # a byte string longer than what's there
        b"\x81" * 20 + b"\x01",  # nested too deep
    ):
        with pytest.raises(webauthn.Refused):
            webauthn.cbor_whole(bad)


def test_cose_keys_must_match_their_algorithm():
    good = Authenticator(ES256).cose()
    assert webauthn.cose_key(good)[0] == ES256
    for alg in (EDDSA, RS256):
        assert webauthn.cose_key(Authenticator(alg).cose())[0] == alg
    for bad in (
        cbor({1: 2, 3: ES256, -1: 2, -2: bytes(32), -3: bytes(32)}),  # P-384's curve id
        cbor({1: 2, 3: ES256, -1: 1, -2: bytes(32), -3: bytes(32)}),  # not a point on the curve
        cbor({1: 1, 3: ES256, -1: 6, -2: bytes(32)}),  # an Ed25519 key that says ES256
        cbor({1: 3, 3: RS256, -1: (2**1023 + 1).to_bytes(128, "big"), -2: b"\x01\x00\x01"}),  # RSA too short
        cbor({1: 2, 3: -35, -1: 2, -2: bytes(48), -3: bytes(48)}),  # ES384: not offered
    ):
        with pytest.raises(webauthn.Refused):
            webauthn.cose_key(bad)


def test_authenticator_data_with_anything_after_it_is_refused():
    data = hashlib.sha256(RP_ID.encode()).digest() + bytes([UP | UV]) + (1).to_bytes(4, "big")
    assert webauthn.authenticator_data(data).sign_count == 1
    with pytest.raises(webauthn.Refused):
        webauthn.authenticator_data(data + b"\x00")
    with pytest.raises(webauthn.Refused):
        webauthn.authenticator_data(data[:36])


def test_client_data_must_be_json_with_the_four_fields():
    good = json.dumps({"type": "webauthn.get", "challenge": "abc", "origin": ORIGIN}).encode()
    webauthn.client_data(good, "webauthn.get", "abc", ORIGIN)
    for raw, reason in [
        (b"not json", "client_data"),
        (json.dumps({"type": "webauthn.get", "challenge": "abc", "origin": ORIGIN, "crossOrigin": "false"}).encode(), "cross_origin"),
        (json.dumps({"type": "webauthn.get", "challenge": "abd", "origin": ORIGIN}).encode(), "challenge"),
        (json.dumps({"type": "webauthn.get", "challenge": "abc", "origin": ORIGIN + ":443"}).encode(), "origin"),
    ]:
        with pytest.raises(webauthn.Refused) as caught:
            webauthn.client_data(raw, "webauthn.get", "abc", ORIGIN)
        assert caught.value.reason == reason

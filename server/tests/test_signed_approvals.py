"""Signed approvals (contract 0.10): the phone signs what it approves, and the server checks it.

These tests play the phone. Each ``Phone`` makes its own two P-256 keys and signs the way the contract
says an app must: the intent's fields plus the decision and the grant, as one canonical JSON object,
written here with ``json.dumps`` (the contract's Python recipe), not with the server's own code.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import fails, ok
from phone import Phone
from june_server import clock, intents, signing
from june_server.app import create_app
from june_server.devices import Devices
from june_server.models import Intent, Proposal, ProposalDetail
from june_server.proposals import Proposals


class Device:
    """One paired device on the shared test client: its token goes on each of its requests."""

    def __init__(self, client: TestClient, paired: dict, phone: Phone | None = None) -> None:
        self.client, self.paired, self.phone = client, paired, phone
        self.id, self.token = paired["device_id"], paired["token"]

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, path: str, **more):
        return self.client.get(path, headers=self._auth(), **more)

    def post(self, path: str, body: dict | None = None):
        return self.client.post(path, json=body or {}, headers=self._auth())

    def put(self, path: str, body: dict):
        return self.client.put(path, json=body, headers=self._auth())

    def delete(self, path: str):
        return self.client.delete(path, headers=self._auth())

    def proposal(self, proposal_id: str) -> dict:
        return ok(self.get(f"/v1/proposals/{proposal_id}"), contract.PROPOSAL)

    def approve(self, proposal_id: str, key: str = "auth", *, sign_as: dict | None = None, **grant):
        """Approve, signing the intent the server shows (or ``sign_as``, to sign something else)."""
        seen = self.proposal(proposal_id)
        body = {"decision": "approve", "revision": seen["revision"], "grant": grant.get("grant", "once")}
        body.update({name: value for name, value in grant.items() if name != "grant"})
        if self.phone is not None:
            body["signature"] = self.phone.sign(sign_as or seen["intent"], key=key, **grant)
            body["signed_with"] = key
        return self.post(f"/v1/proposals/{proposal_id}", body)

    def approve_unsigned(self, proposal_id: str):
        return self.post(f"/v1/proposals/{proposal_id}", {"decision": "approve", "revision": self.proposal(proposal_id)["revision"]})


def request_for(owner: Device, device: Device) -> str:
    """The id of the owner's request to approve a device that waits. The device itself is given none (it follows nothing);
    its owner's list shows it."""
    found = next(item for item in ok(owner.get("/v1/devices"), [contract.DEVICE]) if item["id"] == device.id)
    return found["proposal_id"]


def switch_on(client: TestClient, device: Device) -> None:
    """The owner's OK, given at the terminal: the device's token works from now on."""
    assert client.app.state.devices.approve_here(device.id) is not None


def pair(client: TestClient, name: str = "iPhone", phone: Phone | None = None, scope: str | None = None, waits: bool = False) -> Device:
    """Pair a device. While a phone that signs is paired, a new device waits for its owner's OK and opens nothing until then (the contract's
    "Waiting for approval"). Most tests are about what a device that is in may do, so one that would wait is let in at the terminal as it
    pairs, and a test written without knowing the rule keeps passing. ``waits=True`` leaves it waiting: for the tests that are about
    waiting (``test_device_waits.py``) or about being let in."""
    body = {"code": PAIR_CODE, "device_name": name}
    if phone is not None:
        body["keys"] = phone.keys()
    if scope is not None:
        body["scope"] = scope
    device = Device(client, ok(client.post("/v1/pair", json=body), contract.PAIR), phone)
    if device.paired.get("waiting") and not waits:
        switch_on(client, device)
    return device


@pytest.fixture
def server(settings):
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        yield client


def finished(device: Device, proposal_id: str) -> dict:
    """The proposal once its action has run (the sample ones finish at once)."""
    for _ in range(200):
        seen = device.proposal(proposal_id)
        if seen["status"] not in ("waiting", "approved"):
            return seen
        device.client.portal.call(asyncio.sleep, 0.01)
    return seen


# --- the contract's test vector -----------------------------------------------------------------------------

VECTOR_CONTENT = "Order from Café Rouge at https://shop.example\n1 Latte, 6.75 USD\nTotal 6.75 USD\nPickup 8:10\n"
VECTOR_BYTES = (
    '{"amount":"6.75","currency":"USD","decision":"approve","digest":"7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa",'
    '"expires_at":"2026-12-02T09:00:00-05:00","grant":"once","kind":"purchase","nonce":"jzocXnudL0Bho8Xn-bHT5Q",'
    '"origin":"https://shop.example","proposal_id":"prop_7kq2","revision":2,"target":"Café Rouge","tier":"auth","v":1}'
)
VECTOR_KEY = "BE6nEVFL3V37KanAyyxPSokX1as8vijcMrcx5ox_gcPNUmUvY3tspDtGJBvJ4ntp4PbdM2-uzbe6tN7hp6Xy_e8"
VECTOR_SIGNATURE = "Rta6JMld2pqDivpFmuB7a_m35Nta4UbL00tsBdXUlUxdRlsHsmkuj00bcC-QCTpd9UWTEaVmUL0Kvg3ZPWNo_Q"


def test_the_contracts_test_vector_byte_for_byte():
    digest = intents.digest(VECTOR_CONTENT)
    assert digest == "7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa"
    intent = Intent(
        v=1, proposal_id="prop_7kq2", revision=2, kind="purchase", tier="auth", target="Café Rouge", origin="https://shop.example",
        amount="6.75", currency="USD", digest=digest, expires_at="2026-12-02T09:00:00-05:00", nonce="jzocXnudL0Bho8Xn-bHT5Q",
    )
    signed = intents.signed_bytes(intent, "approve")
    assert signed == VECTOR_BYTES.encode("utf-8")
    assert len(signed) == 352
    assert hashlib.sha256(signed).hexdigest() == "58138f0ae2136cc6056a41e1702cfbdcf3a9b1b9798a18ad84614e94e1f7de63"
    assert intents.verify(VECTOR_KEY, VECTOR_SIGNATURE, signed)
    for at in (0, 100, 351):  # any byte changed, and it no longer verifies
        changed = bytearray(signed)
        changed[at] ^= 1
        assert not intents.verify(VECTOR_KEY, VECTOR_SIGNATURE, bytes(changed))
    assert intents.fingerprint(VECTOR_KEY) == hashlib.sha256(base64.urlsafe_b64decode(VECTOR_KEY + "=")).hexdigest()


def test_the_canonical_form_takes_only_flat_strings_and_whole_numbers():
    assert intents.canonical({"b": 2, "a": 'say "hi" \\ / é'}) == '{"a":"say \\"hi\\" \\\\ / é","b":2}'.encode()
    for bad in ({"a": {"b": 1}}, {"a": [1]}, {"a": True}, {"a": None}, {"a": 1.5}, {"a": -1}, {"A": "x"}, {"a": "line\nbreak"}):
        with pytest.raises(ValueError):
            intents.canonical(bad)
    assert intents.clean("one\ntwo\tthree") == "one two three"  # control characters never reach an intent


def test_tiers_never_go_below_the_contracts_list():
    for kind in ("purchase", "payment", "browser.checkout", "mail.send", "message.send", "browser.signin", "command.run",
                 "mcp.connect", "device.add", "policy.change"):
        assert intents.tier_for(kind) == "auth", kind
    assert intents.tier_for("browser.click") == "tap"
    assert intents.tier_for("command.workspace") == "auth" and intents.tier_for("command.safe") == "auth"  # every command kind
    assert intents.tier_for("browser.click", amount="1.00") == "auth"  # anything that spends
    assert intents.tier_for("browser.click", at_least="tap") == "tap" and intents.tier_for("browser.click", at_least="auth") == "auth"
    assert intents.grant_options("device.add") == ["once"] and intents.grant_options("mcp.call") == ["once", "task", "until"]


# --- pairing with keys, devices and scopes ------------------------------------------------------------------


def test_the_first_phone_that_signs_can_approve_at_once(server):
    phone = pair(server, "iPhone", Phone())
    assert phone.paired["scope"] == "app" and phone.paired["can_approve"] is True and "proposal_id" not in phone.paired
    listed = ok(phone.get("/v1/devices"), [contract.DEVICE])
    assert [(item["id"], item["signs"], item["can_approve"], item.get("this_device")) for item in listed] == [(phone.id, True, True, True)]


def test_keys_must_be_p256_points(server):
    good = Phone().keys()
    for keys in ({**good, "tap": good["auth"]}, {**good, "auth": "A" * 87}, {"tap": good["tap"]}):
        fails(server.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone", "keys": keys}), 422, "invalid_request")


def test_scopes(server):
    reader = pair(server, "Dashboard", scope="read")
    tools = pair(server, "Claude", scope="mcp")
    assert reader.paired["can_approve"] is False and tools.paired["scope"] == "mcp"
    assert reader.get("/v1/proposals").status_code == 200  # reading is what read is for
    fails(reader.post("/v1/chat/messages", {"text": "hi"}), 403, "wrong_scope")
    fails(reader.post("/v1/proposals/prop_table", {"decision": "approve", "revision": 1}), 403, "wrong_scope")
    fails(tools.get("/v1/proposals"), 403, "wrong_scope")  # an mcp token only reaches /mcp
    assert tools.delete("/v1/pair").status_code == 204 and reader.delete("/v1/pair").status_code == 204
    fails(reader.get("/v1/proposals"), 401, "unauthorized")


def test_a_new_install_whose_first_app_signs_is_signed_only_from_its_first_pairing(server):
    moving = server.app.state.devices.moving
    assert moving.status() == {"signed_only": False, "unsigned_setup": True}
    phone = pair(server, "iPhone", Phone())
    assert moving.status() == {"signed_only": True, "unsigned_setup": False}
    later = pair(server, "Old iPad")  # no keys: with signed only on it can't approve
    assert later.paired["can_approve"] is False
    fails(later.approve_unsigned("prop_table"), 403, "signature_required")
    assert ok(phone.approve("prop_table", key="tap"), contract.PROPOSAL)["status"] == "approved"


def test_a_first_phone_that_signs_isnt_paired_if_signed_only_cant_be_saved(server, monkeypatch):
    """Signed only must never be on now and off after a restart: if signing.json can't be written, the pairing fails
    and nothing changes."""
    def full_disk(path, text, mode=0o600):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("june_server.saving.put", full_disk)  # every write the saver makes fails
    phone = Phone()
    body = {"code": PAIR_CODE, "device_name": "iPhone", "keys": phone.keys()}
    fails(server.post("/v1/pair", json=body), 503, "unavailable")
    devices = server.app.state.devices
    assert devices.records() == [] and devices.moving.status()["signed_only"] is False
    with pytest.raises(Exception) as refused:
        devices.moving.set_signed_only(False)
    assert getattr(refused.value, "code", "") == "unavailable"
    monkeypatch.undo()
    paired = pair(server, "iPhone", phone)  # the disk has room again: it pairs, and signed only starts on
    assert paired.paired["can_approve"] is True and devices.moving.signed_only is True


def test_a_new_install_whose_first_app_has_no_keys_stays_unsigned(server):
    pair(server, "Dashboard", scope="read")  # not an app device: it doesn't decide
    today = pair(server, "iPhone")
    phone = pair(server, "New iPhone", Phone())  # not the first app device: it doesn't turn signed only on
    assert server.app.state.devices.moving.status() == {"signed_only": False, "unsigned_setup": True}
    assert ok(today.approve_unsigned("prop_table"), contract.PROPOSAL)["approved_by"]["signed_with"] == "none"
    assert today.delete("/v1/pair").status_code == 204
    pair(server, "Another iPhone", Phone())  # the rule ran once, at the first pairing
    assert server.app.state.devices.moving.signed_only is False
    assert ok(phone.approve("prop_landlord_email"), contract.PROPOSAL)["status"] == "approved"
    saved = json.loads((server.app.state.settings.server.data_dir / signing.FILE).read_text())
    assert saved["first_app"] == today.id and saved["signed_only"] is False


def test_the_device_routes_leave_push_and_keys_to_their_own_routes(server):
    """``DELETE /devices/{id}`` only matches a device id, so a ``DELETE /devices/push`` (contract 0.9) reaches its own
    route even when that route is registered after this one."""
    from fastapi import Response

    phone = pair(server, "iPhone", Phone())
    server.app.router.add_api_route("/v1/devices/push", lambda: Response(status_code=204), methods=["DELETE"])
    assert phone.delete("/v1/devices/push").status_code == 204
    assert phone.delete("/v1/devices/keys").status_code == 405  # PUT only
    assert phone.get("/v1/devices").status_code == 200


def test_status_says_which_contract(server):
    from june_server import CONTRACT_VERSION

    phone = pair(server, "iPhone")
    assert ok(phone.get("/v1/status"), contract.STATUS)["contract"] == CONTRACT_VERSION


def test_mcp_takes_mcp_tokens_and_old_style_app_tokens_until_signed_only(server):
    """``/mcp`` takes only ``mcp`` tokens, except an ``app`` token without keys while signed only is off (a coding
    tool paired the old way)."""
    old_tool = pair(server, "Claude Code")  # app, no keys: the first app device, so signed only stays off
    reader, tools = pair(server, "Dashboard", scope="read"), pair(server, "Claude Code", scope="mcp")
    phone = pair(server, "iPhone", Phone())

    def status(device: Device) -> int:
        asked = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {device.token}"}
        return server.post("/mcp", json=asked, headers=headers).status_code

    assert (status(tools), status(old_tool), status(reader), status(phone)) == (200, 200, 401, 401)
    devices = server.app.state.devices
    devices.moving.set_signed_only(True, devices)
    assert (status(tools), status(old_tool)) == (200, 401)


def test_unpairing_another_device(server):
    phone, ipad = pair(server, "iPhone", Phone()), pair(server, "iPad")
    assert phone.delete(f"/v1/devices/{ipad.id}").status_code == 204
    fails(ipad.get("/v1/today"), 401, "unauthorized")
    fails(phone.delete(f"/v1/devices/{ipad.id}"), 404, "not_found")


# --- every proposal carries an intent ------------------------------------------------------------------------


def test_every_proposal_has_an_intent_and_its_content_hashes_to_the_digest(server):
    phone = pair(server, "iPhone", Phone())
    listed = ok(phone.get("/v1/proposals"), [contract.PROPOSAL])
    assert listed
    for proposal in listed:
        intent = proposal["intent"]
        assert intent["v"] == 1 and intent["proposal_id"] == proposal["id"] and intent["revision"] == proposal["revision"]
        assert proposal["tier"] == intent["tier"] and intent["expires_at"] == proposal["expires_at"]
        content = phone.get(f"/v1/proposals/{proposal['id']}/content")
        assert content.status_code == 200 and content.headers["content-type"] == "text/plain; charset=utf-8"
        assert hashlib.sha256(content.content).hexdigest() == intent["digest"]
    by_id = {proposal["id"]: proposal for proposal in listed}
    latte = by_id["prop_latte"]
    assert (latte["tier"], latte["intent"]["kind"], latte["intent"]["amount"]) == ("auth", "purchase", "6.75")
    assert "6.75" in phone.get("/v1/proposals/prop_latte/content").text
    assert by_id["prop_table"]["tier"] == "tap"
    assert by_id["prop_landlord_email"]["intent"]["kind"] == "mail.send" and by_id["prop_landlord_email"]["tier"] == "auth"
    fails(phone.get("/v1/proposals/prop_nope/content"), 404, "not_found")


def test_each_revision_has_a_new_intent(server):
    phone = pair(server, "iPhone", Phone())
    before = phone.proposal("prop_table")["intent"]
    edited = ok(phone.client.patch("/v1/proposals/prop_table", json={"edits": [{"detail_id": "time", "value": "8:30 pm"}]},
                                   headers={"Authorization": f"Bearer {phone.token}"}), contract.PROPOSAL)
    after = edited["intent"]
    assert after["revision"] == before["revision"] + 1 and after["nonce"] != before["nonce"] and after["digest"] != before["digest"]
    assert "8:30 pm" in phone.get("/v1/proposals/prop_table/content").text


# --- checking a signature -------------------------------------------------------------------------------------


def test_a_signed_approval_is_taken_and_says_which_key(server):
    phone = pair(server, "iPhone", Phone())
    approved = ok(phone.approve("prop_latte"), contract.PROPOSAL)
    assert approved["status"] == "approved"
    assert approved["approved_by"]["device_id"] == phone.id and approved["approved_by"]["signed_with"] == "auth"
    saved = server.app.state.june.proposals.approval("prop_latte")
    assert saved["signed_with"] == "auth" and saved["signature"] and saved["grant"] == "once"
    assert finished(phone, "prop_latte")["status"] == "done"
    # A tap proposal may be signed with either key.
    assert ok(phone.approve("prop_table", key="tap"), contract.PROPOSAL)["approved_by"]["signed_with"] == "tap"


def test_a_token_alone_cant_approve_for_a_device_that_signs(server):
    phone = pair(server, "iPhone", Phone())
    fails(phone.approve_unsigned("prop_table"), 403, "signature_required")
    assert phone.proposal("prop_table")["status"] == "waiting"
    # Denying needs no signature.
    assert ok(phone.post("/v1/proposals/prop_table", {"decision": "deny", "revision": 1}), contract.PROPOSAL)["status"] == "denied"


def test_todays_app_paired_after_the_change_still_approves_until_signed_only(server):
    """Until the iPhone app signs, nothing changes for it: a phone that sends no keys approves the 0.9 way,
    whenever it was paired, until signed only is on."""
    today = pair(server, "iPhone")
    assert today.paired["can_approve"] is True
    approved = ok(today.approve_unsigned("prop_latte"), contract.PROPOSAL)
    assert approved["approved_by"]["signed_with"] == "none" and approved["approved_by"]["device_id"] == today.id
    assert finished(today, "prop_latte")["status"] == "done"
    devices = server.app.state.devices
    phone = pair(server, "New iPhone", Phone())  # the first that signs: let in at once
    devices.moving.set_signed_only(True, devices)
    fails(today.approve_unsigned("prop_table"), 403, "signature_required")
    assert ok(today.get("/v1/devices"), [contract.DEVICE])[0]["can_approve"] is False
    assert ok(phone.approve("prop_table", key="tap"), contract.PROPOSAL)["status"] == "approved"


def test_a_tap_signature_on_an_auth_proposal_is_refused(server):
    phone = pair(server, "iPhone", Phone())
    body = fails(phone.approve("prop_latte", key="tap"), 403, "bad_signature")
    assert "Face ID" in body["error"]["message"]
    assert phone.proposal("prop_latte")["status"] == "waiting"


def test_a_signature_over_anything_else_is_refused(server):
    phone, other = pair(server, "iPhone", Phone()), Phone()
    intent = phone.proposal("prop_latte")["intent"]
    fails(phone.approve("prop_latte", sign_as={**intent, "amount": "0.01"}), 403, "bad_signature")  # not what it costs
    fails(phone.approve("prop_latte", sign_as={**intent, "target": "Another shop"}), 403, "bad_signature")
    stranger = Device(server, phone.paired, other)  # the right token, someone else's key
    fails(stranger.approve("prop_latte"), 403, "bad_signature")
    seen = phone.proposal("prop_latte")
    signed_deny = phone.phone.sign(seen["intent"], decision="deny")
    fails(phone.post("/v1/proposals/prop_latte", {"decision": "approve", "revision": 1, "signature": signed_deny, "signed_with": "auth"}), 403, "bad_signature")
    fails(phone.post("/v1/proposals/prop_latte", {"decision": "approve", "revision": 1, "signature": "x" * 86, "signed_with": "auth"}), 403, "bad_signature")
    assert phone.proposal("prop_latte")["status"] == "waiting"


def test_a_replayed_signature_is_refused(server):
    phone = pair(server, "iPhone", Phone())
    seen = phone.proposal("prop_table")
    body = {"decision": "approve", "revision": seen["revision"], "signature": phone.phone.sign(seen["intent"], key="tap"), "signed_with": "tap"}
    first = ok(phone.post("/v1/proposals/prop_table", body), contract.PROPOSAL)
    again = ok(phone.post("/v1/proposals/prop_table", body), contract.PROPOSAL)  # a lost response, sent again
    assert first["approved_by"] == again["approved_by"]  # the same answer, nothing run twice
    # The same signature on another proposal: its intent differs, so it doesn't verify.
    other = phone.proposal("prop_landlord_email")
    fails(phone.post("/v1/proposals/prop_landlord_email", {**body, "revision": other["revision"], "signed_with": "auth"}), 403, "bad_signature")


def test_a_nonce_counts_once(tmp_path):
    store = Proposals(0, path=tmp_path / "proposals.json")
    for name in ("prop_a", "prop_b"):
        store.add(Proposal(id=name, kind="other", title="A", summary="B", details=[], revision=1, can_undo=True, status="waiting"))

    def vet(_proposal):
        return signing.Approval("dev_1", "Phone", "tap", signature="sig", nonce="same-nonce")

    async def main():
        store.decide("prop_a", "approve", 1, vet=vet)
        with pytest.raises(Exception) as refused:
            store.decide("prop_b", "approve", 1, vet=vet)
        assert getattr(refused.value, "code", "") == "bad_signature"
        await store.stop()

    asyncio.run(main())
    # Kept across a restart.
    assert "same-nonce" in json.loads((tmp_path / "proposals.json").read_text())["nonces"]


def test_an_expired_or_changed_proposal_is_refused(server):
    phone = pair(server, "iPhone", Phone())
    june = server.app.state.june
    late = june.proposals.add(Proposal(id="prop_late", kind="other", title="Late", summary="Too late", details=[], revision=1, can_undo=True, status="waiting"))
    signed_late = {"decision": "approve", "revision": 1, "signature": phone.phone.sign(late.model_dump(mode="json")["intent"], key="tap"), "signed_with": "tap"}
    late.expires_at = clock.now() - dt.timedelta(minutes=1)
    fails(phone.post("/v1/proposals/prop_late", signed_late), 409, "expired")
    # Changed after the phone signed it: the new revision has a new intent, so the old signature is no good.
    seen = phone.proposal("prop_table")
    old = phone.phone.sign(seen["intent"], key="tap")
    phone.client.patch("/v1/proposals/prop_table", json={"edits": [{"detail_id": "time", "value": "9 pm"}]}, headers={"Authorization": f"Bearer {phone.token}"})
    fails(phone.post("/v1/proposals/prop_table", {"decision": "approve", "revision": 1, "signature": old, "signed_with": "tap"}), 409, "conflict")
    fails(phone.post("/v1/proposals/prop_table", {"decision": "approve", "revision": 2, "signature": old, "signed_with": "tap"}), 403, "bad_signature")


def test_approving_while_paused_is_refused_except_your_own_settings(server):
    phone = pair(server, "iPhone", Phone())
    server.app.state.sentinel.pause("hold on", by="terminal")
    fails(phone.approve("prop_table", key="tap"), 409, "paused")
    newcomer = pair(server, "iPad", Phone(), waits=True)  # letting a device in only changes your own devices
    assert ok(phone.approve(request_for(phone, newcomer)), contract.PROPOSAL)["status"] == "approved"


def test_a_cap_set_in_the_sentinels_policy_counts(server):
    phone = pair(server, "iPhone", Phone())
    Path(server.app.state.sentinel.policy_path).write_text(json.dumps({"daily_spending_cap": "5"}))
    body = fails(phone.approve("prop_latte"), 403, "over_limit")
    assert "spending cap of 5" in body["error"]["message"]


# --- checked again before it runs -----------------------------------------------------------------------------


def test_content_changed_after_approval_fails_and_nothing_runs(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "tidy.sh").write_text("rm -f old.log\n")
    store = Proposals(0)
    ran: list[str] = []

    async def run() -> tuple[bool, str]:
        ran.append("ran")
        return True, "Done"

    proposal = Proposal(id="prop_cmd", kind="other", title="Run a command", summary="Tidy up",
                        details=[ProposalDetail(id="command", label="Command", value="sh tidy.sh", editable=False)],
                        revision=1, can_undo=False, status="waiting")
    store.add(proposal, action=run, intent=intents.parts("command.run", ".", lambda: intents.command_content("sh tidy.sh", "", workspace)))
    assert "rm -f old.log" in store.content("prop_cmd")  # the script itself is part of what is signed
    heard_no: list[str] = []
    store._on_changed["prop_cmd"] = lambda: heard_no.append("no")

    async def main():
        store.decide("prop_cmd", "approve", 1, vet=lambda _p: signing.Approval("dev_1", "Phone", "auth", signature="s", nonce=proposal.intent.nonce))
        (workspace / "tidy.sh").write_text("rm -rf ~\n")  # edited after the approval, before it runs
        await asyncio.sleep(0.05)
        await store.stop()

    asyncio.run(main())
    assert ran == [] and proposal.status == "failed" and "changed after you approved" in proposal.result
    assert heard_no == ["no"]  # whoever waited on it (a Desk task) hears no


def test_a_commands_content_follows_cd_and_fingerprints_the_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "repo").mkdir(parents=True)
    (workspace / "repo" / "setup.sh").write_text("echo setting up\n")
    (workspace / "notes.txt").write_text("hello\n")
    before = intents.command_content("cd repo && sh setup.sh", "", workspace, workspace)
    assert "echo setting up" in before and "repo/setup.sh" in before  # the script behind the cd is shown and signed
    assert "Workspace fingerprint:" in before
    assert intents.command_content("cd repo && sh setup.sh", "", workspace, workspace) == before  # nothing changed: the same
    (workspace / "notes.txt").write_text("changed, and longer\n")  # any file in the workspace changed stops the run
    assert intents.command_content("cd repo && sh setup.sh", "", workspace, workspace) != before
    (workspace / "yarn.lock").write_text("left-pad 1.0\n")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "index").write_text("one\n")
    locked = intents.command_content("yarn install", "", workspace, workspace)
    (workspace / ".git" / "index").write_text("two, after a git status\n")  # git rewrites its index when it reads
    assert intents.command_content("yarn install", "", workspace, workspace) == locked
    (workspace / "yarn.lock").write_text("left-pad 9.9\n")  # a project's lock file counts
    assert intents.command_content("yarn install", "", workspace, workspace) != locked
    touched = intents.command_content("make", "", workspace, workspace)
    os.utime(workspace / "notes.txt", ns=(1, 1))  # the same bytes, an older time: make would decide differently
    assert intents.command_content("make", "", workspace, workspace) != touched
    os.mkfifo(workspace / "pipe")  # nobody writes to it: never opened, so the fingerprint can't hang on it
    (workspace / "locked.txt").write_text("secret\n")
    (workspace / "locked.txt").chmod(0)
    try:
        listed = intents.fingerprint_folder(workspace)
        assert listed.startswith("Workspace fingerprint:")
        (workspace / "locked.txt").chmod(0o600)
        (workspace / "locked.txt").unlink()
        assert intents.fingerprint_folder(workspace) != listed  # a file it couldn't read still counted
    finally:
        if (workspace / "locked.txt").exists():
            (workspace / "locked.txt").chmod(0o600)
    outside = tmp_path / "secret.sh"
    outside.write_text("never shown\n")
    assert "never shown" not in intents.command_content("sh ../secret.sh", "", workspace, workspace)
    assert "echo" in intents.command_content("echo " + "x" * 900 + " > made.txt", "", workspace, workspace)  # no file can be named that


def test_a_proposal_nobody_described_needs_face_id_unless_it_can_be_undone():
    def tier(**fields):
        made = Proposal(id="prop_x", kind="other", title="T", summary="S", details=[], revision=1, can_undo=True, status="waiting")
        made = made.model_copy(update=fields)
        return intents.tier_for(intents.from_proposal(made).kind, None, intents.from_proposal(made).at_least)

    assert tier() == "auth"  # other: Face ID
    assert tier(kind="booking", can_undo=False) == "auth"
    assert tier(kind="booking", can_undo=True) == "tap"


def test_a_cart_total_that_changed_stops_the_purchase(server):
    phone = pair(server, "iPhone", Phone())
    june = server.app.state.june
    cart = {"total": "6.75"}
    ran: list[str] = []

    async def buy() -> tuple[bool, str]:
        ran.append("bought")
        return True, "Bought"

    june.proposals.add(
        Proposal(id="prop_cart", kind="purchase", title="Buy", summary="A latte", details=[], revision=1, can_undo=False, status="waiting"),
        action=buy, intent=intents.parts("purchase", "Café Rouge", lambda: f"Total {cart['total']} USD\n", origin="https://shop.example"),
    )
    approval = phone.proposal("prop_cart")
    cart["total"] = "67.50"  # the shop changed the cart after the phone looked; the phone still signs what it saw
    phone.post("/v1/proposals/prop_cart", {"decision": "approve", "revision": 1, "signature": phone.phone.sign(approval["intent"]), "signed_with": "auth"})
    done = finished(phone, "prop_cart")
    assert done["status"] == "failed" and ran == []


# --- new devices ----------------------------------------------------------------------------------------------


def test_a_new_device_cant_approve_until_one_that_signs_lets_it_in(server):
    phone = pair(server, "iPhone", Phone())
    ipad = pair(server, "iPad", Phone(), waits=True)
    asked = request_for(phone, ipad)
    assert ipad.paired["can_approve"] is False and ipad.paired["waiting"] is True and "proposal_id" not in ipad.paired and asked
    fails(ipad.get("/v1/proposals"), 403, "not_approved")  # it waits: nothing opens, approving least of all
    listed = {item["id"]: item for item in ok(phone.get("/v1/devices"), [contract.DEVICE])}
    assert listed[ipad.id]["can_approve"] is False and listed[ipad.id]["proposal_id"] == asked
    letting_in = phone.proposal(asked)
    assert (letting_in["tier"], letting_in["intent"]["kind"], letting_in["intent"]["target"]) == ("auth", "device.add", ipad.id)
    assert letting_in["grant_options"] == ["once"]
    assert intents.fingerprint(ipad.phone.keys()["auth"]) in phone.get(f"/v1/proposals/{asked}/content").text
    fails(phone.approve(asked, key="tap"), 403, "bad_signature")  # a new device needs Face ID
    fails(ipad.post(f"/v1/proposals/{asked}", {"decision": "approve", "revision": 1}), 403, "not_approved")  # it can't let itself in
    assert ok(phone.approve(asked), contract.PROPOSAL)["status"] == "approved"
    assert finished(phone, asked)["status"] == "done"
    assert ok(ipad.approve("prop_table", key="tap"), contract.PROPOSAL)["approved_by"]["device_id"] == ipad.id


def test_a_device_without_keys_also_waits_once_a_device_signs(server):
    """Leaving the keys out doesn't skip being let in: once a device signs, a new app device waits for it."""
    today = pair(server, "iPhone")  # first, no keys: in at once, signed only stays off
    phone = pair(server, "New iPhone", Phone())  # nobody signed yet: in at once
    tablet = pair(server, "iPad", waits=True)  # no keys, but a device signs now
    asked = request_for(phone, tablet)
    assert tablet.paired["can_approve"] is False and asked
    fails(tablet.get("/v1/today"), 403, "not_approved")
    content = phone.get(f"/v1/proposals/{asked}/content").text
    assert "Keys: none" in content and tablet.id in content
    fails(today.approve_unsigned(asked), 403, "signature_required")  # a device.add needs a signature once one signs
    assert ok(phone.approve(asked), contract.PROPOSAL)["status"] == "approved"
    assert finished(phone, asked)["status"] == "done"
    assert ok(tablet.approve_unsigned("prop_table"), contract.PROPOSAL)["approved_by"]["signed_with"] == "none"
    # A device that is in and adds keys now asks to approve with them: the request shows the keys it sent.
    waiting = pair(server, "Old Mac")
    waiting.phone = Phone()
    second = ok(waiting.put("/v1/devices/keys", waiting.phone.keys()), contract.DEVICE)["proposal_id"]
    assert intents.fingerprint(waiting.phone.keys()["auth"]) in phone.get(f"/v1/proposals/{second}/content").text


def test_keys_added_after_a_let_in_was_approved_stop_it(server):
    """The owner approved letting in a device without keys; before that runs, the device sends keys. The keys
    were never shown, so the device isn't let in."""
    pair(server, "iPhone")
    phone = pair(server, "New iPhone", Phone())
    tablet = pair(server, "iPad", waits=True)
    asked = request_for(phone, tablet)
    june, devices = server.app.state.june, server.app.state.devices

    def keys_arrive():
        """Keys on the record after the approval: a device that waits can't send them (``PUT /devices/keys`` refuses), so this
        reaches into the file, as a bug would."""
        with devices._changing():
            devices._by_id(tablet.id)["keys"] = Phone().keys()
            devices._save()

    async def race():
        intent = june.proposals.get(asked).intent
        june.proposals.decide(asked, "approve", 1, vet=lambda _p: signing.Approval(phone.id, "New iPhone", "auth", signature="s", nonce=intent.nonce))
        keys_arrive()  # after the approval, before it runs
        for _ in range(200):
            if june.proposals.get(asked).status != "approved":
                break
            await asyncio.sleep(0.01)

    server.portal.call(race)
    assert june.proposals.get(asked).status == "failed"
    assert devices.record(tablet.token)["let_in"] is False and devices.record(tablet.token)["held"] is True
    assert devices.let_in(tablet.id, None) is False  # and the store itself refuses keys it wasn't shown


def test_a_desk_approval_for_any_command_kind_needs_face_id_and_covers_the_workspace(server, tmp_path):
    june = server.app.state.june
    task_id = next(task.id for task in june.tasks.all() if task.status == "needs_you")
    run = june.tasks.get(task_id)
    data = {"id": "apr_git_1", "title": "Commit the notes", "command": "git commit -am notes", "explain": "Local git"}
    june._desk_proposal(run, data, kind="command.workspace")
    made = june.proposals.get(data["proposal_id"])
    assert (made.tier, made.intent.kind) == ("auth", "command.workspace")
    assert "Command: git commit -am notes" in june.proposals.content(made.id)


def test_an_answer_and_an_expiry_at_the_same_moment_keep_the_answer(server):
    phone = pair(server, "iPhone", Phone())
    stranger = pair(server, "Unknown", Phone(), waits=True)
    asked = request_for(phone, stranger)
    assert ok(phone.post(f"/v1/proposals/{asked}", {"decision": "deny", "revision": 1}), contract.PROPOSAL)["status"] == "denied"
    server.app.state.june.proposals.expire(asked)  # a PUT /devices/keys racing the no: it can't overwrite it
    assert phone.proposal(asked)["status"] == "denied"
    fails(stranger.get("/v1/today"), 403, "not_approved")


def test_saying_no_to_a_new_device_unpairs_it(server):
    phone = pair(server, "iPhone", Phone())
    stranger = pair(server, "Unknown", Phone(), waits=True)
    assert ok(phone.post(f"/v1/proposals/{request_for(phone, stranger)}", {"decision": "deny", "revision": 1}), contract.PROPOSAL)["status"] == "denied"
    fails(stranger.get("/v1/today"), 403, "not_approved")


def test_an_outside_apps_sign_in_always_needs_face_id(moved):
    """Letting an app in over MCP has no pairing code behind it: a Face ID signature from any device, even an
    older one before signed only and before any device signs (contract 0.10, Outside apps)."""
    server, old = moved
    redirect = "https://claude.ai/api/mcp/auth_callback"
    server.app.state.connect.store.open_registration()  # closed unless the owner opens it
    app = server.post("/oauth/register", json={
        "client_name": "Claude", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "token_endpoint_auth_method": "none",
    }).json()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(b"v" * 50).digest()).rstrip(b"=").decode()
    started = server.get("/oauth/authorize", follow_redirects=False, params={
        "client_id": app["client_id"], "redirect_uri": redirect, "response_type": "code", "state": "s",
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    assert started.status_code == 302
    connect = next(p for p in ok(old.get("/v1/proposals", params={"status": "waiting"}), [contract.PROPOSAL]) if p["title"].startswith("Connect "))
    intent = connect["intent"]
    assert (intent["kind"], connect["tier"], intent["origin"]) == ("device.add", "auth", "https://claude.ai")
    assert app["client_id"] in intent["target"] and connect["grant_options"] == ["once"]
    # An older device may approve other things unsigned, but never this, and no device signs yet.
    assert ok(old.approve_unsigned("prop_table"), contract.PROPOSAL)["status"] == "approved"
    body = fails(old.approve_unsigned(connect["id"]), 403, "signature_required")
    assert "Face ID" in body["error"]["message"]
    phone = pair(server, "iPhone", Phone())
    fails(phone.approve(connect["id"], key="tap"), 403, "bad_signature")
    assert ok(phone.approve(connect["id"]), contract.PROPOSAL)["approved_by"]["signed_with"] == "auth"


# --- moving to 0.10 -------------------------------------------------------------------------------------------


@pytest.fixture
def moved(settings):
    """A server that had one device (an older iPhone) when it moved to signed approvals."""
    data = settings.server.data_dir
    token = Devices(data, fixed_code=PAIR_CODE).pair(PAIR_CODE, "Old iPhone")
    (data / signing.FILE).unlink()  # as if signed approvals came after this device paired
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        old = Device(client, {"device_id": client.app.state.devices.id_of(token), "token": token})
        yield client, old


def test_an_older_device_approves_unsigned_until_signed_only(moved):
    server, old = moved
    assert json.loads((server.app.state.settings.server.data_dir / signing.FILE).read_text())["paired_before"] == [old.id]
    listed = ok(old.get("/v1/devices"), [contract.DEVICE])
    assert (listed[0]["signs"], listed[0]["can_approve"]) == (False, True)
    approved = ok(old.approve_unsigned("prop_table"), contract.PROPOSAL)
    assert approved["approved_by"]["signed_with"] == "none" and approved["approved_by"]["device_id"] == old.id
    devices = server.app.state.devices
    with pytest.raises(Exception) as locked_out:  # signed only needs a device that signs
        devices.moving.set_signed_only(True, devices)
    assert getattr(locked_out.value, "code", "") == "conflict"
    phone = pair(server, "iPhone", Phone())
    assert phone.paired["can_approve"] is True  # nobody signed yet: the code is the proof
    # Once a device signs, an old token can't let a new device in.
    newcomer = pair(server, "iPad", Phone(), waits=True)
    fails(old.approve_unsigned(request_for(phone, newcomer)), 403, "signature_required")
    devices.moving.set_signed_only(True, devices)
    fails(old.approve_unsigned("prop_landlord_email"), 403, "signature_required")
    assert ok(phone.approve("prop_landlord_email"), contract.PROPOSAL)["status"] == "approved"


def test_a_server_that_had_devices_keeps_signed_only_off_when_a_phone_that_signs_pairs(moved):
    server, old = moved
    pair(server, "iPhone", Phone())
    assert server.app.state.devices.moving.signed_only is False
    assert ok(old.approve_unsigned("prop_table"), contract.PROPOSAL)["status"] == "approved"


def test_an_older_device_adds_its_keys_once(moved):
    server, old = moved
    keys = Phone()
    added = ok(old.put("/v1/devices/keys", keys.keys()), contract.DEVICE)
    assert added["signs"] is True and added["can_approve"] is True and added["this_device"] is True  # nobody signed before it
    fails(old.put("/v1/devices/keys", Phone().keys()), 409, "conflict")  # keys are never replaced
    old.phone = keys
    fails(old.approve_unsigned("prop_table"), 403, "signature_required")  # from now on it signs
    assert ok(old.approve("prop_table", key="tap"), contract.PROPOSAL)["approved_by"]["signed_with"] == "tap"
    fresh = pair(server, "iPad")  # any device without keys may add them once; another signs, so it waits
    waiting = ok(fresh.put("/v1/devices/keys", Phone().keys()), contract.DEVICE)
    assert waiting["signs"] is True and waiting["can_approve"] is False and waiting["proposal_id"]


def test_an_older_device_adding_keys_waits_when_another_signs(settings):
    data = settings.server.data_dir
    registry = Devices(data, fixed_code=PAIR_CODE)
    old_token, other_token = registry.pair(PAIR_CODE, "Old iPhone"), registry.pair(PAIR_CODE, "Old iPad")
    (data / signing.FILE).unlink()
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as server:
        first = Device(server, {"device_id": server.app.state.devices.id_of(old_token), "token": old_token}, Phone())
        second = Device(server, {"device_id": server.app.state.devices.id_of(other_token), "token": other_token}, Phone())
        assert ok(first.put("/v1/devices/keys", first.phone.keys()), contract.DEVICE)["can_approve"] is True
        waiting = ok(second.put("/v1/devices/keys", second.phone.keys()), contract.DEVICE)
        assert waiting["can_approve"] is False and waiting["proposal_id"].startswith("prop_dev_")
        assert ok(first.approve(waiting["proposal_id"]), contract.PROPOSAL)["status"] == "approved"
        assert finished(first, waiting["proposal_id"])["status"] == "done"
        assert ok(second.approve("prop_table", key="tap"), contract.PROPOSAL)["status"] == "approved"


# --- grants ---------------------------------------------------------------------------------------------------


class FakeGrants:
    def __init__(self) -> None:
        self.made: list[dict] = []

    def add(self, **fields):
        self.made.append(fields)
        return fields


def test_a_grant_is_signed_checked_and_handed_to_the_grants_store(server):
    phone = pair(server, "iPhone", Phone())
    grants = server.app.state.june.grants = FakeGrants()
    until = (clock.now() + dt.timedelta(days=2)).replace(microsecond=0).isoformat()
    seen = phone.proposal("prop_latte")
    # Signed as once, sent as until: widened on the way, so refused.
    fails(phone.post("/v1/proposals/prop_latte", {
        "decision": "approve", "revision": 1, "signature": phone.phone.sign(seen["intent"], key="auth"), "signed_with": "auth",
        "grant": "until", "grant_until": until, "grant_cap": "20.00",
    }), 403, "bad_signature")
    fails(phone.approve("prop_latte", grant="until", grant_cap="20.00"), 422, "invalid_request")  # until needs grant_until
    fails(phone.approve("prop_latte", grant="task"), 422, "invalid_request")  # money needs a cap
    # Only once: a new device, and a kind the gate never asks about (a booking), so a grant on it could never be used.
    newcomer = pair(server, "iPad", Phone(), waits=True)
    fails(phone.approve(request_for(phone, newcomer), grant="task"), 422, "invalid_request")
    fails(phone.approve("prop_table", key="tap", grant="until", grant_until=until), 422, "invalid_request")
    assert grants.made == []
    # Grants may spend only up to the daily Just do it limit (Autonomy): with none set, a grant for money is refused.
    fails(phone.approve("prop_latte", grant="until", grant_until=until, grant_cap="20.00"), 422, "invalid_request")
    server.app.state.sentinel.autonomy.set(money={"just_do_it": Decimal("40")})
    approved = ok(phone.approve("prop_latte", grant="until", grant_until=until, grant_cap="20.00"), contract.PROPOSAL)
    assert approved["status"] == "approved"
    [made] = grants.made
    assert (made["kind"], made["target"], made["mode"], made["proposal_id"]) == (seen["intent"]["kind"], seen["intent"]["target"], "until", "prop_latte")
    assert made["until"] == dt.datetime.fromisoformat(until) and made["approved_by"].signed_with == "auth"
    assert (made["cap"].amount, made["cap"].currency) == ("20.00", seen["intent"]["currency"])
    assert server.app.state.june.proposals.approval("prop_latte")["grant_until"] == until


def test_an_approval_with_a_grant_makes_one_in_the_grants_store(settings):
    """The real store: a signed grant on the latte is kept, listed on ``GET /grants`` and ended by ``DELETE``.
    Commands are approved once at a time: their card offers nothing more, and a grant on one is refused."""
    settings.server.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.server.data_dir / "sentinel.json").write_text(json.dumps({"just_do_it_cap": "40"}))  # grants may spend
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as server:
        phone = pair(server, "iPhone", Phone())
        store = server.app.state.june.grants
        until = (clock.now() + dt.timedelta(days=2)).replace(microsecond=0).isoformat()
        seen = phone.proposal("prop_latte")
        assert seen["grant_options"] == ["once", "task", "until"]
        ok(phone.approve("prop_latte", grant="until", grant_until=until, grant_cap="20.00"), contract.PROPOSAL)
        [made] = store.active()
        assert (made.kind, made.target, made.scope, made.proposal_id) == ("purchase", seen["intent"]["target"], "until", "prop_latte")
        assert (made.cap, made.device_id, made.signed_with) == ("20.00", phone.id, "auth")
        assert dt.datetime.fromisoformat(made.expires_at) == dt.datetime.fromisoformat(until)
        listed = phone.get("/v1/grants")
        assert listed.status_code == 200 and [(grant["id"], grant["proposal_id"]) for grant in listed.json()] == [(made.id, "prop_latte")]
        assert phone.delete(f"/v1/grants/{made.id}").status_code == 204
        assert store.active() == []

        _, approval = waiting_approval(phone)
        command = phone.proposal(approval["proposal_id"])
        assert command["intent"]["kind"] == "command.run" and command["grant_options"] == ["once"]
        fails(phone.approve(command["id"], grant="task"), 422, "invalid_request")
        assert store.active() == []


def test_removing_the_phone_that_signed_a_grant_ends_it_and_the_same_action_asks_again(settings):
    """The real order: a second phone that signs approves with an ``until`` grant (the real route, a signed approval), the
    owner's phone removes that phone, the grant is no longer listed and no longer covers the next one."""
    settings.server.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.server.data_dir / "sentinel.json").write_text(json.dumps({"just_do_it_cap": "40"}))  # grants may spend
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as server:
        owner = pair(server, "iPhone", Phone())
        second = pair(server, "iPad", Phone(), waits=True)
        ok(owner.approve(request_for(owner, second)), contract.PROPOSAL)  # let in: it signs now
        store = server.app.state.june.grants
        until = (clock.now() + dt.timedelta(days=2)).replace(microsecond=0).isoformat()
        seen = second.proposal("prop_latte")
        ok(second.approve("prop_latte", grant="until", grant_until=until, grant_cap="20.00"), contract.PROPOSAL)
        [made] = store.active()
        assert made.device_id == second.id and made.signed_with == "auth"
        assert [grant["id"] for grant in owner.get("/v1/grants").json()] == [made.id]
        assert store.covering(made.kind, made.target, cost=seen["intent"].get("amount")) is not None  # it covers the next one

        assert owner.delete(f"/v1/devices/{second.id}").status_code == 204

        assert owner.get("/v1/grants").json() == []
        assert store.active() == []
        assert store.covering(made.kind, made.target, cost=seen["intent"].get("amount")) is None  # the next one is a card again
        assert not store.still(made.id)  # and what was already on its way finds it gone


def test_made_by_is_set_by_the_server_never_taken_from_a_request_or_a_stored_proposal(settings):
    """A grant is marked a device's where the approve route makes it. A body that says otherwise, or a stored proposal that
    carries the word, cannot make a terminal or job grant: the only code that passes those values runs at the terminal or in
    a job, and no route reads the field."""
    settings.server.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.server.data_dir / "sentinel.json").write_text(json.dumps({"just_do_it_cap": "40"}))
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as server:
        phone = pair(server, "iPhone", Phone())
        store = server.app.state.june.grants
        until = (clock.now() + dt.timedelta(days=2)).replace(microsecond=0).isoformat()
        # A stored proposal and its saved approval that carry the word: nothing reads it.
        june = server.app.state.june
        june.proposals._resume["prop_latte"] = {"made_by": "terminal"}
        june.proposals._approvals["prop_latte"] = {"made_by": "job"}
        # A body that carries it: ignored. The grant that comes out is a device's.
        seen = phone.proposal("prop_latte")
        grant = {"grant": "until", "grant_until": until, "grant_cap": "20.00"}
        body = {
            "decision": "approve", "revision": seen["revision"], "signed_with": "auth",
            "signature": phone.phone.sign(seen["intent"], key="auth", **grant), **grant, "made_by": "terminal",
        }
        answer = phone.post("/v1/proposals/prop_latte", body)
        assert answer.status_code == 200, answer.text  # the field is ignored, not read
        assert [made.made_by for made in store.active()] == ["device"]


# --- Desk approvals are proposals -----------------------------------------------------------------------------


def waiting_approval(device: Device) -> tuple[str, dict]:
    """The sample task waiting for an OK, and its approval event (the stream stays open while it waits)."""
    task = next(task for task in device.get("/v1/tasks").json() if task["status"] == "needs_you")
    events = device.client.app.state.june.tasks.get(task["id"]).events
    approval = next(data for name, data in events if name == "approval")
    contract.check(approval, contract.TASK_EVENTS["approval"])
    return task["id"], approval


def test_a_desk_approval_is_a_signed_proposal(server):
    phone = pair(server, "iPhone", Phone())
    task_id, approval = waiting_approval(phone)
    proposal = phone.proposal(approval["proposal_id"])
    assert (proposal["intent"]["kind"], proposal["tier"]) == ("command.run", "auth")
    assert approval["command"] in phone.get(f"/v1/proposals/{approval['proposal_id']}/content").text
    # The old route: unsigned, so not from a device that signs.
    fails(phone.post(f"/v1/tasks/{task_id}/approvals/{approval['id']}", {"decision": "approve"}), 403, "signature_required")
    assert ok(phone.approve(approval["proposal_id"]), contract.PROPOSAL)["status"] == "approved"
    for _ in range(200):
        task = next(task for task in phone.get("/v1/tasks").json() if task["id"] == task_id)
        if task["status"] == "done":
            break
        server.portal.call(asyncio.sleep, 0.01)
    assert task["status"] == "done"


def test_the_old_desk_route_still_works_for_an_older_device(moved):
    server, old = moved
    task_id, approval = waiting_approval(old)
    assert old.post(f"/v1/tasks/{task_id}/approvals/{approval['id']}", {"decision": "approve"}).status_code == 204
    decided = old.proposal(approval["proposal_id"])
    assert decided["status"] in ("approved", "done") and decided["approved_by"]["signed_with"] == "none"

"""An approval card, end to end: what the server accepts, what it turns down, and that what was approved runs once."""

from __future__ import annotations

import contract
from helpers import fails, ok
from phone import Phone

from .harness.flows import audit, command_card, started, workspace


def test_a_command_card_needs_the_right_signature_and_runs_once(june, phone, model):
    card = command_card(phone, model, "touch made-once.txt")
    pid = card["id"]
    contract.check(card, contract.PROPOSAL)
    assert (card["status"], card["tier"], card["grant_options"]) == ("waiting", "auth", ["once"])
    assert card["intent"]["kind"] == "command.run"

    fails(phone.approve(pid, signed=False), 403, "signature_required")  # a token alone is not an approval
    seen = phone.proposal(pid)
    forged = {"decision": "approve", "revision": seen["revision"], "grant": "once", "signed_with": "auth",
              "signature": Phone().sign(seen["intent"])}  # signed by a phone this server has never met
    fails(phone.post(f"/proposals/{pid}", forged), 403, "bad_signature")
    fails(phone.approve(pid, key="tap"), 403, "bad_signature")  # a command needs the key that asks for Face ID
    fails(phone.approve(pid, sign={**seen["intent"], "target": "somewhere-else"}), 403, "bad_signature")  # not what was shown
    assert phone.proposal(pid)["status"] == "waiting"
    assert not (workspace(june) / "made-once.txt").exists()  # none of that ran anything

    body = phone.approval(pid)
    approved = ok(phone.post(f"/proposals/{pid}", body), contract.PROPOSAL)
    assert approved["status"] == "approved"
    assert (approved["approved_by"]["device_id"], approved["approved_by"]["signed_with"]) == (phone.id, "auth")
    finished = phone.finished(pid)
    assert finished["status"] == "done" and (workspace(june) / "made-once.txt").exists()
    assert started(june, pid) == 1

    again = phone.post(f"/proposals/{pid}", body)  # the same signed request, sent again (a lost answer, a second tap)
    assert again.status_code == 200 and again.json()["status"] == "done"
    assert phone.approve(pid).status_code == 200  # and a fresh signature for the same decision
    assert started(june, pid) == 1  # a replay runs nothing

    line = next(l for l in audit(june) if l.get("ev") == "start" and l.get("approval") == pid)
    assert line["kind"] == "command.run" and "touch made-once.txt" in line["target"]


def test_a_denied_card_runs_nothing_and_cannot_be_approved_after(june, phone, model):
    card = command_card(phone, model, "touch denied.txt")
    pid = card["id"]
    denied = ok(phone.deny(pid), contract.PROPOSAL)  # saying no needs no signature
    assert denied["status"] == "denied"
    fails(phone.approve(pid), 409, "conflict")
    assert phone.proposal(pid)["status"] == "denied"
    assert not (workspace(june) / "denied.txt").exists() and started(june, pid) == 0


def test_a_card_that_waited_more_than_a_day_has_expired(make_server, model):
    server = make_server(movable_clock=True)
    phone = server.pair("iPhone")
    card = command_card(phone, model, "touch too-late.txt")
    server.move_clock(hours=25)
    fails(phone.approve(card["id"]), 409, "expired")
    assert not (workspace(server) / "too-late.txt").exists() and started(server, card["id"]) == 0


def test_a_second_phone_waits_to_be_let_in_by_the_first(make_server, model):
    server = make_server()
    first = server.pair("iPhone")
    assert first.paired["can_approve"] is True  # the pairing code was the proof, while no phone signed yet

    second = server.pair("iPad", let_in=False)
    assert second.paired["can_approve"] is False and second.paired["waiting"] is True
    assert "proposal_id" not in second.paired  # it is given nothing to follow: the card is on the first phone
    status = second.get("/pair").json()  # the one thing it may ask
    assert status["state"] == "waiting" and status["name"] == "iPad" and len(status["check_code"]) == 7
    refused = second.get("/today")  # everything else answers not_approved, even to look (and chat and approve with it)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "not_approved"

    letting_in = first.proposal(server.device_add_card(second))
    assert letting_in["intent"]["kind"] == "device.add" and letting_in["tier"] == "auth"
    assert f"shows {status['check_code']}" in letting_in["summary"]  # the owner compares the code with the one on the iPad
    assert first.approve(letting_in["id"]).status_code == 200
    assert first.finished(letting_in["id"])["status"] == "done"
    assert second.get("/pair").json()["state"] == "approved"
    listed = {d["id"]: d for d in second.get("/devices").json()}
    assert listed[second.id]["can_approve"] is True

    card = command_card(second, model, "touch from-the-ipad.txt")  # now it can chat, and ask
    assert second.approve(card["id"]).status_code == 200
    assert second.finished(card["id"])["status"] == "done" and (workspace(server) / "from-the-ipad.txt").exists()

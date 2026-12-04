"""Actions: proposals you approve or deny, and drafts."""

import dataclasses
import datetime as dt

from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import fails, ok, until
from june_server.app import create_app
from june_server.config import ActionSettings


def proposal(client, proposal_id):
    return ok(client.get(f"/v1/proposals/{proposal_id}"), contract.PROPOSAL)


def decide(client, proposal_id, decision, revision=None):
    """Answer a proposal, naming the revision on screen (the current one unless told otherwise)."""
    if revision is None:
        revision = client.get(f"/v1/proposals/{proposal_id}").json().get("revision", 1)
    return client.post(f"/v1/proposals/{proposal_id}", json={"decision": decision, "revision": revision})


def edit(client, proposal_id, **changes):
    edits = [{"detail_id": detail, "value": value} for detail, value in changes.items()]
    return client.patch(f"/v1/proposals/{proposal_id}", json={"edits": edits})


def test_proposals_wait_for_you(client):
    listed = ok(client.get("/v1/proposals"), [contract.PROPOSAL])
    # The sample Desk task's approval is a proposal too (contract 0.10): a command, signed with Face ID.
    desk = [entry for entry in listed if entry["id"].startswith("prop_apr_")]
    assert desk and {(entry["intent"]["kind"], entry["tier"]) for entry in desk} == {("command.run", "auth")}
    waiting = [entry for entry in listed if entry not in desk]
    assert {entry["kind"] for entry in waiting} == {"order", "booking", "email"}
    assert {entry["status"] for entry in waiting} == {"waiting"}
    # The sample shows every optional field both ways.
    for field in ("cost", "pays_from", "image"):
        assert {field in entry for entry in waiting} == {True, False}
    assert all("expires_at" in entry for entry in waiting)  # every proposal runs out
    assert {entry["can_undo"] for entry in waiting} == {True, False}
    assert {detail["editable"] for entry in waiting for detail in entry["details"]} == {True, False}
    assert {entry["revision"] for entry in waiting} == {1}

    still = ok(client.get("/v1/proposals", params={"status": "waiting"}), [contract.PROPOSAL])
    assert [entry for entry in still if not entry["id"].startswith("prop_apr_")] == waiting
    assert client.get("/v1/proposals", params={"status": "done"}).json() == []
    fails(client.get("/v1/proposals", params={"status": "maybe"}), 422, "invalid_request")
    fails(client.get("/v1/proposals/prop_nope"), 404, "not_found")


def test_approving_answers_at_once_and_runs_once(client):
    approved = ok(decide(client, "prop_latte", "approve"), contract.PROPOSAL)
    assert approved["status"] == "approved" and "result" not in approved
    done = until(lambda: proposal(client, "prop_latte")["status"] == "done" and proposal(client, "prop_latte"))
    assert done["result"] == "Order 1234 placed"

    # The same answer again changes nothing and orders nothing more.
    assert ok(decide(client, "prop_latte", "approve"), contract.PROPOSAL) == done
    fails(decide(client, "prop_latte", "deny"), 409, "conflict")
    assert proposal(client, "prop_latte") == done


def test_a_denied_proposal_never_runs(client):
    denied = ok(decide(client, "prop_table", "deny"), contract.PROPOSAL)
    assert denied["status"] == "denied"
    assert ok(decide(client, "prop_table", "deny"), contract.PROPOSAL) == denied
    fails(decide(client, "prop_table", "approve"), 409, "conflict")
    assert proposal(client, "prop_table")["status"] == "denied"


def test_an_expired_proposal_cannot_be_approved(client):
    client.app.state.june.proposals.get("prop_latte").expires_at -= dt.timedelta(hours=2)
    assert proposal(client, "prop_latte")["status"] == "expired"
    fails(decide(client, "prop_latte", "approve"), 409, "expired")
    assert proposal(client, "prop_latte")["status"] == "expired"


def test_an_edit_leaves_the_proposal_waiting_with_a_new_revision(client):
    before = proposal(client, "prop_table")
    edited = ok(edit(client, "prop_table", time="20:00", people="3"), contract.PROPOSAL)
    assert (edited["status"], edited["revision"]) == ("waiting", before["revision"] + 1)
    assert {detail["id"]: detail["value"] for detail in edited["details"]} == {"people": "3", "time": "20:00", "name": "Sam"}
    # Saying the same thing again is not a change.
    assert ok(edit(client, "prop_table", time="20:00"), contract.PROPOSAL)["revision"] == edited["revision"]


def test_changing_the_quantity_changes_the_cost(client):
    assert proposal(client, "prop_latte")["cost"] == {"amount": "6.75", "currency": "USD"}
    two = ok(edit(client, "prop_latte", quantity="2"), contract.PROPOSAL)
    assert (two["cost"]["amount"], two["revision"], two["status"]) == ("13.50", 2, "waiting")


def test_the_decision_names_what_you_saw(client):
    # You look at one latte for 6.75; meanwhile it becomes two. Approving the
    # old revision must not buy two.
    seen = proposal(client, "prop_latte")
    edit(client, "prop_latte", quantity="2")
    fails(decide(client, "prop_latte", "approve", revision=seen["revision"]), 409, "conflict")
    assert proposal(client, "prop_latte")["status"] == "waiting"
    # Having seen the new cost, you can.
    assert ok(decide(client, "prop_latte", "approve"), contract.PROPOSAL)["cost"]["amount"] == "13.50"
    fails(client.post("/v1/proposals/prop_table", json={"decision": "approve"}), 422, "invalid_request")  # no revision


def test_edits_that_are_refused_change_nothing(client):
    before = proposal(client, "prop_latte")
    fails(edit(client, "prop_latte", colour="red"), 422, "invalid_request")  # no such detail
    fails(edit(client, "prop_latte", item="Flat white"), 422, "invalid_request")  # not editable
    fails(edit(client, "prop_latte", pickup="Now", quantity="lots"), 422, "invalid_request")  # one bad edit sinks both
    fails(edit(client, "prop_latte", quantity="0"), 422, "invalid_request")
    fails(client.patch("/v1/proposals/prop_latte", json={"edits": []}), 422, "invalid_request")
    fails(edit(client, "prop_nope", time="20:00"), 404, "not_found")
    assert proposal(client, "prop_latte") == before
    # And once it is decided, it cannot be edited at all.
    decide(client, "prop_table", "deny")
    fails(edit(client, "prop_table", time="20:00"), 409, "conflict")


def test_a_bad_answer_changes_nothing(client):
    before = proposal(client, "prop_table")
    fails(client.post("/v1/proposals/prop_table", json={"decision": "later", "revision": 1}), 422, "invalid_request")
    fails(decide(client, "prop_nope", "approve", revision=1), 404, "not_found")
    assert proposal(client, "prop_table") == before


def away(settings, address, **changes):
    """A paired client that reaches the server from somewhere else. It paired from this machine (pairing needs a
    private link too, see test_pairing.py) and uses its token from ``address``."""
    app = create_app(dataclasses.replace(settings, **changes))
    token = TestClient(app, client=("127.0.0.1", 50000)).post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
    client = TestClient(app, client=(address, 50000))
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def test_approving_needs_a_private_link(settings):
    # Plain http from another machine on the home network: anyone there could
    # have read the token. Since 0.10 that isn't good enough for any approval.
    with away(settings, "203.0.113.7") as client:
        body = fails(decide(client, "prop_latte", "approve"), 403, "forbidden")
        assert "Tailscale, https or this machine" in body["error"]["message"]
        assert proposal(client, "prop_latte")["status"] == "waiting"
        fails(decide(client, "prop_table", "approve"), 403, "forbidden")
        # Denying is fine from anywhere: it only takes power away.
        assert ok(decide(client, "prop_latte", "deny"), contract.PROPOSAL)["status"] == "denied"
    with away(settings, "100.64.0.1") as over_tailscale:
        assert ok(decide(over_tailscale, "prop_latte", "approve"), contract.PROPOSAL)["status"] == "approved"
    with TestClient(create_app(settings), base_url="https://testserver", client=("203.0.113.7", 50000)) as over_https:
        token = over_https.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
        answer = over_https.post("/v1/proposals/prop_latte", json={"decision": "approve", "revision": 1}, headers={"Authorization": f"Bearer {token}"})
        assert ok(answer, contract.PROPOSAL)["status"] == "approved"


def test_a_daily_spending_cap(settings):
    with away(settings, "127.0.0.1", actions=ActionSettings(daily_spending_cap="10.00")) as client:
        assert ok(decide(client, "prop_latte", "approve"), contract.PROPOSAL)["status"] == "approved"  # 6.75 of 10.00
        client.post("/v1/chat/messages", json={"text": "Please order another latte"})
        second = client.get("/v1/proposals", params={"status": "waiting"}).json()[-1]
        assert second["cost"]["amount"] == "6.75"
        body = fails(decide(client, second["id"], "approve"), 403, "over_limit")
        assert "spending cap of 10.00" in body["error"]["message"]
        assert proposal(client, second["id"])["status"] == "waiting"


def test_drafts_can_be_read_and_edited(client):
    message = ok(client.get("/v1/drafts/drf_cabin_photos"), contract.DRAFT)
    email = ok(client.get("/v1/drafts/drf_landlord_reply"), contract.DRAFT)
    assert (message["kind"], email["kind"]) == ("message", "email")
    assert "subject" not in message and "subject" in email

    edited = ok(client.patch("/v1/drafts/drf_cabin_photos", json={"text": "Photos attached!", "to": ["Sam", "Robin"]}), contract.DRAFT)
    assert (edited["text"], edited["to"]) == ("Photos attached!", ["Sam", "Robin"])
    assert edited["updated_at"] >= message["updated_at"]
    assert client.get("/v1/drafts/drf_cabin_photos").json() == edited
    fails(client.get("/v1/drafts/drf_nope"), 404, "not_found")
    fails(client.patch("/v1/drafts/drf_nope", json={"text": "x"}), 404, "not_found")


def test_sending_a_draft_only_proposes_it(client):
    sending = ok(client.post("/v1/drafts/drf_cabin_photos/send"), contract.PROPOSAL)
    assert (sending["kind"], sending["status"], sending["can_undo"]) == ("message", "waiting", False)
    assert {"id": "to", "label": "To", "value": "Sam", "editable": False} in sending["details"]
    # Asking again gives the same proposal, not a second send.
    assert client.post("/v1/drafts/drf_cabin_photos/send").json() == sending

    decide(client, sending["id"], "approve")
    assert until(lambda: proposal(client, sending["id"])["result"] if "result" in proposal(client, sending["id"]) else None) == "Sent"


def test_editing_a_draft_withdraws_the_proposal_to_send_it(client):
    first = client.post("/v1/drafts/drf_cabin_photos/send").json()
    client.patch("/v1/drafts/drf_cabin_photos", json={"text": "Different words."})
    # The old proposal would have sent words you have not approved.
    assert proposal(client, first["id"])["status"] == "expired"
    second = ok(client.post("/v1/drafts/drf_cabin_photos/send"), contract.PROPOSAL)
    assert second["id"] != first["id"] and second["summary"] == "Different words."

    # The sample email already had a proposal waiting: same rule.
    client.patch("/v1/drafts/drf_landlord_reply", json={"subject": "Re: Heating"})
    assert proposal(client, "prop_landlord_email")["status"] == "expired"


def test_an_empty_draft_is_not_sent(client):
    client.patch("/v1/drafts/drf_cabin_photos", json={"text": "  "})
    fails(client.post("/v1/drafts/drf_cabin_photos/send"), 422, "invalid_request")
    fails(client.post("/v1/drafts/drf_nope/send"), 404, "not_found")

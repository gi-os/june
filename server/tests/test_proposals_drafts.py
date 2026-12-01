"""Actions: proposals you approve or deny, and drafts."""

import datetime as dt

import contract
from helpers import fails, ok, until


def proposal(client, proposal_id):
    return ok(client.get(f"/v1/proposals/{proposal_id}"), contract.PROPOSAL)


def decide(client, proposal_id, decision, **more):
    return client.post(f"/v1/proposals/{proposal_id}", json={"decision": decision, **more})


def test_proposals_wait_for_you(client):
    waiting = ok(client.get("/v1/proposals"), [contract.PROPOSAL])
    assert {entry["kind"] for entry in waiting} == {"order", "booking", "email"}
    assert {entry["status"] for entry in waiting} == {"waiting"}
    # The sample shows every optional field both ways.
    for field in ("cost", "pays_from", "expires_at", "image"):
        assert {field in entry for entry in waiting} == {True, False}
    assert {entry["can_undo"] for entry in waiting} == {True, False}

    assert ok(client.get("/v1/proposals", params={"status": "waiting"}), [contract.PROPOSAL]) == waiting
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
    fails(decide(client, "prop_latte", "approve"), 409, "conflict")
    assert proposal(client, "prop_latte")["status"] == "expired"


def test_edits_change_details_before_the_answer(client):
    edited = ok(decide(client, "prop_table", "approve", edits=[{"label": "Time", "value": "20:00"}]), contract.PROPOSAL)
    assert {"label": "Time", "value": "20:00"} in edited["details"]
    assert edited["status"] == "approved"


def test_a_bad_answer_changes_nothing(client):
    before = proposal(client, "prop_table")
    fails(decide(client, "prop_table", "approve", edits=[{"label": "Colour", "value": "red"}]), 422, "invalid_request")
    fails(decide(client, "prop_table", "later"), 422, "invalid_request")
    fails(decide(client, "prop_nope", "approve"), 404, "not_found")
    assert proposal(client, "prop_table") == before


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
    assert {"label": "To", "value": "Sam"} in sending["details"]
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

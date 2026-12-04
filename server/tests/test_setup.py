"""Setup: sources, items from the phone, first-run questions, profile review."""

import dataclasses

from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import empty, fails, ok
from june_server.app import create_app
from june_server.config import PrivacySettings

NOW = "2026-11-30T09:00:00-05:00"


def item(number, **more):
    return {"id": f"photo-{number}", "kind": "photo", "at": NOW, **more}


def source(client, source_id):
    setup = ok(client.get("/v1/setup"), contract.SETUP)
    return next(source for source in setup["sources"] if source["id"] == source_id)


def paired(app):
    client = TestClient(app, client=("127.0.0.1", 50000))
    token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def test_setup_shows_every_source_and_where_it_is_read(client):
    setup = ok(client.get("/v1/setup"), contract.SETUP)
    own = [source for source in setup["sources"] if source.get("kind") != "connector"]  # the connectors have their own tests
    assert [source["id"] for source in own] == [
        "mail", "calendar", "contacts", "photos", "health", "location", "reminders", "messages", "notes",
    ]  # fmt: skip
    assert {source["where"] for source in setup["sources"]} == {"server", "phone", "mac"}
    assert {source["status"] for source in setup["sources"]} == {"on", "off"}
    assert {"items" in source for source in own} == {True, False}
    assert [phase["id"] for phase in setup["phases"]] == ["recent", "history", "ongoing"]
    # Some sources are on and there are things to look over.
    assert setup["stage"] == "review"


def test_a_phone_source_turns_on_when_its_items_arrive(client):
    assert ok(client.post("/v1/sources/photos/connect", json={}), contract.CONNECT) == {"next": "on_phone"}
    assert source(client, "photos")["status"] == "connecting"

    sent = {"source": "photos", "items": [item(1), item(2, title="At the lake", place="The lake"), item(3)]}
    assert ok(client.post("/v1/ingest", json=sent), contract.INGEST) == {"accepted": 3}
    assert (source(client, "photos")["status"], source(client, "photos")["items"]) == ("on", 3)

    # The same id again replaces the item; a new id adds one.
    again = {"source": "photos", "items": [item(3, title="Changed"), item(4)]}
    assert client.post("/v1/ingest", json=again).json() == {"accepted": 2}
    assert source(client, "photos")["items"] == 4
    assert client.post("/v1/sources/photos/connect", json={}).json() == {"next": "done"}


def test_server_and_mac_sources_say_what_to_do_next(client):
    assert client.post("/v1/sources/mail/connect", json={}).json() == {"next": "done"}  # already on
    assert ok(client.post("/v1/sources/notes/connect", json={}), contract.CONNECT) == {"next": "on_mac"}
    assert source(client, "notes")["status"] == "on"  # the sample Mac is quick

    empty(client.delete("/v1/sources/mail"))
    assert source(client, "mail")["status"] == "off"
    result = ok(client.post("/v1/sources/mail/connect", json={}), contract.CONNECT)
    assert result["next"] == "open_url" and result["url"].startswith("https://")
    assert source(client, "mail")["status"] == "on"


def test_what_the_config_turns_off_stays_off(settings):
    blocked = dataclasses.replace(settings, privacy=PrivacySettings(messages=False))
    with paired(create_app(blocked)) as client:
        messages = source(client, "messages")
        assert (messages["status"], "items" in messages) == ("off", False)
        assert "config" in messages["detail"]
        fails(client.post("/v1/sources/messages/connect", json={}), 409, "conflict")
        assert source(client, "messages")["status"] == "off"


def test_forgetting_a_source_drops_what_was_learned_from_it(client):
    before = client.get("/v1/setup/profile").json()
    from_mail = [entry["id"] for entry in before if entry.get("source", {}).get("kind") == "mail"]
    assert from_mail
    empty(client.delete("/v1/sources/mail", params={"forget": "true"}))
    after = [entry["id"] for entry in client.get("/v1/setup/profile").json()]
    assert after == [entry["id"] for entry in before if entry["id"] not in from_mail]
    fails(client.delete("/v1/sources/fax"), 404, "not_found")
    fails(client.post("/v1/sources/fax/connect", json={}), 404, "not_found")


def test_a_bad_request_is_refused_whole(client):
    fails(client.post("/v1/ingest", json={"source": "health", "items": [item(1)]}), 409, "conflict")  # not connected
    client.post("/v1/sources/photos/connect", json={})
    fails(client.post("/v1/ingest", json={"source": "photos", "items": [item(n) for n in range(501)]}), 422, "invalid_request")
    fails(client.post("/v1/ingest", json={"source": "mail", "items": []}), 422, "invalid_request")  # not a phone source
    fails(client.post("/v1/ingest", json={"source": "photos", "items": "everything"}), 422, "invalid_request")
    assert "items" not in source(client, "photos")


def test_one_bad_item_does_not_sink_the_batch(client):
    client.post("/v1/sources/photos/connect", json={})
    sent = [
        item(1),
        {"id": "photo-2", "kind": "selfie"},  # not a kind
        item(3, image_id="img_nope"),
        item(4, text="x" * 70_000),
        {"kind": "photo"},  # no id at all
        {"id": "contact-1", "kind": "contact", "title": "Sam"},  # a contact is not a photo: photos can't use it
        {"id": "photo-6", "kind": "photo"},  # a photo has no time: the day it was taken is all there is to it
    ]
    result = ok(client.post("/v1/ingest", json={"source": "photos", "items": sent}), contract.INGEST)
    assert result == {
        "accepted": 1,
        "refused": [
            {"id": "photo-2", "reason": "invalid"},
            {"id": "photo-3", "reason": "unknown_image"},
            {"id": "photo-4", "reason": "too_big"},
            {"id": "", "reason": "invalid"},
            {"id": "contact-1", "reason": "invalid"},
            {"id": "photo-6", "reason": "invalid"},
        ],
    }
    assert source(client, "photos")["items"] == 1


def test_an_item_deleted_on_the_phone_is_dropped(client):
    client.post("/v1/sources/photos/connect", json={})
    client.post("/v1/ingest", json={"source": "photos", "items": [item(1), item(2)]})
    gone = {"source": "photos", "items": [{"id": "photo-1", "kind": "photo", "deleted": True}]}
    assert ok(client.post("/v1/ingest", json=gone), contract.INGEST) == {"accepted": 1}  # nothing refused: no `refused`
    assert source(client, "photos")["items"] == 1


def test_forgetting_shows_as_a_phase_while_it_runs(settings):
    slow = dataclasses.replace(settings, sample_delay=30)
    with paired(create_app(slow)) as client:
        assert "forgetting" not in [phase["id"] for phase in client.get("/v1/setup").json()["phases"]]
        empty(client.delete("/v1/sources/mail", params={"forget": "true"}))
        setup = ok(client.get("/v1/setup"), contract.SETUP)
        assert source(client, "mail")["status"] == "off"  # off at once; the forgetting follows
        assert setup["phases"][-1] == {"id": "forgetting", "label": "Forgetting Mail", "status": "running"}
        empty(client.delete("/v1/sources/calendar"))  # without forget: no such phase is added
        assert [phase["id"] for phase in client.get("/v1/setup").json()["phases"]].count("forgetting") == 1


def test_the_stage_follows_what_is_connected(settings):
    slow = dataclasses.replace(settings, sample_delay=30)
    with paired(create_app(slow)) as client:
        for source_id in ("mail", "calendar", "contacts", "messages"):
            empty(client.delete(f"/v1/sources/{source_id}"))
        setup = ok(client.get("/v1/setup"), contract.SETUP)
        assert setup["stage"] == "connect"
        assert {phase["status"] for phase in setup["phases"]} == {"waiting"}
        assert "items_total" not in setup["progress"] and "eta_minutes" not in setup["progress"]

        client.post("/v1/sources/calendar/connect", json={})
        client.post("/v1/ingest", json={"source": "calendar", "items": [{"id": "e1", "kind": "event", "at": NOW}]})
        setup = ok(client.get("/v1/setup"), contract.SETUP)
        assert setup["stage"] == "reading"
        assert setup["phases"][0]["status"] == "running"
        assert setup["progress"]["items_read"] == 1


def test_first_run_questions(client):
    questions = ok(client.get("/v1/setup/questions"), [contract.QUESTION])
    assert len(questions) == 3 and {"choices" in question for question in questions} == {True, False}
    choice = next(question for question in questions if "choices" in question)
    free = next(question for question in questions if "choices" not in question)

    fails(client.post(f"/v1/setup/questions/{choice['id']}", json={"answer": "Whenever"}), 422, "invalid_request")
    empty(client.post(f"/v1/setup/questions/{choice['id']}", json={"answer": choice["choices"][0]}))
    empty(client.post(f"/v1/setup/questions/{free['id']}", json={"answer": "Sam and Robin"}))
    left = [question["id"] for question in client.get("/v1/setup/questions").json()]
    assert choice["id"] not in left and free["id"] not in left and len(left) == 1

    fails(client.post(f"/v1/setup/questions/{free['id']}", json={"answer": ""}), 422, "invalid_request")
    fails(client.post("/v1/setup/questions/q_nope", json={"answer": "x"}), 404, "not_found")


def test_profile_review(client):
    items = ok(client.get("/v1/setup/profile"), [contract.PROFILE_ITEM])
    assert {entry["status"] for entry in items} == {"new", "confirmed"}
    assert {"source" in entry for entry in items} == {True, False}
    # Some items came from a wiki page, and those pages exist.
    assert {"page_id" in entry for entry in items} == {True, False}
    for entry in items:
        if "page_id" in entry:
            ok(client.get(f"/v1/wiki/pages/{entry['page_id']}"), contract.PAGE)
    new = [entry for entry in items if entry["status"] == "new"]

    confirmed = ok(client.post(f"/v1/setup/profile/{new[0]['id']}", json={"decision": "confirm"}), contract.PROFILE_ITEM)
    assert confirmed == {**new[0], "status": "confirmed"}
    hidden = ok(client.post(f"/v1/setup/profile/{new[1]['id']}", json={"decision": "hide"}), contract.PROFILE_ITEM)
    assert hidden["status"] == "hidden"
    fixed = ok(
        client.post(f"/v1/setup/profile/{new[2]['id']}", json={"decision": "fix", "text": "You rent a cabin every autumn"}),
        contract.PROFILE_ITEM,
    )
    assert (fixed["status"], fixed["text"]) == ("fixed", "You rent a cabin every autumn")

    fails(client.post(f"/v1/setup/profile/{new[3]['id']}", json={"decision": "fix"}), 422, "invalid_request")
    fails(client.post(f"/v1/setup/profile/{new[3]['id']}", json={"decision": "burn"}), 422, "invalid_request")
    fails(client.post("/v1/setup/profile/prf_nope", json={"decision": "confirm"}), 404, "not_found")

    # Once everything has been looked at, setup is done.
    for entry in new[3:]:
        client.post(f"/v1/setup/profile/{entry['id']}", json={"decision": "confirm"})
    assert client.get("/v1/setup").json()["stage"] == "done"

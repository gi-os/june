"""Today, feedback and the day page."""

import datetime as dt

import pytest

import contract
from helpers import RUN_DAY, empty, fails, ok
from june_server import clock

pytestmark = pytest.mark.usefixtures("pinned_day")  # the server's day and TODAY stay the same day, midnight or not
TODAY = RUN_DAY
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def test_today(client):
    body = ok(client.get("/v1/today"), contract.TODAY)
    assert body["date"] == TODAY.isoformat()
    assert len([card for card in body["cards"] if not card["id"].startswith("card_con_")]) == 9  # the connectors' cards have their own tests
    # The sample shows a card with a body and one without.
    assert any("body" in card for card in body["cards"])
    assert any("body" not in card for card in body["cards"])
    assert {"image" in card for card in body["cards"]} == {True, False}


def test_card_actions_show_every_kind_and_lead_somewhere(client):
    cards = client.get("/v1/today").json()["cards"]
    actions = {}
    for card in cards:
        for action in card["actions"]:
            actions.setdefault(action["kind"], []).append(action["target"])
    assert set(actions) == {"open", "draft", "run", "link", "approve", "server"}
    # Every target leads to something that exists.
    for page_id in actions["open"]:
        ok(client.get(f"/v1/wiki/pages/{page_id}"), contract.PAGE)
    assert set(actions["run"]) <= {task["id"] for task in client.get("/v1/tasks").json()}
    for proposal_id in actions["approve"]:
        ok(client.get(f"/v1/proposals/{proposal_id}"), contract.PROPOSAL)
    for draft_id in actions["draft"]:
        ok(client.get(f"/v1/drafts/{draft_id}"), contract.DRAFT)
    assert "june://learned" in actions["link"]
    # Until drafts have an endpoint, the card's body is the draft.
    assert all("body" in card for card in cards if any(a["kind"] == "draft" for a in card["actions"]))


def test_the_overnight_card_points_at_a_change_that_is_there(client):
    last_night = client.get("/v1/learned/nights").json()[-1]
    assert "Merged two pages about the Mac mini." in [change["text"] for change in last_night["changes"]]


def test_todays_plans_are_still_ahead(client):
    page = client.get(f"/v1/days/{TODAY.isoformat()}").json()
    now = clock.now().strftime("%H:%M")
    assert all(plan["time"] > now for plan in page["next"] if "time" in plan)


@pytest.mark.parametrize("rating", ["up", "down", None])
def test_feedback_on_a_card(client, rating):
    card = client.get("/v1/today").json()["cards"][0]
    empty(client.post("/v1/feedback", json={"target_type": "card", "target_id": card["id"], "rating": rating}))


def test_feedback_on_a_message(client):
    message = client.get("/v1/chat/messages").json()[-1]
    empty(client.post("/v1/feedback", json={"target_type": "message", "target_id": message["id"], "rating": "up"}))


def test_feedback_on_something_unknown(client):
    fails(
        client.post("/v1/feedback", json={"target_type": "card", "target_id": "card_nope", "rating": "up"}),
        404,
        "not_found",
    )


def test_feedback_must_be_well_formed(client):
    card = client.get("/v1/today").json()["cards"][0]
    base = {"target_type": "card", "target_id": card["id"]}
    fails(client.post("/v1/feedback", json={**base, "rating": "sideways"}), 422, "invalid_request")
    fails(client.post("/v1/feedback", json={**base, "target_type": "page", "rating": "up"}), 422, "invalid_request")
    # `rating` may be null but it has to be there.
    fails(client.post("/v1/feedback", json=base), 422, "invalid_request")


@pytest.mark.parametrize("offset", [-400, -30, -1, 0, 1, 30])
def test_day_page(client, offset):
    day = TODAY + dt.timedelta(days=offset)
    body = ok(client.get(f"/v1/days/{day.isoformat()}"), contract.DAY_PAGE)
    assert body["date"] == day.isoformat()
    assert body["weekday"] == WEEKDAYS[day.weekday()]
    times = [entry["time"] for entry in body["entries"]]
    assert times == sorted(times)
    if offset > 0:
        assert body["entries"] == []
        assert "mood" not in body
    if offset < 0:
        assert body["entries"]


def test_day_page_is_the_same_every_time(client):
    day = (TODAY - dt.timedelta(days=3)).isoformat()
    assert client.get(f"/v1/days/{day}").json() == client.get(f"/v1/days/{day}").json()


def test_day_pages_show_every_optional_field_both_ways(client):
    """Across a few months the sample has entries with and without a source,
    days with and without a mood, and plans with and without a time."""
    pages = [
        client.get(f"/v1/days/{(TODAY + dt.timedelta(days=offset)).isoformat()}").json()
        for offset in range(-90, 8)
    ]
    entries = [entry for page in pages for entry in page["entries"]]
    plans = [plan for page in pages for plan in page["next"]]
    assert {"source" in entry for entry in entries} == {True, False}
    assert {"mood" in page for page in pages} == {True, False}
    assert {"photos" in page for page in pages} == {True, False}
    assert {"time" in plan for plan in plans} == {True, False}
    assert {page["moon"] for page in pages} == {"new", "waxing", "full", "waning"}


@pytest.mark.parametrize("bad", ["yesterday", "2026-13-01", "2026-02-30", "20261130"])
def test_day_page_needs_a_real_date(client, bad):
    fails(client.get(f"/v1/days/{bad}"), 422, "invalid_request")


def test_days_range_matches_the_day_pages(client):
    first, last = TODAY - dt.timedelta(days=9), TODAY + dt.timedelta(days=2)
    body = ok(
        client.get("/v1/days", params={"from": first.isoformat(), "to": last.isoformat()}),
        [contract.DAY_SUMMARY],
    )
    assert [item["date"] for item in body] == [
        (first + dt.timedelta(days=offset)).isoformat() for offset in range(12)
    ]
    for item in body:
        page = client.get(f"/v1/days/{item['date']}").json()
        assert item["entry_count"] == len(page["entries"])
        assert item.get("mood") == page.get("mood", {}).get("pebble")


def test_days_range_must_make_sense(client):
    fails(client.get("/v1/days", params={"from": "2026-11-30", "to": "2026-11-01"}), 422, "invalid_request")
    fails(client.get("/v1/days", params={"from": "2020-01-01", "to": "2026-11-01"}), 422, "invalid_request")
    fails(client.get("/v1/days", params={"from": "2026-11-01"}), 422, "invalid_request")
    fails(client.get("/v1/days"), 422, "invalid_request")

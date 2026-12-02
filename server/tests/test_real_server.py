"""A real home server (a config file was loaded): your data or nothing, never sample data."""

import dataclasses
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from conftest import PAIR_CODE
from june_server import clock
from june_server.app import create_app
from june_server.config import YouSettings
from june_server.models import Proposal, ProposalDetail

NOW = dt.datetime(2026, 12, 1, 9, 0).astimezone()


def local(hour, minute=0, day=1):
    return dt.datetime(2026, 12, day, hour, minute).astimezone().isoformat()


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: NOW)


def start(settings):
    client = TestClient(create_app(settings), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    return client


@pytest.fixture
def real_settings(settings, tmp_path):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    return dataclasses.replace(settings, source=config, you=YouSettings(name="Sam"))


@pytest.fixture
def real(real_settings, frozen):
    client = start(real_settings)
    yield client
    client.__exit__(None, None, None)


def send_items(client, source, *items):
    assert client.post(f"/v1/sources/{source}/connect", json={}).status_code == 200
    response = client.post("/v1/ingest", json={"source": source, "items": list(items)})
    assert response.status_code == 200, response.text


def test_a_new_real_server_has_nothing_made_up(real):
    today = real.get("/v1/today").json()
    assert (today["greeting"], today["cards"]) == ("Good morning, Sam.", [])
    assert today["summary"] == "Nothing on the calendar for the rest of today"
    assert real.get("/v1/proposals").json() == []
    assert real.get("/v1/tasks").json() == []
    assert real.get("/v1/meetings").json() == []
    assert real.get("/v1/money").json() == {"accounts": [], "series": [], "recent": []}
    assert real.get("/v1/learned/nights").json() == []
    assert real.get("/v1/map").json() == {"boards": []}
    assert real.get("/v1/chat/messages").json() == []
    assert real.get("/v1/wiki/pages").json() == []
    page = real.get("/v1/days/2026-12-01").json()
    assert (page["entries"], page["next"], page["note"]) == ([], [], "Nothing here yet.")


def test_chat_without_a_model_says_so(real):
    from test_chat import send

    events = send(real, text="hey", agent="local")
    assert events == [("error", {"code": "unavailable", "message": "June has no model set up yet."})]


def test_today_from_your_calendar_reminders_and_contacts(real):
    send_items(
        real,
        "calendar",
        {"id": "e1", "kind": "event", "at": local(10, 30), "title": "Standup"},
        {"id": "e2", "kind": "event", "at": local(15), "title": "Dentist", "place": "Corner Clinic\n12 Main St"},
        {"id": "e3", "kind": "event", "at": local(8), "title": "Breakfast"},  # already over
        {"id": "e4", "kind": "event", "at": local(10, 0, day=2), "title": "Tomorrow's thing"},
    )
    send_items(
        real,
        "reminders",
        {"id": "r1", "kind": "reminder", "at": local(18), "title": "Pay rent", "data": {"due": True}},
        {"id": "r2", "kind": "reminder", "at": local(12, day=29 - 28), "title": "Old one", "data": {"due": True, "done": True}},
        {"id": "r3", "kind": "reminder", "at": dt.datetime(2026, 11, 29, 9).astimezone().isoformat(), "title": "Send the cabin photos", "data": {"due": True}},
        {"id": "r4", "kind": "reminder", "at": local(7), "title": "Someday: learn the cello"},  # no due date
    )
    send_items(real, "contacts", {"id": "c1", "kind": "contact", "title": "Robin Vale", "data": {"birthday": "12-03"}})

    today = real.get("/v1/today").json()
    cards = {card["tag"]: card for card in today["cards"]}
    assert cards["Coming up"]["title"] == "Standup at 10:30"  # under an hour away it says "in 40 min"
    agenda = cards["Today"]
    assert agenda["title"] == "2 more things today"
    assert agenda["body"].splitlines() == ["10:30 Standup", "15:00 Dentist at Corner Clinic"]
    assert agenda["actions"] == [{"id": "act_day", "label": "Day page", "kind": "link", "target": "june://days/2026-12-01"}]
    assert [s["kind"] for s in agenda["sources"]] == ["calendar", "calendar"]
    reminders = [card for card in today["cards"] if card["kind"] == "reminder"]
    assert [(c["title"], c.get("body")) for c in reminders] == [
        ("Send the cabin photos", "Due 2 days ago"),
        ("Pay rent", "Due today"),
        ("1 more open reminder", "Someday: learn the cello"),
    ]
    birthday = cards["Birthday"]
    assert birthday["title"] == f"Robin Vale's birthday is {clock.weekday(dt.date(2026, 12, 3))}"
    assert birthday["actions"][0]["kind"] == "open"  # Robin's page in your wiki
    assert today["summary"] == "2 more on your calendar · 2 reminders due"


def test_something_waiting_for_your_ok_is_a_card(real):
    state = real.app.state.june
    state.proposals.add(
        Proposal(id="prop_cmd_1", kind="other", title="Run a command on the home server", summary="Clean up",
                 details=[ProposalDetail(id="command", label="Command", value="brew cleanup", editable=False)],
                 revision=1, can_undo=False, status="waiting"),
        action=None,
    )  # fmt: skip
    card = real.get("/v1/today").json()["cards"][0]
    assert (card["tag"], card["proposal_id"], card["actions"][0]["kind"]) == ("Waiting on you", "prop_cmd_1", "approve")


def test_the_day_page_is_your_day(real):
    send_items(
        real,
        "calendar",
        {"id": "e1", "kind": "event", "at": local(10, 30), "title": "Standup", "people": ["Robin Vale"]},
        {"id": "e2", "kind": "event", "at": local(7), "title": "Gym"},
    )
    send_items(real, "photos", *({"id": f"p{n}", "kind": "photo", "at": local(12, n)} for n in range(3)))
    send_items(real, "reminders", {"id": "r1", "kind": "reminder", "at": local(8, 15), "title": "Water plants", "data": {"done": True}})
    page = real.get("/v1/days/2026-12-01").json()
    assert [(e["time"], e["text"]) for e in page["entries"]] == [
        ("07:00", "Gym"),
        ("08:15", "Done: Water plants"),
        ("10:30", "Standup with Robin Vale"),
        ("12:00", "Took 3 photos"),
    ]
    assert page["next"] == [{"time": "10:30", "text": "Standup with Robin Vale"}]
    assert (page["weekday"], page["note"]) == (clock.weekday(dt.date(2026, 12, 1)), "A few things on.")
    days = real.get("/v1/days", params={"from": "2026-11-30", "to": "2026-12-01"}).json()
    assert days == [{"date": "2026-11-30", "entry_count": 0}, {"date": "2026-12-01", "entry_count": 4}]


def test_the_map_is_your_wiki(real):
    send_items(real, "contacts", {"id": "c1", "kind": "contact", "title": "Robin Vale"}, {"id": "c2", "kind": "contact", "title": "Sam Okafor"})
    boards = real.get("/v1/map").json()["boards"]
    assert [(b["id"], b["title"], b["count"]) for b in boards] == [("bd_person", "People", 2)]
    assert {item["title"] for item in boards[0]["items"]} == {"Robin Vale", "Sam Okafor"}
    assert real.get("/v1/map/boards/bd_person").json()["count"] == 2


def test_chat_and_ratings_outlast_a_restart(real, real_settings):
    state = real.app.state.june
    state.add_your_message("remember the cable")
    send_items(real, "calendar", {"id": "e1", "kind": "event", "at": local(15), "title": "Dentist"})
    card = real.get("/v1/today").json()["cards"][0]
    assert real.post("/v1/feedback", json={"target_type": "card", "target_id": card["id"], "rating": "up"}).status_code == 204
    log = (real_settings.server.data_dir / "ratings.jsonl").read_text()
    assert '"rating": "up"' in log and '"tag": "Today"' in log

    again = start(real_settings)
    try:
        assert [m["text"] for m in again.get("/v1/chat/messages").json()] == ["remember the cable"]
        assert again.app.state.june.ratings[("card", card["id"])] == "up"
    finally:
        again.__exit__(None, None, None)


def test_reminders_with_no_due_date_are_one_card(real):
    send_items(real, "reminders", *({"id": f"r{n}", "kind": "reminder", "at": local(7), "title": f"Thing {n}"} for n in range(4)))
    cards = real.get("/v1/today").json()["cards"]
    assert [(c["title"], c["body"]) for c in cards] == [("4 open reminders", "Thing 0, Thing 1, Thing 2")]


def test_a_night_with_everything_undone_isnt_shown(real):
    state = real.app.state.june
    skill, new, commit = state.skills.save(name="weekly-review", description="When they ask for a weekly review", instructions="Three lines.")
    state._learned_skill(skill, new, commit)
    change = real.get("/v1/learned/nights").json()[0]["changes"][0]
    real.post(f"/v1/learned/changes/{change['id']}/undo")
    assert real.get("/v1/learned/nights").json() == []

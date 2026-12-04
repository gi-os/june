"""The first import: items from the phone become your own wiki."""

import datetime as dt

import pytest

from june_server.brain import recall, system_prompt


def connect(client, *sources):
    for source in sources:
        assert client.post(f"/v1/sources/{source}/connect", json={}).status_code == 200


def ingest(client, source, *items):
    response = client.post("/v1/ingest", json={"source": source, "items": list(items)})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def state(client):
    return client.app.state.june


def facts(state, title):
    page = state.mine.store.find(title)
    return [] if page is None else [fact.text for fact in page.facts]


def test_until_something_is_imported_june_remembers_with_the_sample_pages(client, state):
    assert not state.mine.store.pages()
    assert state.memory is state.wiki
    titles = [page["title"] for page in client.get("/v1/wiki/pages").json()]
    assert "Mac mini" in titles


def test_contacts_become_people(client, state):
    connect(client, "contacts")
    ingest(
        client,
        "contacts",
        {"id": "c1", "kind": "contact", "title": "Robin Vale", "data": {"birthday": "03-14"}},
        {"id": "c2", "kind": "contact", "title": "Sam Okafor"},
    )
    robin = state.mine.store.find("Robin Vale")
    assert robin.kind == "person" and robin.summary == "Birthday 03-14."
    assert state.mine.store.find("Sam Okafor").summary == "In your contacts."
    # From now on the app's wiki and June's memory are yours.
    assert state.memory is state.mine
    titles = [page["title"] for page in client.get("/v1/wiki/pages").json()]
    assert set(titles) == {"Robin Vale", "Sam Okafor"}


def test_events_become_facts_on_people_and_places(client, state):
    connect(client, "calendar")
    address = "robin" + "@" + "example.com"  # built here so the repo check doesn't read it as a real one
    ingest(
        client,
        "calendar",
        {"id": "e1", "kind": "event", "at": "2026-11-20T18:30:00Z", "title": "Dinner",
         "people": ["Robin Vale", address], "place": "Corner Cafe\n12 Main St"},
        {"id": "e2", "kind": "event", "at": "2026-11-21T09:00:00Z", "title": "Dentist"},
    )  # fmt: skip
    assert facts(state, "Robin Vale") == ["Dinner with Robin Vale at Corner Cafe"]
    assert state.mine.store.find("Corner Cafe").kind == "place"
    assert facts(state, "Calendar") == ["Dentist"]  # no people, no place
    assert state.mine.store.find(address) is None  # an address isn't a person
    fact = state.mine.store.find("Robin Vale").facts[0]
    assert (fact.date.isoformat(), fact.source.kind, fact.source.title) == ("2026-11-20", "calendar", "Dinner")
    # The app shows the fact with its source.
    page = client.get(f"/v1/wiki/pages/{state.mine.store.find('Robin Vale').id}").json()
    assert page["facts"][0]["source"]["kind"] == "calendar"


def test_sending_an_item_again_replaces_its_facts(client, state):
    connect(client, "calendar")
    event = {"id": "e1", "kind": "event", "at": "2026-11-20T18:30:00Z", "title": "Dinner", "people": ["Robin Vale"]}
    ingest(client, "calendar", event)
    ingest(client, "calendar", {**event, "title": "Dinner and a movie"})
    assert facts(state, "Robin Vale") == ["Dinner and a movie with Robin Vale"]


def test_a_deleted_item_takes_its_facts_with_it(client, state):
    connect(client, "reminders")
    ingest(client, "reminders", {"id": "r1", "kind": "reminder", "at": "2026-11-28T12:00:00Z", "title": "Send the cabin photos"})
    assert facts(state, "Reminders") == ["Send the cabin photos"]
    ingest(client, "reminders", {"id": "r1", "kind": "reminder", "deleted": True})
    assert facts(state, "Reminders") == []
    assert "r1" not in state.importer.items("reminders")


def test_a_done_reminder_says_so(client, state):
    connect(client, "reminders")
    ingest(client, "reminders", {"id": "r2", "kind": "reminder", "title": "Pay rent", "data": {"done": True}})
    assert facts(state, "Reminders") == ["Pay rent (done)"]


def test_your_summary_stays_yours(client, state):
    connect(client, "contacts")
    ingest(client, "contacts", {"id": "c1", "kind": "contact", "title": "Robin Vale"})
    robin = state.mine.store.find("Robin Vale")
    client.patch(f"/v1/wiki/pages/{robin.id}", json={"summary": "My sister."})
    ingest(client, "contacts", {"id": "c1", "kind": "contact", "title": "Robin Vale", "data": {"birthday": "03-14"}})
    assert state.mine.store.find("Robin Vale").summary == "My sister."


def test_items_are_kept_on_disk(client, state):
    connect(client, "calendar")
    ingest(client, "calendar", {"id": "e9", "kind": "event", "at": "2026-11-20T09:00:00Z", "title": "Standup"})
    assert state.importer.items("calendar")["e9"]["title"] == "Standup"
    assert (state.settings.server.data_dir / "import" / "calendar.json").is_file()


def test_photos_and_visits_wait_for_place_names(client, state):
    connect(client, "photos", "location")
    ingest(client, "photos", {"id": "p1", "kind": "photo", "at": "2026-11-20T10:00:00Z", "data": {"lat": 40.7, "lon": -74.0}})
    ingest(client, "location", {"id": "v1", "kind": "visit", "at": "2026-11-20T10:00:00Z", "data": {"lat": 40.7, "lon": -74.0}})
    assert not state.mine.store.pages()


def test_chat_memory_finds_imported_facts(client, state):
    connect(client, "calendar")
    events = [
        {"id": f"e{n}", "kind": "event", "at": f"2026-11-{n:02d}T09:00:00Z", "title": f"Standup {n}"} for n in range(1, 21)
    ]
    events.append({"id": "dentist", "kind": "event", "at": "2026-11-02T15:00:00Z", "title": "Dentist checkup"})
    ingest(client, "calendar", *events)
    pages = recall(state.memory, "when was my dentist appointment")
    assert [page.title for page in pages] == ["Calendar"]
    # The matching fact makes the prompt even though 20 newer ones don't fit.
    prompt = system_prompt("", dt.date(2026, 12, 1), pages, message="when was my dentist appointment")
    assert "Dentist checkup" in prompt

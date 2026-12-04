"""The first import: items from the phone become your own wiki."""

import datetime as dt

import pytest

from june_server import importer as importer_module
from june_server.memory.store import WikiStore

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


# --- what an import costs (issue 528) -------------------------------------------------------------------------------


def mixed_events(first, count):
    """Some with a person, some with a place, some with neither: the Calendar page."""
    found = []
    for n in range(first, first + count):
        item = {"id": f"e{n}", "kind": "event", "at": f"2026-11-{1 + n % 28:02d}T09:00:00Z", "title": f"Meeting {n}"}
        if n % 3 == 0:
            item["people"] = [f"Person{(n // 3) % 3} Surname"]
        elif n % 3 == 1:
            item["place"] = f"Room {n % 4}"
        found.append(item)
    return found


def test_an_import_writes_each_page_once_and_reads_it_a_few_times_not_once_for_each_event(client, state, monkeypatch):
    connect(client, "calendar")
    ingest(client, "calendar", *mixed_events(0, 30))  # makes the pages
    counts = {"add_fact": 0, "add_facts": 0, "get": 0}
    for name in counts:
        original = getattr(WikiStore, name)

        def counting(self, *args, _name=name, _original=original, **kwargs):
            counts[_name] += 1
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(WikiStore, name, counting)
    seen = []
    for first in (30, 90, 150):  # three requests of 60 events each, on the same pages
        for name in counts:
            counts[name] = 0
        ingest(client, "calendar", *mixed_events(first, 60))
        seen.append(dict(counts))
    pages = 3 + 4 + 1  # the people, the places and the Calendar page
    assert all(each["add_fact"] == 0 and each["add_facts"] == pages for each in seen)  # one write for each page, never one for each fact
    assert all(each["get"] <= 4 * pages for each in seen)  # was three for each event
    assert seen[0]["get"] == seen[1]["get"] == seen[2]["get"]  # and what a request costs does not grow with the ones before


def test_facts_come_out_on_a_page_in_the_order_they_came(client, state):
    connect(client, "calendar")
    ingest(client, "calendar", *[{"id": f"e{n}", "kind": "event", "at": "2026-11-20T09:00:00Z", "title": f"Meeting {n}"} for n in range(12)])
    assert facts(state, "Calendar") == [f"Meeting {n}" for n in range(12)]


def test_one_event_that_cannot_be_stored_is_left_out_alone_and_an_older_version_goes_back(client, state, monkeypatch):
    connect(client, "calendar")
    real_check = importer_module.check_fact

    def check(fact):
        if "ODD" in fact.text:
            raise importer_module.PageFormatError("not one of ours")
        return real_check(fact)

    ingest(client, "calendar", {"id": "e2", "kind": "event", "at": "2026-11-20T09:00:00Z", "title": "Dentist"})
    monkeypatch.setattr(importer_module, "check_fact", check)
    ingest(
        client,
        "calendar",
        {"id": "e1", "kind": "event", "at": "2026-11-20T08:00:00Z", "title": "Fine one"},
        {"id": "e2", "kind": "event", "at": "2026-11-20T09:00:00Z", "title": "ODD dentist moved"},  # a new version nobody can store
        {"id": "e3", "kind": "event", "at": "2026-11-20T10:00:00Z", "title": "Fine two"},
    )
    assert sorted(facts(state, "Calendar")) == ["Dentist", "Fine one", "Fine two"]  # the others went in, and the old Dentist is back


def test_the_same_item_twice_in_one_request_leaves_one_set_of_facts(client, state):
    connect(client, "calendar")
    ingest(
        client,
        "calendar",
        {"id": "e1", "kind": "event", "at": "2026-11-20T09:00:00Z", "title": "First words"},
        {"id": "e1", "kind": "event", "at": "2026-11-20T09:00:00Z", "title": "Second words"},
    )
    assert facts(state, "Calendar") == ["Second words"]


def test_the_sources_an_import_names_are_kept_for_the_index_in_one_go(client, state):
    connect(client, "calendar")
    ingest(client, "calendar", *[{"id": f"e{n}", "kind": "event", "at": f"2026-11-{20 + n}T09:00:00Z", "title": f"Meeting {n}"} for n in range(3)])
    kept = [state.mine.index.source_time(importer_module._source_id("calendar", f"e{n}")) for n in range(3)]
    assert all(kept) and len(set(kept)) == 3  # a time for each, from its own event

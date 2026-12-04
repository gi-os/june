"""Today, a day and the Map read what was imported once, not once for each thing they show (issue 526).

A real server keeps what the phone sent in files, one for each source. Each screen used to read and parse them again
for every part it shows: Today seven times, a day nine, the Map twice. They are read once now and kept until the file
changes, the wiki's places are kept until the wiki or the photos and visits change, and Today's stream works out its
first batch away from the event loop."""

from __future__ import annotations

import asyncio

from june_server import life
from june_server.importer import Importer
from test_map_places import photo, visit
from test_real_server import frozen, local, real, real_settings, send_items  # noqa: F401 (fixtures)

DAY = "2026-12-01"


def event(n, hour, title):
    return {"id": f"e{n}", "kind": "event", "at": local(hour), "title": title}


def reminder(n, hour, title, done=False):
    return {"id": f"r{n}", "kind": "reminder", "at": local(hour), "title": title, "data": {"done": done}}


def counting_reads(monkeypatch) -> dict:
    """How many times an import file is read and parsed (``Importer._load``)."""
    reads = {"n": 0}
    original = Importer._load

    def counting(path, empty):
        reads["n"] += 1
        return original(path, empty)

    monkeypatch.setattr(Importer, "_load", staticmethod(counting))
    return reads


def test_a_file_is_read_once_for_all_that_a_screen_shows_and_again_only_when_it_changes(real, monkeypatch):
    send_items(real, "calendar", event(1, 10, "Dentist"), event(2, 14, "Dinner with Maya"))
    send_items(real, "reminders", reminder(1, 11, "Pay the rent"))
    send_items(real, "contacts", {"id": "c1", "kind": "contact", "title": "Maya Okoro", "data": {"birthday": "12-02"}})
    # An import counts what is kept (``onboarding.counted``), which reads each file once: it is already read when a screen first
    # looks, and the screen reuses that. So start from nothing read, to see what a first screen costs.
    june = real.app.state.june
    for source in ("calendar", "reminders", "contacts"):
        june.importer._views.pop(source, None)
        june.life._dated_kept.pop(source, None)
    reads = counting_reads(monkeypatch)
    real.get("/v1/today")
    first = reads["n"]
    assert 0 < first <= 3  # one for each source it shows, not one for each part of the screen
    real.get("/v1/today")
    real.get(f"/v1/days/{DAY}")
    assert reads["n"] == first  # a day and Today again read nothing: the files are as they were

    send_items(real, "calendar", event(3, 16, "Pick up the keys"))
    reads["n"] = 0
    real.get("/v1/today")
    assert reads["n"] <= 1  # at most the file that changed (the count at the import may have read it already): never the other two
    assert any("Pick up the keys" in entry["text"] for entry in real.get(f"/v1/days/{DAY}").json()["entries"])  # and it is seen
    assert reads["n"] <= 1


def test_a_screen_shows_what_was_imported_after_it_last_looked(real):
    send_items(real, "calendar", event(1, 10, "Dentist"))
    seen = lambda: [entry["text"] for entry in real.get(f"/v1/days/{DAY}").json()["entries"]]  # noqa: E731
    assert any("Dentist" in text for text in seen())
    send_items(real, "calendar", event(2, 14, "Dinner with Maya"))  # after the day was read and kept
    assert any("Dinner with Maya" in text for text in seen())
    assert any("Dentist" in text for text in seen())


def test_the_importer_gives_a_copy_to_change_and_a_shared_one_to_read(real):
    send_items(real, "calendar", event(1, 10, "Dentist"), event(2, 14, "Dinner"))
    importer = real.app.state.june.importer
    one, two = importer.view("calendar"), importer.view("calendar")
    assert one is two and set(one) == {"e1", "e2"}  # parsed once
    copy = importer.items("calendar")
    copy.clear()  # a caller that changes what it gets (the importer does, then saves)
    assert set(importer.view("calendar")) == {"e1", "e2"} and len(importer.items("calendar")) == 2
    send_items(real, "calendar", event(3, 16, "Keys"))
    assert importer.view("calendar") is not one and set(importer.view("calendar")) == {"e1", "e2", "e3"}  # a save is seen at once
    path = importer.folder / "calendar.json"
    path.write_text('{"x": {"id": "x", "kind": "event", "title": "Written by hand"}}')  # a file changed from outside
    assert set(importer.view("calendar")) == {"x"}
    path.unlink()
    assert importer.view("calendar") == {} and importer.stamp("calendar") is None


def test_the_places_are_worked_out_once_until_the_wiki_or_the_photos_change(real, monkeypatch):
    send_items(real, "photos", photo(1, 9, "Harbor Cafe, Seaview"), photo(2, 10, "Harbor Cafe, Seaview"))
    worked = {"n": 0}
    original = life.observe

    def counting(importer, store):
        worked["n"] += 1
        return original(importer, store)

    monkeypatch.setattr(life, "observe", counting)
    first = real.get("/v1/map/places").json()["places"]
    real.get("/v1/map/places")
    real.get("/v1/map")
    assert worked["n"] == 1 and [p["name"] for p in first] == ["Harbor Cafe, Seaview"]

    send_items(real, "location", visit(1, 15, "Gull Cliff, Seaview"))  # a visit: the places are worked out again
    assert {p["name"] for p in real.get("/v1/map/places").json()["places"]} == {"Harbor Cafe, Seaview", "Gull Cliff, Seaview"}
    assert worked["n"] == 2

    store = real.app.state.june.mine.store
    store.rename(store.find("Gull Cliff, Seaview").id, "Gull Point, Seaview")  # a change in the wiki
    assert {p["name"] for p in real.get("/v1/map/places").json()["places"]} == {"Harbor Cafe, Seaview", "Gull Point, Seaview"}
    assert worked["n"] == 3
    real.get("/v1/map/places")
    assert worked["n"] == 3  # and kept again


def test_the_places_given_out_are_copies(real):
    send_items(real, "photos", photo(1, 9, "Harbor Cafe, Seaview"))
    june = real.app.state.june
    first = june.life.places()
    first[0].name = "Changed by a caller"
    first.clear()
    assert [place.name for place in june.life.places()] == ["Harbor Cafe, Seaview"]


def test_todays_stream_works_out_its_first_batch_away_from_the_event_loop(real, monkeypatch):
    """GET /today runs in a thread; the stream's first batch used to be worked out on the loop, so a slow one held up
    every other request until it was done."""
    on_the_loop = []
    original = life.Life.today

    def watching(self, *args, **kwargs):
        try:
            asyncio.get_running_loop()
            on_the_loop.append(True)
        except RuntimeError:
            on_the_loop.append(False)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(life.Life, "today", watching)
    with real.stream("GET", "/v1/today/stream") as stream:
        for line in stream.iter_lines():
            if line.startswith("event:"):
                break
    assert on_the_loop == [False]

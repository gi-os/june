"""Places from named photos and visits, and June's own line for each day (phase 2)."""

import dataclasses

import pytest

from helpers import until
from june_server.config import GpuSettings
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, local, real, real_settings, send_items, start  # noqa: F401 (fixtures)


def facts(state, title):
    page = state.mine.store.find(title)
    return [] if page is None else sorted((fact.date.isoformat(), fact.text) for fact in page.facts)


def photo(n, hour, place=None, day=1):
    item = {"id": f"p{n}", "kind": "photo", "at": local(hour, n % 60, day=day), "data": {"lat": 40.712, "lon": -74.006}}
    return {**item, "place": place} if place else item


def test_named_photos_become_one_count_fact_per_place(real):
    state = real.app.state.june
    send_items(real, "photos", photo(1, 10, "Prospect Park, Brooklyn"), photo(2, 11, "Prospect Park, Brooklyn"), photo(3, 12))
    assert state.mine.store.find("Prospect Park, Brooklyn").kind == "place"
    assert facts(state, "Prospect Park, Brooklyn") == [("2026-12-01", "Took 2 photos")]
    # More that day, and another day: the same one fact, a new count, dated by the newest.
    send_items(real, "photos", photo(4, 13, "Prospect Park, Brooklyn"), photo(5, 9, "Prospect Park, Brooklyn", day=2))
    assert facts(state, "Prospect Park, Brooklyn") == [("2026-12-02", "Took 4 photos")]
    # A photo deleted on the phone counts down.
    real.post("/v1/ingest", json={"source": "photos", "items": [{"id": "p5", "kind": "photo", "deleted": True}]})
    assert facts(state, "Prospect Park, Brooklyn") == [("2026-12-01", "Took 3 photos")]


def test_data_from_before_keeps_one_fact_per_place_and_day_until_apply(real):
    state = real.app.state.june
    state.importer._made["_places_mode"] = {"one_page": False}  # what a server with per-day facts says
    send_items(real, "photos", photo(1, 10, "Prospect Park, Brooklyn"), photo(2, 11, "Prospect Park, Brooklyn"), photo(3, 12))
    assert facts(state, "Prospect Park, Brooklyn") == [("2026-12-01", "Took 2 photos")]
    send_items(real, "photos", photo(4, 13, "Prospect Park, Brooklyn"), photo(5, 9, "Prospect Park, Brooklyn", day=2))
    assert facts(state, "Prospect Park, Brooklyn") == [("2026-12-01", "Took 3 photos"), ("2026-12-02", "Took 1 photo")]
    real.post("/v1/ingest", json={"source": "photos", "items": [{"id": "p4", "kind": "photo", "deleted": True}]})
    assert facts(state, "Prospect Park, Brooklyn")[0] == ("2026-12-01", "Took 2 photos")


def test_a_named_visit_is_a_fact_on_the_place(real):
    send_items(real, "location", {"id": "v1", "kind": "visit", "at": local(8, 30), "place": "Corner Cafe, Brooklyn", "data": {"lat": 1, "lon": 1}})
    assert facts(real.app.state.june, "Corner Cafe, Brooklyn") == [("2026-12-01", "Visited")]


def test_the_day_page_says_where(real):
    send_items(real, "photos", photo(1, 10, "Prospect Park, Brooklyn"), photo(2, 10, "Prospect Park, Brooklyn"), photo(3, 18))
    send_items(real, "location", {"id": "v1", "kind": "visit", "at": local(8, 30), "place": "Corner Cafe, Brooklyn", "data": {"lat": 1, "lon": 1}})
    page = real.get("/v1/days/2026-12-01").json()
    assert [(e["time"], e["text"]) for e in page["entries"]] == [
        ("08:30", "At Corner Cafe, Brooklyn"),
        ("10:01", "Took 2 photos at Prospect Park, Brooklyn"),
        ("18:03", "Took 1 photo"),
    ]


def test_forgetting_photos_takes_the_place_facts_too(real):
    state = real.app.state.june
    send_items(real, "photos", photo(1, 10, "Prospect Park, Brooklyn"))
    real.delete("/v1/sources/photos", params={"forget": "true"})
    assert facts(state, "Prospect Park, Brooklyn") == []


@pytest.fixture
def real_with_model(real_settings, fake_model, frozen):
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model"))
    client = start(settings)
    yield client
    client.__exit__(None, None, None)


def test_june_writes_its_own_line_for_the_day(real_with_model, fake_model):
    fake_model.replies.append("A slow morning, then the park in the afternoon.")
    send_items(real_with_model, "photos", photo(1, 15, "Prospect Park, Brooklyn"))
    # The first look waits a little for June's line, so the app gets it at once.
    first = real_with_model.get("/v1/days/2026-12-01").json()
    assert first["note"] == "A slow morning, then the park in the afternoon."
    asked = fake_model.calls[-1]["messages"][-1]["content"]
    assert "15:01 Took 1 photo at Prospect Park, Brooklyn" in asked
    # It's kept, and not asked for again while the day stays the same.
    calls = len(fake_model.calls)
    real_with_model.get("/v1/days/2026-12-01")
    assert len(fake_model.calls) == calls


def test_a_line_that_sounds_like_a_bot_isnt_kept(real_with_model, fake_model):
    fake_model.replies.append("Certainly! A truly vibrant day.")
    send_items(real_with_model, "photos", photo(1, 15))
    assert real_with_model.get("/v1/days/2026-12-01").json()["note"] == "A quiet one."
    assert real_with_model.get("/v1/days/2026-12-01").json()["note"] == "A quiet one."
    assert len(fake_model.calls) == 1  # not asked again until the day's entries change


def test_odd_names_and_texts_dont_block_an_import(real):
    state = real.app.state.june
    long_name = "The Very Long Name Of A Place " * 3  # an 80-character cut lands on a space
    send_items(real, "photos", photo(1, 10, long_name), photo(2, 11, "Cafe [downstairs]"))
    send_items(
        real,
        "calendar",
        {"id": "e1", "kind": "event", "at": local(15), "title": "Dinner\nand drinks  ", "people": [" Robin  Vale "], "place": "  \n"},
        {"id": "e2", "kind": "event", "at": local(16), "title": "Fine one"},
    )
    titles = {page.title for page in state.mine.store.pages()}
    assert "Cafe (downstairs)" in titles and "Robin Vale" in titles
    assert any(t.startswith("The Very Long Name") and t == t.strip() and len(t) <= 80 for t in titles)
    assert facts(state, "Robin Vale") == [("2026-12-01", "Dinner and drinks with Robin Vale")]
    assert facts(state, "Calendar") == [("2026-12-01", "Fine one")]


def test_a_fact_that_ends_like_a_label_still_goes_in(real):
    send_items(real, "reminders", {"id": "r1", "kind": "reminder", "at": local(9), "title": "Book flights (you)"})
    assert facts(real.app.state.june, "Reminders") == [("2026-12-01", "Book flights (you).")]


def test_a_refused_update_keeps_the_old_facts(real, monkeypatch):
    state = real.app.state.june
    send_items(real, "reminders", {"id": "r1", "kind": "reminder", "at": local(9), "title": "Pay rent"})
    original = state.importer._reminder

    def refuse(key, title, item):
        if title == "Pay the rent today":
            from june_server.memory.store import WikiError

            raise WikiError("refused")
        return original(key, title, item)

    monkeypatch.setattr(state.importer, "_reminder", refuse)
    real.post("/v1/ingest", json={"source": "reminders", "items": [{"id": "r1", "kind": "reminder", "at": local(9), "title": "Pay the rent today"}]})
    assert facts(state, "Reminders") == [("2026-12-01", "Pay rent")]
    assert state.importer.items("reminders")["r1"]["title"] == "Pay rent"  # the version the wiki shows

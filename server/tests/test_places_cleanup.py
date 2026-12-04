"""One page per place (``june places``): the plan only looks, apply collapses and merges as one change, undo takes it back."""

import datetime as dt
import json

import pytest

from june_server import places
from june_server.memory.pagefile import Source
from june_server.places import PlacesError
from test_map_places import CLIFF, HARBOR, NEARBY, photo, visit
from test_real_server import frozen, local, real, real_settings, send_items  # noqa: F401 (fixtures)

FAR = {"lat": 35.5, "lon": -30.25}  # the same name in another city, a long way off
DAY = dt.date(2026, 12, 1)


def kept(real):
    state = real.app.state.june
    return state, state.importer, state.mine.store


def build(real):
    """A server with pages made the way they were before: a fact per place and day, and a model's facts."""
    state, importer, store = kept(real)
    importer._made["_places_mode"] = {"one_page": False}
    send_items(
        real,
        "photos",
        photo(1, 9, "Harbor Cafe, Seaview"),
        photo(2, 10, "Harbor Cafe, Seaview"),
        photo(3, 11, "Harbor Cafe, Seaview"),
        photo(4, 9, "Harbor Cafe, Seaview", day=2),
        photo(5, 9, "Harbor Café, Seaview", NEARBY, day=3),
        photo(6, 10, "Harbor Café, Seaview", NEARBY, day=3),
        photo(7, 9, "Harbor Cafe, Elsewhere", FAR),
        photo(8, 9, "Gull Cliff, Seaview", CLIFF),
        photo(9, 10, "Gull Cliff, Seaview", CLIFF),
        photo(10, 9, "Quiet Yard, Seaview", CLIFF),
    )
    send_items(real, "location", visit(1, 15, "Gull Cliff, Seaview", day=2))
    send_items(real, "calendar", {"id": "e1", "kind": "event", "at": local(10, day=2), "title": "Dentist"})
    cafe = store.find("Harbor Cafe, Seaview")
    source = Source(kind="photo", id="src_one", title="Photos at Harbor Cafe, Seaview")
    importer.attach("photos", "p1", cafe.id, "Three photos were taken at the cafe", DAY, source, None)  # nothing else that day
    importer.attach("photos", "p4", cafe.id, "A photo was taken after the dentist", dt.date(2026, 12, 2), source, None)  # the calendar has the day
    yard = store.find("Quiet Yard, Seaview")
    store.add_fact(yard.id, "The owner's own note about the yard", by="you")
    return state, importer, store


def shape(store):
    return {
        page.id: (page.title, sorted(page.aliases), page.summary, [(f.id, f.text, f.date.isoformat(), f.set_by) for f in page.facts])
        for page in store.pages()
    }


def texts(store, title):
    return sorted(f.text for f in store.find(title).facts)


def test_the_plan_only_looks_and_says_counts(real, tmp_path):
    state, importer, store = build(real)
    before_made, before_pages, head = json.dumps(importer._made, sort_keys=True), shape(store), store.head()
    path = tmp_path / "plan.json"
    plan = places.write_plan(importer, store, path)
    assert plan.counts() == {
        "places": 5,
        "pages_to_collapse": 4,
        "per_day_facts": 6,  # cafe 2 days, the other cafe 1, the cliff 1 + 1 visit, one of the accented cafe
        "model_facts": 1,  # the day with nothing on the calendar; the other day keeps its fact
        "merge_pages": 1,
        "merge_groups": 1,
        "skipped": 1,  # the page that holds the owner's words
    }
    assert (json.dumps(importer._made, sort_keys=True), shape(store), store.head()) == (before_made, before_pages, head)
    # The file has ids and counts only: no names, no coordinates.
    written = path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    for word in ("Harbor", "Gull", "Quiet", "Seaview", "10.123", "-40.456", "-20.5", "50.25"):
        assert word not in written


def test_apply_collapses_merges_and_leaves_the_owners_pages(real, tmp_path):
    state, importer, store = build(real)
    items = {name: (importer.folder / f"{name}.json").read_bytes() for name in ("photos", "location")}
    yard = shape(store)[store.find("Quiet Yard, Seaview").id]
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    result = places.apply(importer, store, path, index=state.mine.index)
    assert (result["removed"], result["merge_pages"], result["skipped"]) == (7, 1, 1)

    # One count fact per place, dated by the newest; a model's fact about a day with something on the calendar stays.
    cafe = store.find("Harbor Cafe, Seaview")
    assert texts(store, "Harbor Cafe, Seaview") == ["A photo was taken after the dentist", "Took 6 photos"]
    assert max(f.date for f in cafe.facts) == dt.date(2026, 12, 3)
    assert texts(store, "Gull Cliff, Seaview") == ["Took 2 photos", "Visited"]
    assert texts(store, "Harbor Cafe, Elsewhere") == ["Took 1 photo"]
    # The two cafés are one page; the old title still finds it.
    assert store.find("Harbor Café, Seaview").id == cafe.id
    assert store.find("Harbor Cafe, Elsewhere").id != cafe.id  # another city is another place
    # What holds the owner's words is as it was, and so are the phone's photos and visits.
    assert shape(store)[store.find("Quiet Yard, Seaview").id] == yard
    assert {name: (importer.folder / f"{name}.json").read_bytes() for name in ("photos", "location")} == items
    # The map: one pin for the cafés, with all their photos.
    pins = {p.name: (p.count, p.lat, p.lon) for p in state.life.places()}
    assert pins["Harbor Cafe, Seaview"] == (6, HARBOR["lat"], HARBOR["lon"])
    assert "Harbor Café, Seaview" not in pins and len(pins) == 4


def test_after_apply_new_photos_update_the_one_count(real, tmp_path):
    state, importer, store = build(real)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    places.apply(importer, store, path, index=state.mine.index)
    send_items(real, "photos", photo(11, 12, "Gull Cliff, Seaview", CLIFF, day=4))
    assert texts(store, "Gull Cliff, Seaview") == ["Took 3 photos", "Visited"]
    assert [f.date.isoformat() for f in store.find("Gull Cliff, Seaview").facts if f.text == "Took 3 photos"] == ["2026-12-04"]


def test_planning_again_after_apply_keeps_what_undo_needs(real, tmp_path):
    state, importer, store = build(real)
    pages = shape(store)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    places.apply(importer, store, path, index=state.mine.index)
    places.write_plan(importer, store, path)  # to see what is left: it does not touch the undo record
    places.undo(importer, store, index=state.mine.index)
    assert shape(store) == pages


def test_japanese_names_are_not_empty_names(real, tmp_path):
    state, importer, store = build(real)
    send_items(
        real,
        "photos",
        photo(20, 9, "カフェひだまり, 海辺", HARBOR),
        photo(21, 9, "カフェあさひ, 海辺", NEARBY),  # another name, 150 m away: not the same place
        photo(22, 9, "カフェあさひ, 海辺", NEARBY),
    )
    drops = {store.get(step["drop"]).title for step in places.make_plan(importer, store).merges}
    assert drops == {"Harbor Café, Seaview"}
    assert places.folded("カフェひだまり") != places.folded("カフェあさひ") and places.folded("!!") == ""
    assert places.folded("The Café") == places.folded("cafe")


def test_undo_leaves_the_counting_mode_as_it_was(real, tmp_path):
    state, importer, store = kept(real)  # a new server: one count per place from the start
    send_items(
        real,
        "photos",
        photo(1, 9, "Harbor Cafe, Seaview"),
        photo(2, 10, "Harbor Cafe, Seaview"),
        photo(3, 11, "Harbor Café, Seaview", NEARBY),
    )
    assert importer.one_page_per_place()
    path = tmp_path / "plan.json"
    assert places.write_plan(importer, store, path).merges
    places.apply(importer, store, path, index=state.mine.index)
    places.undo(importer, store, index=state.mine.index)
    assert importer.one_page_per_place()
    send_items(real, "photos", photo(4, 12, "Gull Cliff, Seaview", CLIFF, day=2), photo(5, 12, "Gull Cliff, Seaview", CLIFF, day=3))
    assert texts(store, "Gull Cliff, Seaview") == ["Took 2 photos"]  # not a fact for each day


def test_a_running_june_holds_the_data_folder(real):
    state, importer, store = kept(real)
    folder = state.settings.server.data_dir
    assert places.hold_data_folder(folder) is None  # June holds it, whatever port she listens on
    said = []
    args = ["--config", str(state.settings.source), "--data-dir", str(folder)]
    assert places.run([*args, "apply"], said.append) == 1 and "June is running" in said[0]
    assert places.run([*args, "undo"], said.append) == 1


def test_a_plan_that_went_stale_or_was_applied_is_refused(real, tmp_path):
    state, importer, store = build(real)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    send_items(real, "photos", photo(12, 9, "Corner Bench, Seaview", FAR))  # something new: a new place with its own fact
    with pytest.raises(PlacesError, match="plan again"):
        places.apply(importer, store, path)
    places.write_plan(importer, store, path)
    places.apply(importer, store, path, index=state.mine.index)
    with pytest.raises(PlacesError, match="not undone"):
        places.apply(importer, store, path)


def test_undo_brings_back_both_pages_and_the_notes(real, tmp_path):
    state, importer, store = build(real)
    pages, made = shape(store), json.dumps(importer._made, sort_keys=True)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    places.apply(importer, store, path, index=state.mine.index)
    assert shape(store) != pages
    places.undo(importer, store, index=state.mine.index)
    assert shape(store) == pages  # both cafés, every fact with its id
    assert json.dumps(importer._made, sort_keys=True) == made
    assert store.find("Harbor Café, Seaview").title == "Harbor Café, Seaview"
    with pytest.raises(PlacesError, match="nothing to undo"):
        places.undo(importer, store)
    # The importer goes on the way it did before: a fact per place and day.
    send_items(real, "photos", photo(13, 9, "Gull Cliff, Seaview", CLIFF, day=5))
    assert [f.date.isoformat() for f in store.find("Gull Cliff, Seaview").facts if f.text == "Took 1 photo"] == ["2026-12-05"]


def test_an_undo_that_would_conflict_stops_and_changes_nothing(real, tmp_path):
    state, importer, store = build(real)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    places.apply(importer, store, path, index=state.mine.index)
    # Someone took out the count the apply wrote: the apply's change can't be reverted cleanly now.
    cliff = store.find("Gull Cliff, Seaview")
    count = next(f for f in cliff.facts if f.text.startswith("Took"))
    store.remove_fact(cliff.id, count.id, by="you")
    pages, made, head = shape(store), json.dumps(importer._made, sort_keys=True), store.head()
    with pytest.raises(PlacesError, match="Nothing was changed"):
        places.undo(importer, store)
    assert (shape(store), json.dumps(importer._made, sort_keys=True), store.head()) == (pages, made, head)
    assert json.load(open(places.applied_path(importer)))["undone"] is False


def test_no_merge_on_distance_alone(real, tmp_path):
    state, importer, store = build(real)
    send_items(real, "photos", photo(14, 9, "Totally Other Place, Seaview", HARBOR))  # on the cafe's spot, another name
    send_items(real, "photos", photo(15, 9, "Harbor Cafe, Seaview ", FAR))  # the cafe's name from far away: still the cafe, at the spot most photos share
    plan = places.make_plan(importer, store)
    drops = {store.get(step["drop"]).title for step in plan.merges}
    assert drops == {"Harbor Café, Seaview"}


def test_the_command(real):
    state, importer, store = build(real)
    folder = real.app.state.june.settings.server.data_dir
    said = []
    args = ["--config", str(state.settings.source), "--data-dir", str(folder)]
    assert places.run([*args, "plan"], said.append) == 0
    shown = "\n".join(said)
    assert "Nothing was changed" in shown and "Pages that would be merged into another: 1" in shown
    for word in ("Harbor", "Gull", "Quiet", "Seaview"):
        assert word not in shown  # counts only
    said.clear()
    assert places.run([*args, "apply"], said.append, lock=lambda folder: None) == 1
    assert "June is running" in said[0]
    said.clear()
    assert places.run([*args, "apply"], said.append, lock=lambda folder: object()) == 0
    assert "Done" in said[0]
    said.clear()
    assert places.run([*args, "undo"], said.append, lock=lambda folder: object()) == 0
    assert "Undone" in said[0]


def test_an_apply_that_changes_nothing_leaves_no_undo_record(real, tmp_path):
    state, importer, store = kept(real)  # a new server: nothing to collapse, nothing to merge
    send_items(real, "photos", photo(1, 9, "Harbor Cafe, Seaview"), photo(2, 10, "Gull Cliff, Seaview", CLIFF))
    path, said = tmp_path / "plan.json", []
    places.write_plan(importer, store, path)
    head, made = store.head(), json.dumps(importer._made, sort_keys=True)
    result = places.apply(importer, store, path, index=state.mine.index)
    assert result["changed"] is False and not places.applied_path(importer).exists()
    assert (store.head(), json.dumps(importer._made, sort_keys=True)) == (head, made)
    with pytest.raises(PlacesError, match="nothing to undo"):
        places.undo(importer, store)
    # It does not block the next one: a spelling variant arrives, and that plan applies and undoes.
    send_items(real, "photos", photo(3, 11, "Harbor Café, Seaview", NEARBY))
    places.write_plan(importer, store, path)
    assert places.apply(importer, store, path, index=state.mine.index)["changed"] is True
    places.undo(importer, store, index=state.mine.index)


def test_the_commands_it_prints_are_the_ones_that_work(real, tmp_path):
    state, importer, store = build(real)
    folder = state.settings.server.data_dir
    custom = tmp_path / "elsewhere" / "my-plan.json"
    said = []
    base = ["--config", str(state.settings.source), "--data-dir", str(folder)]
    free = lambda folder: object()  # noqa: E731 (June is not running)
    assert places.run([*base, "plan", str(custom)], said.append, lock=free) == 0
    printed = next(line for line in said if line.startswith("To make it"))
    assert str(custom) in printed and str(folder) in printed  # the plan file and the data folder it was told
    said.clear()
    assert places.run([*base, "apply", str(custom)], said.append, lock=free) == 0
    printed = next(line for line in said if line.startswith("Take it back"))
    assert str(folder) in printed and printed.endswith("undo")
    # That command, as printed, finds the record, though the plan lived somewhere else.
    said.clear()
    assert places.run([*base, "undo"], said.append, lock=free) == 0 and "Undone" in said[0]
    assert not (custom.parent / places.APPLIED_FILE).exists()


def test_a_clean_up_that_changed_no_page_still_can_be_undone(real, tmp_path):
    """Only pages that hold the owner's words have per-day facts: nothing to collapse, but new data now counts per place."""
    state, importer, store = kept(real)
    importer._made["_places_mode"] = {"one_page": False}
    send_items(real, "photos", photo(1, 9, "Quiet Yard, Seaview", CLIFF), photo(2, 9, "Quiet Yard, Seaview", CLIFF, day=2))
    store.add_fact(store.find("Quiet Yard, Seaview").id, "The owner's own note about the yard", by="you")
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    head = store.head()
    result = places.apply(importer, store, path, index=state.mine.index)
    assert (result["changed"], result["pages_changed"], store.head()) == (True, False, head)
    assert importer.one_page_per_place()
    send_items(real, "photos", photo(3, 9, "Gull Cliff, Seaview", CLIFF, day=2), photo(4, 9, "Gull Cliff, Seaview", CLIFF, day=3))
    assert texts(store, "Gull Cliff, Seaview") == ["Took 2 photos"]  # one count, not a fact a day
    places.undo(importer, store, index=state.mine.index)  # a record with no wiki change: the notes go back
    assert not importer.one_page_per_place()


def test_retire_keeps_the_clean_up_and_frees_the_next_plan(real, tmp_path):
    state, importer, store = build(real)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    places.apply(importer, store, path, index=state.mine.index)
    cliff = store.find("Gull Cliff, Seaview")
    store.remove_fact(cliff.id, next(f for f in cliff.facts if f.text.startswith("Took")).id, by="you")  # undo can't be clean now
    with pytest.raises(PlacesError, match="places retire"):
        places.undo(importer, store)
    send_items(real, "photos", photo(30, 9, "Corner Bench, Seaview", FAR), photo(31, 9, "Corner Bénch, Seaview", FAR))
    places.write_plan(importer, store, path)
    with pytest.raises(PlacesError, match="places retire"):
        places.apply(importer, store, path)
    pages, head = shape(store), store.head()
    places.retire(importer)
    assert (shape(store), store.head()) == (pages, head)  # nothing reverted
    with pytest.raises(PlacesError, match="nothing to retire"):
        places.retire(importer)  # once is enough
    assert places.apply(importer, store, path, index=state.mine.index)["changed"] is True


def test_a_message_names_the_commands_for_this_wiki(real, tmp_path):
    state, importer, store = build(real)
    folder = state.settings.server.data_dir
    base = ["--config", str(state.settings.source), "--data-dir", str(folder)]
    free = lambda folder: object()  # noqa: E731
    path, said = folder / "mine" / places.PLAN_FILE, []
    places.run([*base, "plan"], said.append, lock=free)
    places.run([*base, "apply"], said.append, lock=free)
    cliff = store.find("Gull Cliff, Seaview")
    store.remove_fact(cliff.id, next(f for f in cliff.facts if f.text.startswith("Took")).id, by="you")  # undo can't be clean now
    said.clear()
    assert places.run([*base, "undo"], said.append, lock=free) == 1
    assert f"june places --config {state.settings.source} --data-dir {folder} retire" in said[0]
    said.clear()
    assert places.run([*base, "apply"], said.append, lock=free) == 1
    assert "--data-dir" in said[0] and "retire" in said[0]


@pytest.mark.parametrize("stops", ["before the notes are saved", "before the record is finished"])
def test_an_apply_stopped_part_way_is_rolled_back(real, tmp_path, monkeypatch, stops):
    state, importer, store = build(real)
    pages, made = shape(store), json.dumps(importer._made, sort_keys=True)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    if stops == "before the notes are saved":
        monkeypatch.setattr(importer, "_save", lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    else:
        real_write, calls = places._write, []

        def write(file, value):
            calls.append(file)
            if len(calls) == 2:  # the record is written first and then finished: stop between the two
                raise KeyboardInterrupt()
            real_write(file, value)

        monkeypatch.setattr(places, "_write", write)
    with pytest.raises(KeyboardInterrupt):
        places.apply(importer, store, path, index=state.mine.index)
    assert shape(store) != pages  # the wiki change was made
    assert json.load(open(places.applied_path(importer)))["state"] == "pending"  # and the record says it did not finish
    monkeypatch.undo()
    said = []
    folder = state.settings.server.data_dir
    args = ["--config", str(state.settings.source), "--data-dir", str(folder)]
    assert places.run([*args, "undo"], said.append, lock=lambda folder: object()) == 0
    assert "interrupted" in said[0] and "rolled back" in said[0]
    assert shape(store) == pages
    on_disk = json.loads(importer._made_path.read_text())  # what a restarted June reads
    assert json.dumps(on_disk, sort_keys=True) == made
    assert not places.applied_path(importer).exists()
    importer._made.clear()
    importer._made.update(on_disk)
    # And the plan applies after that, as if nothing had happened.
    assert places.apply(importer, store, path, index=state.mine.index)["changed"] is True


def test_devanagari_vowel_signs_tell_names_apart(real):
    assert places.folded("राम") != places.folded("रीम")
    assert places.folded("राम कैफ़े") != places.folded("रीम कैफ़े")
    assert places.folded("Café Zoë") == places.folded("cafe zoe")
    state, importer, store = kept(real)
    send_items(
        real,
        "photos",
        photo(1, 9, "राम कैफ़े, मुंबई", HARBOR),
        photo(2, 9, "रीम कैफ़े, मुंबई", NEARBY),  # another name, 150 m away
    )
    assert places.make_plan(importer, store).merges == []


def test_a_far_location_does_not_hide_nearby_duplicates(real):
    state, importer, store = kept(real)
    UPTOWN, UPTOWN_NEAR = {"lat": 10.200, "lon": -40.456}, {"lat": 10.201, "lon": -40.456}  # about 8 km from the harbor, 110 m apart
    send_items(
        real,
        "photos",
        *[photo(n, 9, "Corner Cafe, Seaview", HARBOR) for n in range(1, 5)],  # the busiest location
        photo(10, 9, "Corner Cafe, Seaview ", HARBOR),
        photo(11, 9, "Corner Café, Seaview", UPTOWN),
        photo(12, 9, "Corner Café, Seaview", UPTOWN),
        photo(13, 9, "Corner Cafe!, Seaview", UPTOWN_NEAR),
    )
    plan = places.make_plan(importer, store)
    titles = lambda step: (store.get(step["keep"]).title, store.get(step["drop"]).title)  # noqa: E731
    assert [titles(m) for m in plan.merges] == [("Corner Café, Seaview", "Corner Cafe!, Seaview")]  # the two uptown pages, not the harbor one


def test_there_is_a_way_out_of_an_apply_that_stopped_and_can_not_be_rolled_back(real, tmp_path, monkeypatch):
    state, importer, store = build(real)
    path = tmp_path / "plan.json"
    places.write_plan(importer, store, path)
    real_write, calls = places._write, []

    def write(file, value):
        calls.append(file)
        if len(calls) == 2:  # stopped after the wiki commit, before the record is finished
            raise KeyboardInterrupt()
        real_write(file, value)

    monkeypatch.setattr(places, "_write", write)
    with pytest.raises(KeyboardInterrupt):
        places.apply(importer, store, path, index=state.mine.index)
    monkeypatch.undo()
    # June runs, and a new photo arrives at a place the clean-up changed: later changes now build on it.
    send_items(real, "photos", photo(40, 12, "Gull Cliff, Seaview", CLIFF, day=4))
    folder = state.settings.server.data_dir
    base = ["--config", str(state.settings.source), "--data-dir", str(folder)]
    free = lambda folder: object()  # noqa: E731
    said = []
    for command in ("undo", "apply"):
        said.clear()
        assert places.run([*base, command], said.append, lock=free) == 1
        assert "june places --config" in said[0] and "retire" in said[0], said  # it names the way out, with this wiki's flags
    said.clear()
    assert places.run([*base, "plan"], said.append, lock=free) == 0
    assert any("retire" in line for line in said)  # the warning names it too
    pages, head = shape(store), store.head()
    said.clear()
    assert places.run([*base, "retire"], said.append, lock=free) == 0
    joined = " ".join(said)
    assert "can't be rolled back" in joined and "keeps the wiki" in joined and "the record is gone" in joined
    assert (shape(store), store.head()) == (pages, head)  # nothing of the owner's was touched
    kept_record = json.load(open(places.applied_path(importer)))
    assert kept_record["undone"] and kept_record["retired"] and "before" not in kept_record  # nothing left to roll back
    # And the next plan applies from what is there.
    said.clear()
    assert places.run([*base, "plan"], said.append, lock=free) == 0 and not any("interrupted" in line for line in said)
    assert places.run([*base, "apply"], said.append, lock=free) == 0

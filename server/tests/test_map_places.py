"""Places on a map (contract 0.12): GET /map/places, and the flag that stops a board drawing a place twice."""

from types import SimpleNamespace

import contract
from helpers import fails, ok
from june_server import clock
from june_server.brain import system_prompt
from test_real_server import frozen, local, real, real_settings, send_items  # noqa: F401 (fixtures)

# Invented spots, out at sea. Whole numbers of thousandths, as the phone sends them.
HARBOR = {"lat": 10.123, "lon": -40.456}
NEARBY = {"lat": 10.124, "lon": -40.457}
CLIFF = {"lat": -20.5, "lon": 50.25}


def photo(n, hour, place=None, data=HARBOR, day=1):
    item = {"id": f"p{n}", "kind": "photo", "at": local(hour, n % 60, day=day), "data": data}
    return {**item, "place": place} if place else item


def visit(n, hour, place, data=CLIFF, day=1):
    return {"id": f"v{n}", "kind": "visit", "at": local(hour, 5, day=day), "place": place, "data": data}


def places(client):
    return ok(client.get("/v1/map/places"), contract.PLACES)["places"]


def test_places_for_a_paired_device(real):
    send_items(
        real,
        "photos",
        photo(1, 9, "Harbor Cafe, Seaview"),
        photo(2, 10, "Harbor Cafe, Seaview"),
        photo(3, 11, "Harbor Cafe, Seaview", NEARBY),
        photo(4, 12),  # no name yet: not a place
    )
    send_items(real, "location", visit(1, 15, "Gull Cliff, Seaview", day=2))
    found = places(real)
    store = real.app.state.june.mine.store
    assert [(p["name"], p["count"]) for p in found] == [("Gull Cliff, Seaview", 1), ("Harbor Cafe, Seaview", 3)]  # newest first
    cafe, cliff = found[1], found[0]
    # The spot most of its photos share.
    assert (cafe["lat"], cafe["lon"]) == (10.123, -40.456) and (cliff["lat"], cliff["lon"]) == (-20.5, 50.25)
    assert cafe["page_id"] == store.find("Harbor Cafe, Seaview").id and cliff["page_id"] == store.find("Gull Cliff, Seaview").id
    assert cafe["last_seen"].startswith("2026-12-01T11:") and cliff["last_seen"].startswith("2026-12-02T15:05")
    assert cafe["id"] != cliff["id"]
    # The link leads to its page.
    assert ok(real.get(f"/v1/wiki/pages/{cafe['page_id']}"), contract.PAGE)["title"] == "Harbor Cafe, Seaview"


def test_the_id_stays_the_same_and_counts_follow_the_phone(real):
    send_items(real, "photos", photo(1, 9, "Harbor Cafe, Seaview"), photo(2, 10, "Harbor Cafe, Seaview"))
    first = places(real)[0]
    send_items(real, "photos", photo(3, 11, "Harbor Cafe, Seaview"))
    second = places(real)[0]
    assert (second["id"], second["count"]) == (first["id"], 3)
    real.post("/v1/ingest", json={"source": "photos", "items": [{"id": "p3", "kind": "photo", "deleted": True}]})
    assert places(real)[0]["count"] == 2
    # Forgetting the source takes the places with it.
    real.delete("/v1/sources/photos", params={"forget": "true"})
    assert places(real) == []


def test_a_place_needs_a_sensible_spot(real):
    send_items(
        real,
        "photos",
        photo(1, 9, "No Spot Yard", data=None),
        photo(2, 9, "Text Spot Yard", data={"lat": "ten", "lon": "-40"}),
        photo(3, 9, "Off Planet Yard", data={"lat": 91, "lon": 10}),
        photo(4, 9, "Flag Yard", data={"lat": True, "lon": False}),
        photo(5, 9, "Fine Yard", data={"lat": 10.123456, "lon": -40.456789}),
    )
    # The pages are there, but only one has a spot, and it is rounded again.
    assert real.app.state.june.mine.store.find("No Spot Yard") is not None
    assert [(p["name"], p["lat"], p["lon"]) for p in places(real)] == [("Fine Yard", 10.123, -40.457)]


def test_two_names_merged_into_one_page_are_one_place(real):
    send_items(
        real,
        "photos",
        photo(1, 9, "Harbor Cafe, Seaview"),
        photo(2, 10, "Harbor Cafe, Seaview"),
        photo(3, 11, "Harbor Cafe Seaview", NEARBY),
        photo(4, 12, "Harbor Cafe Seaview", data=None),  # no spot of its own, but it still counts
    )
    store = real.app.state.june.mine.store
    before = {p["name"] for p in places(real)}
    assert before == {"Harbor Cafe, Seaview", "Harbor Cafe Seaview"}
    keep, drop = store.find("Harbor Cafe, Seaview"), store.find("Harbor Cafe Seaview")
    store.merge(keep.id, drop.id)
    (merged,) = places(real)
    # All four photos, at the spot most of the ones that have one share.
    assert (merged["name"], merged["count"], merged["page_id"]) == ("Harbor Cafe, Seaview", 4, keep.id)
    assert (merged["lat"], merged["lon"]) == (10.123, -40.456)


def test_a_page_that_is_not_a_place_is_not_a_pin(real):
    store = real.app.state.june.mine.store
    project = store.create("project", "Gull Cliff, Seaview")
    send_items(real, "location", visit(1, 15, "Gull Cliff, Seaview"))
    assert places(real) == []
    board = ok(real.get("/v1/map/boards/bd_project"), contract.BOARD)
    assert [(i["page_id"], i.get("on_map")) for i in board["items"]] == [(project.id, None)]


def test_no_places_on_a_new_server(real):
    assert real.get("/v1/map/places").json() == {"places": []}


def test_boards_keep_working_and_flag_what_is_on_the_map(real):
    send_items(real, "photos", photo(1, 9, "Harbor Cafe, Seaview"), photo(2, 9, "Quiet Yard", data=None))
    body = ok(real.get("/v1/map"), contract.MAP)
    (board,) = body["boards"]
    assert board["id"] == "bd_place" and board["count"] == len(board["items"]) == 2
    flags = {item["title"]: item.get("on_map") for item in board["items"]}
    assert flags == {"Harbor Cafe, Seaview": True, "Quiet Yard": None}
    # The board by id says the same, and a person's page is never flagged.
    assert ok(real.get("/v1/map/boards/bd_place"), contract.BOARD) == board


def test_sample_mode_has_one_invented_place(client):
    found = ok(client.get("/v1/map/places"), contract.PLACES)["places"]
    assert [(p["name"], p["page_id"]) for p in found] == [("The cabin", "pg_cabin")]
    assert client.get(f"/v1/wiki/pages/{found[0]['page_id']}").status_code == 200
    flagged = [i["page_id"] for b in ok(client.get("/v1/map"), contract.MAP)["boards"] for i in b["items"] if i.get("on_map")]
    assert flagged == ["pg_cabin"]


def prompt_for(state, withheld):
    pages = state.shield(state.mine.store.pages(), withheld)
    return system_prompt("", clock.today(), pages, "Sam", "Where did I take photos? Harbor Cafe, Gull Cliff")


def test_a_cloud_prompt_never_holds_coordinates(real):
    send_items(real, "photos", photo(1, 9, "Harbor Cafe, Seaview"), photo(2, 9, "Harbor Cafe, Seaview"))
    send_items(real, "location", visit(1, 15, "Gull Cliff, Seaview"))
    state = real.app.state.june
    spots = ["10.123", "-40.456", "-20.5", "50.25"]
    cloud = state.withheld_for(SimpleNamespace(where="cloud"))
    assert "location" in cloud  # the default
    assert "Harbor Cafe" in prompt_for(state, frozenset())  # the pages are in the prompt at home, without a spot
    for withheld in (cloud, frozenset()):  # frozenset() is the model at home: its pages hold no coordinates either
        assert not any(spot in prompt_for(state, withheld) for spot in spots)
    # Nor does a cloud model's prompt, with location let out of never_send.
    state.privacy.settings.never_send = [c for c in state.privacy.settings.never_send if c != "location"]
    open_cloud = state.withheld_for(SimpleNamespace(where="cloud"))
    assert "location" not in open_cloud
    assert not any(spot in prompt_for(state, open_cloud) for spot in spots)
    # While the route still has them, for the paired phone.
    assert {(p["lat"], p["lon"]) for p in places(real)} == {(10.123, -40.456), (-20.5, 50.25)}
    # With location withheld, the visit's page is gone from what the cloud model reads.
    assert "Gull Cliff" not in prompt_for(state, cloud).split("What you remember", 1)[-1]

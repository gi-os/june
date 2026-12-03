"""Wiki pages, the map and the Learned screen."""

import pytest

import contract
from helpers import RUN_DAY, empty, fails, ok

pytestmark = pytest.mark.usefixtures("pinned_day")  # the server's day and TODAY stay the same day, midnight or not
TODAY = RUN_DAY.isoformat()

# --- wiki -------------------------------------------------------------------


def test_page_list(client):
    body = ok(client.get("/v1/wiki/pages"), [contract.PAGE_SUMMARY])
    assert len(body) >= 6
    updated = [page["updated_at"] for page in body]
    assert updated == sorted(updated, reverse=True)


def test_page_list_search_and_limit(client):
    found = ok(client.get("/v1/wiki/pages", params={"query": "ethernet"}), [contract.PAGE_SUMMARY])
    assert [page["id"] for page in found] == ["pg_mac_mini"]
    assert client.get("/v1/wiki/pages", params={"query": "no such thing anywhere"}).json() == []
    assert len(client.get("/v1/wiki/pages", params={"limit": 2}).json()) == 2
    fails(client.get("/v1/wiki/pages", params={"limit": 0}), 422, "invalid_request")


def test_every_listed_page_opens(client):
    for summary in client.get("/v1/wiki/pages", params={"limit": 100}).json():
        page = ok(client.get(f"/v1/wiki/pages/{summary['id']}"), contract.PAGE)
        assert page["title"] == summary["title"]
        assert summary["link_count"] == len(page["links"])


def test_pages_show_every_optional_field_both_ways(client):
    pages = [
        client.get(f"/v1/wiki/pages/{summary['id']}").json()
        for summary in client.get("/v1/wiki/pages", params={"limit": 100}).json()
    ]
    facts = [fact for page in pages for fact in page["facts"]]
    history = [item for page in pages for item in page["history"]]
    assert {"source" in fact for fact in facts} == {True, False}
    assert {"image" in fact for fact in facts} == {True, False}
    assert {"images" in page for page in pages} == {True, False}
    assert {fact["set_by"] for fact in facts} == {"june", "you"}
    assert {"replaced_by" in item for item in history} == {True, False}


def test_links_point_at_real_pages(client):
    ids = {page["id"] for page in client.get("/v1/wiki/pages", params={"limit": 100}).json()}
    for page_id in ids:
        for link in client.get(f"/v1/wiki/pages/{page_id}").json()["links"]:
            assert link["id"] in ids


def test_unknown_page(client):
    body = fails(client.get("/v1/wiki/pages/pg_nope"), 404, "not_found")
    assert body == {"error": {"code": "not_found", "message": "Page not found"}}


def test_your_edits_are_marked_as_yours(client):
    before = client.get("/v1/wiki/pages/pg_sam").json()
    patch = {
        "summary": "A close friend who loves the lake.",
        "add_facts": [{"text": "Allergic to cats.", "date": "2026-10-02"}, {"text": "Moved in September."}],
        "remove_fact_ids": [before["facts"][0]["id"]],
    }
    after = ok(client.patch("/v1/wiki/pages/pg_sam", json=patch), contract.PAGE)

    assert after["summary"] == patch["summary"]
    assert before["facts"][0]["id"] not in {fact["id"] for fact in after["facts"]}
    added = after["facts"][-2:]
    assert [(fact["text"], fact["date"], fact["set_by"]) for fact in added] == [
        ("Allergic to cats.", "2026-10-02", "you"),
        ("Moved in September.", TODAY, "you"),
    ]
    assert len({fact["id"] for fact in after["facts"]}) == len(after["facts"])
    # The removed fact moved to the page's history. (The old summary is in
    # the wiki's git history, not on the page.)
    assert [item["text"] for item in after["history"]] == [
        *(item["text"] for item in before["history"]),
        before["facts"][0]["text"],
    ]
    assert after["updated_at"] >= before["updated_at"]
    assert client.get("/v1/wiki/pages/pg_sam").json() == after


def test_an_empty_patch_changes_nothing_but_the_time(client):
    before = client.get("/v1/wiki/pages/pg_cabin").json()
    after = ok(client.patch("/v1/wiki/pages/pg_cabin", json={}), contract.PAGE)
    assert {**after, "updated_at": None} == {**before, "updated_at": None}


def test_a_bad_patch_changes_nothing(client):
    before = client.get("/v1/wiki/pages/pg_sam").json()
    bad = {"summary": "Changed", "remove_fact_ids": ["fact_nope"]}
    fails(client.patch("/v1/wiki/pages/pg_sam", json=bad), 404, "not_found")
    fails(client.patch("/v1/wiki/pages/pg_sam", json={"add_facts": [{"date": "2026-10-02"}]}), 422, "invalid_request")
    fails(client.patch("/v1/wiki/pages/pg_nope", json={"summary": "x"}), 404, "not_found")
    assert client.get("/v1/wiki/pages/pg_sam").json() == before


# --- map --------------------------------------------------------------------


def test_map(client):
    body = ok(client.get("/v1/map"), contract.MAP)
    assert len(body["boards"]) >= 3
    items = [item for board in body["boards"] for item in board["items"]]
    assert {"status" in item for item in items} == {True, False}
    assert {"image" in item for item in items} == {True, False}
    assert any(board["links"] for board in body["boards"])
    assert any(board["notes"] for board in body["boards"])


def test_each_board_opens_and_is_consistent(client):
    pages = {page["id"] for page in client.get("/v1/wiki/pages", params={"limit": 100}).json()}
    for listed in client.get("/v1/map").json()["boards"]:
        board = ok(client.get(f"/v1/map/boards/{listed['id']}"), contract.BOARD)
        assert board == listed
        assert board["count"] == len(board["items"])
        on_board = {item["page_id"] for item in board["items"]}
        assert on_board <= pages
        for link in board["links"]:
            assert {link["from"], link["to"]} <= on_board


def test_unknown_board(client):
    fails(client.get("/v1/map/boards/bd_nope"), 404, "not_found")


# --- learned ----------------------------------------------------------------


def test_nights_are_oldest_to_newest(client):
    body = ok(client.get("/v1/learned/nights"), [contract.NIGHT])
    assert len(body) == 7
    dates = [night["date"] for night in body]
    assert dates == sorted(dates) and dates[-1] < TODAY
    assert all(night["changes"] for night in body)


def test_nights_limit(client):
    week = client.get("/v1/learned/nights").json()
    three = ok(client.get("/v1/learned/nights", params={"limit": 3}), [contract.NIGHT])
    assert three == week[-3:]
    fails(client.get("/v1/learned/nights", params={"limit": 0}), 422, "invalid_request")


def test_nights_show_a_score_only_on_some_nights(client):
    nights = client.get("/v1/learned/nights", params={"limit": 60}).json()
    assert {"score" in night for night in nights} == {True, False}


def test_undo_takes_the_change_away(client):
    change = client.get("/v1/learned/nights").json()[-1]["changes"][0]
    empty(client.post(f"/v1/learned/changes/{change['id']}/undo"))
    left = [c["id"] for night in client.get("/v1/learned/nights").json() for c in night["changes"]]
    assert change["id"] not in left
    # Undoing twice is not an error.
    empty(client.post(f"/v1/learned/changes/{change['id']}/undo"))


def test_undo_of_something_unknown(client):
    fails(client.post("/v1/learned/changes/chg_nope/undo"), 404, "not_found")

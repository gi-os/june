"""The wiki endpoints, now served from the real store and index: page files in
a git repository under <data_dir>/sample/, searched with full text."""

import subprocess

from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import fails, ok
from june_server.app import create_app


def search(client, query, **more):
    found = ok(client.get("/v1/wiki/pages", params={"query": query, **more}), [contract.PAGE_SUMMARY])
    return [page["id"] for page in found]


def wiki_folder(client):
    return client.app.state.settings.server.data_dir / "sample" / "wiki"


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True).stdout


def restarted(settings):
    client = TestClient(create_app(settings), client=("127.0.0.1", 50000))
    token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def test_search_as_you_type(client):
    assert search(client, "ether") == ["pg_mac_mini"]  # an unfinished last word
    assert search(client, "ETHERNET") == ["pg_mac_mini"]
    assert search(client, "wi-fi drops") == ["pg_mac_mini"]
    assert search(client, "lake") == ["pg_sam", "pg_cabin"] or search(client, "lake") == ["pg_cabin", "pg_sam"]
    assert search(client, "zebra") == []
    assert search(client, "   ") == search(client, "")  # no words: the plain list


def test_every_word_must_be_on_the_page_but_not_in_one_fact(client):
    # "battery" and "downloading" are in two different facts on the GPU box page.
    assert search(client, "battery downloading") == ["pg_gpu_box"]
    assert search(client, "battery zebra") == []


def test_a_title_match_comes_before_a_mention(client):
    found = search(client, "home server")
    assert found[0] == "pg_home_server" and "pg_mac_mini" in found[1:]


def test_accents_and_case_do_not_matter(client):
    client.patch("/v1/wiki/pages/pg_cabin", json={"add_facts": [{"text": "The café in the village opens at seven."}]})
    assert search(client, "cafe") == ["pg_cabin"] and search(client, "CAFÉ") == ["pg_cabin"]


def test_nothing_typed_can_break_the_search(client):
    for odd in ['"', "AND", "sam OR", "*", "(", "sam's", "a AND (b", "NEAR(a b)", "title:sam", "-", "sam*", "\\"]:
        ok(client.get("/v1/wiki/pages", params={"query": odd}), [contract.PAGE_SUMMARY])
    assert search(client, "sam's")[0] == "pg_sam"
    assert len(search(client, "the", limit=2)) == 2


def test_an_edit_is_searchable_at_once(client):
    assert search(client, "allergic") == []
    client.patch("/v1/wiki/pages/pg_sam", json={"add_facts": [{"text": "Allergic to cats."}]})
    assert search(client, "allergic") == ["pg_sam"]
    fact = client.get("/v1/wiki/pages/pg_sam").json()["facts"][-1]
    client.patch("/v1/wiki/pages/pg_sam", json={"remove_fact_ids": [fact["id"]]})
    assert search(client, "allergic") == []


def test_an_edit_is_one_commit_signed_by_you(client):
    client.get("/v1/wiki/pages/pg_sam")
    folder = wiki_folder(client)
    before = git(folder, "rev-list", "--count", "HEAD").strip()
    first = client.get("/v1/wiki/pages/pg_sam").json()["facts"][0]["id"]
    patch = {"summary": "My oldest friend.", "add_facts": [{"text": "Allergic to cats."}], "remove_fact_ids": [first]}
    ok(client.patch("/v1/wiki/pages/pg_sam", json=patch), contract.PAGE)

    assert int(git(folder, "rev-list", "--count", "HEAD")) == int(before) + 1
    assert git(folder, "log", "-1", "--format=%an|%s").strip() == "You|Edit Sam in the app"
    assert git(folder, "status", "--porcelain") == ""
    # The page is an ordinary file, with your facts marked as yours.
    text = (folder / "people" / "sam.md").read_text()
    assert "summary_by: you" in text and "Allergic to cats. (you) ^fact_" in text


def test_an_edit_that_changes_nothing_makes_no_commit(client):
    page = client.get("/v1/wiki/pages/pg_sam").json()
    head = git(wiki_folder(client), "rev-parse", "HEAD")
    assert ok(client.patch("/v1/wiki/pages/pg_sam", json={"summary": page["summary"]}), contract.PAGE) == page
    assert git(wiki_folder(client), "rev-parse", "HEAD") == head


def test_words_a_page_cannot_hold_are_refused(client):
    before = client.get("/v1/wiki/pages/pg_sam").json()
    # "(you)" at the end of a line is how the file marks a fact as yours.
    bad = {"summary": "Changed", "add_facts": [{"text": "Fine."}, {"text": "He said it was fine (you)"}]}
    fails(client.patch("/v1/wiki/pages/pg_sam", json=bad), 422, "invalid_request")
    fails(client.patch("/v1/wiki/pages/pg_sam", json={"add_facts": [{"text": "Two\nlines"}]}), 422, "invalid_request")
    assert client.get("/v1/wiki/pages/pg_sam").json() == before
    assert git(wiki_folder(client), "status", "--porcelain") == ""


def test_edits_survive_a_restart(settings):
    with restarted(settings) as first:
        first.patch("/v1/wiki/pages/pg_sam", json={"add_facts": [{"text": "Allergic to cats."}]})
        edited = first.get("/v1/wiki/pages/pg_sam").json()
    with restarted(settings) as second:
        assert second.get("/v1/wiki/pages/pg_sam").json() == edited
        assert search(second, "allergic") == ["pg_sam"]
        assert len(second.get("/v1/wiki/pages").json()) == 8  # not seeded twice


def test_the_index_follows_the_wiki_and_can_be_thrown_away(settings):
    with restarted(settings) as first:
        first.get("/v1/wiki/pages")
        folder = wiki_folder(first)
    # Someone edits a page in an editor and commits it by hand.
    page = folder / "places" / "the-cabin.md"
    page.write_text(page.read_text().replace("two hours north", "two hours north, past the windmill"))
    git(folder, "-c", "user.name=Someone", "-c", "user.email=someone", "commit", "--quiet", "-am", "By hand")
    with restarted(settings) as second:
        assert search(second, "windmill") == ["pg_cabin"]
        assert "windmill" in second.get("/v1/wiki/pages/pg_cabin").json()["summary"]

    (folder.parent / "index.sqlite").unlink()
    with restarted(settings) as third:
        assert search(third, "windmill") == ["pg_cabin"] and search(third, "ether") == ["pg_mac_mini"]


def test_a_deleted_image_does_not_break_its_page(client):
    client.get("/v1/wiki/pages/pg_mac_mini")
    # As if the image file were removed from the uploads folder.
    del client.app.state.uploads._images["img_sample_shelf"]
    page = ok(client.get("/v1/wiki/pages/pg_mac_mini"), contract.PAGE)
    assert [image["id"] for image in page["images"]] == ["img_sample_mac_mini"]

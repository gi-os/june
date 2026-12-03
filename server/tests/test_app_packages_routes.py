"""An installed package through the 0.9 apps routes (contract 0.11, "App packages"): ``GET /apps`` lists it, and
``GET``, ``refresh``, ``actions`` and ``DELETE /apps/{id}`` hand its id to ``state.packages``. On the fake workroom."""

from __future__ import annotations

import datetime as dt

import contract
from app_rig import make_rig, write_app
from helpers import ok


def with_library(client, tmp_path):
    """The sample server, with its packages swapped for the rig's (a fake workroom) and the Library installed."""
    state = client.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages
    install_id = client.portal.call(rig.install, write_app(tmp_path / "library"))
    return state, rig, install_id


def looks(rig, install_id) -> int:
    return rig.packages.store.state(install_id).get("looks", 0)


def test_the_apps_list_holds_an_installed_package_beside_the_apps_june_made(client, tmp_path):
    made = ok(client.get("/v1/apps"), [contract.APP_SUMMARY])
    _, _, install_id = with_library(client, tmp_path)
    listed = ok(client.get("/v1/apps"), [contract.APP_SUMMARY])
    assert [app["id"] for app in listed if app["id"] != install_id] == [app["id"] for app in made]
    library = next(app for app in listed if app["id"] == install_id)
    assert library["from"] == "outside" and library["version"] == "1.0.0" and "view" in library["parts"]
    stamps = [dt.datetime.fromisoformat(app["updated_at"]) for app in listed]
    assert stamps == sorted(stamps, reverse=True)  # most recently updated first, whichever kind
    assert all("from" not in app for app in listed if app["id"] != install_id)  # a 0.9 app is as it was


def test_opening_a_package_runs_its_view_as_app_run_and_shows_what_it_is(client, tmp_path):
    state, rig, install_id = with_library(client, tmp_path)
    before = looks(rig, install_id)
    view = ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
    assert view["blocks"][0] == {"type": "heading", "text": "Loans"}
    assert {"type": "text", "text": "no network"} in view["blocks"]
    assert view["about"]["package_id"] == "example.library" and view["about"]["from"] == "outside"
    assert looks(rig, install_id) == before + 1
    ok(client.post(f"/v1/apps/{install_id}/refresh"), contract.APP_VIEW)
    pressed = ok(client.post(f"/v1/apps/{install_id}/actions/renew", json={"values": {"loan": "L124"}}), contract.ACTION_RESULT)
    assert pressed["view"]["id"] == install_id
    assert looks(rig, install_id) == before + 3
    runs = [entry for entry in state.gate.sentinel.tail(1000) if entry.get("kind") == "app.run" and entry.get("target") == install_id]
    assert len(runs) >= 3  # each run passed the server's gate


def test_a_paused_package_shows_its_last_view_without_running_and_its_buttons_are_refused(client, tmp_path):
    _, rig, install_id = with_library(client, tmp_path)
    ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
    assert client.patch(f"/v1/apps/{install_id}", json={"paused": True}).status_code == 200
    before = looks(rig, install_id)
    view = ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
    assert view["status"] == "paused" and view["problem"] == "Paused" and view["blocks"][0]["text"] == "Loans"
    listed = ok(client.get("/v1/apps"), [contract.APP_SUMMARY])
    assert next(app for app in listed if app["id"] == install_id)["summary"] == "Paused"
    refused = client.post(f"/v1/apps/{install_id}/actions/renew", json={"values": {}})
    assert refused.status_code == 409, refused.text
    assert looks(rig, install_id) == before


def test_while_june_is_paused_the_owner_still_opens_a_package_as_a_09_app(client, tmp_path):
    """Opening an app is the owner's own look (app.run, a reads kind): a paused June still draws it, as for a 0.9 app.
    Its background part and its tools stop (tests/test_app_packages.py)."""
    state, rig, install_id = with_library(client, tmp_path)
    made = ok(client.get("/v1/apps"), [contract.APP_SUMMARY])
    before = looks(rig, install_id)
    state.gate.sentinel.pause("test")
    try:
        ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
        others = [app["id"] for app in made if app["id"] != install_id]
        if others:
            assert client.get(f"/v1/apps/{others[0]}").status_code == 200
    finally:
        state.gate.sentinel.resume()
    assert looks(rig, install_id) == before + 1


def test_deleting_a_package_removes_it_with_an_undo_and_leaves_the_apps_june_made(client, tmp_path):
    made = ok(client.get("/v1/apps"), [contract.APP_SUMMARY])
    _, rig, install_id = with_library(client, tmp_path)
    assert client.delete(f"/v1/apps/{install_id}").status_code == 204
    assert not rig.packages.store.has(install_id)
    assert client.get(f"/v1/apps/{install_id}").status_code == 404
    assert [app["id"] for app in ok(client.get("/v1/apps"), [contract.APP_SUMMARY])] == [app["id"] for app in made]
    removed = next(item for item in rig.packages.store.done() if item["title"] == "Removed Library")
    assert removed["undo"]["label"] == "Put back"
    if made:
        assert ok(client.get(f"/v1/apps/{made[0]['id']}"), contract.APP_VIEW)["id"] == made[0]["id"]  # still the 0.9 route


def test_an_id_that_isnt_a_package_name_is_never_read_as_a_path(client):
    for app_id in ("..", "app_..", "con_"):
        assert client.get(f"/v1/apps/{app_id}").status_code in (404, 422)

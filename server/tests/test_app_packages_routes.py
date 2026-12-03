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
    assert client.post(f"/v1/apps/{install_id}/actions/renew", json={"values": {"loan": "L124"}}).status_code == 404  # its view offers none
    assert looks(rig, install_id) == before + 2
    runs = [entry for entry in state.gate.sentinel.tail(1000) if entry.get("kind") == "app.run" and entry.get("target") == install_id]
    assert len(runs) >= 2  # each run passed the server's gate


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


def test_deleting_a_package_then_undo_in_what_june_did_puts_it_back(client, tmp_path):
    state, rig, install_id = with_library(client, tmp_path)
    rig.packages.store.publish = state._app_did  # as State wires its own packages
    assert client.delete(f"/v1/apps/{install_id}").status_code == 204
    removed = next(item for item in client.get("/v1/activity").json()["items"] if item["title"] == "Removed Library")
    assert removed["undo"]["label"] == "Put back"
    undone = client.post(f"/v1/activity/{removed['id']}/undo")
    assert undone.status_code == 200, undone.text
    assert rig.packages.store.has(install_id) and client.get(f"/v1/apps/{install_id}").status_code == 200
    again = client.post(f"/v1/activity/{removed['id']}/undo")  # the same item again changes nothing
    assert again.status_code == 200 and rig.packages.store.ids() == [install_id]


FORM_MANIFEST = """
format = 1

[app]
id = "example.tips"
name = "Tips"
version = "1.0.0"
publisher = "Example Labs"
does = "Tips you add"
pebble = "ochre"

[view]
file = "view.py"
"""
FORM_VIEW = '''import json, sys
request = json.load(sys.stdin)
state = request.get("state") or {}
if request.get("action") == "add":
    state.setdefault("added", []).append(request.get("values"))
form = {"type": "form", "id": "add", "fields": [{"id": "amount", "label": "Amount", "kind": "money", "required": True}],
        "submit": {"action_id": "add", "label": "Add"}}
print(json.dumps({"blocks": [form, {"type": "text", "text": str(len(state.get("added", [])))}], "state": state}))
'''


def test_a_packages_form_is_checked_like_a_09_apps_before_it_runs(client, tmp_path):
    state = client.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages
    install_id = client.portal.call(rig.install, write_app(tmp_path / "tips", manifest=FORM_MANIFEST, view=FORM_VIEW))
    ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
    bad = client.post(f"/v1/apps/{install_id}/actions/add", json={"values": {"amount": "12.345"}})
    assert bad.status_code == 422 and bad.json()["error"]["field"] == "amount", bad.text
    assert client.post(f"/v1/apps/{install_id}/actions/nope", json={"values": {}}).status_code == 404
    assert rig.packages.store.state(install_id).get("added") is None  # neither one ran it
    done = ok(client.post(f"/v1/apps/{install_id}/actions/add", json={"values": {"amount": "12.50"}}), contract.ACTION_RESULT)
    assert done["view"]["blocks"][-1]["text"] == "1"


def test_opening_an_app_that_needs_its_settings_runs_nothing_until_they_are_set(client, tmp_path):
    from test_app_packages import BRANCH, BRANCH_VIEW

    state = client.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages
    install_id = client.portal.call(rig.install, write_app(tmp_path / "branch", manifest=BRANCH, view=BRANCH_VIEW))
    waiting = ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
    assert waiting["problem"] == "Needs its settings" and waiting["blocks"] == []
    changed = client.patch(f"/v1/apps/{install_id}", json={"settings": {"branch": "Riverside"}})
    assert changed.status_code == 200 and changed.json()["app"]["blocks"] == [{"type": "text", "text": "Hours at Riverside"}]
    assert ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)["blocks"] == [{"type": "text", "text": "Hours at Riverside"}]


def test_countdown_keeps_its_101st_date_and_removes_it_through_its_own_action(client, tmp_path):
    from june_server.app_packages.catalog import CHECKOUT

    state = client.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages
    install_id = client.portal.call(rig.install, CHECKOUT / "apps" / "june.countdown", "catalog")
    rig.packages.store.save_state(install_id, {"dates": [{"title": f"Day {n}", "date": "2027-01-01"} for n in range(100)]})
    ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)

    def rows(view):
        return [item for block in view["blocks"] if block["type"] == "list" for item in block["items"]]

    added = ok(client.post(f"/v1/apps/{install_id}/actions/add", json={"values": {"title": "Dentist", "date": "2027-02-01"}}), contract.ACTION_RESULT)
    assert len(rows(added["view"])) == 101 and rows(added["view"])[-1]["title"] == "Dentist"
    assert sum(block["type"] == "list" for block in added["view"]["blocks"]) == 2  # 100 rows a list at most
    removed = ok(client.post(f"/v1/apps/{install_id}/actions/remove-100", json={}), contract.ACTION_RESULT)
    assert len(rows(removed["view"])) == 100 and all(row["title"] != "Dentist" for row in rows(removed["view"]))


def test_an_action_that_cant_run_or_fails_is_a_409_and_the_owner_keeps_what_they_typed(client, tmp_path):
    state = client.app.state.june
    rig = make_rig(tmp_path)
    state.packages = rig.packages
    install_id = client.portal.call(rig.install, write_app(tmp_path / "tips", manifest=FORM_MANIFEST, view=FORM_VIEW))
    ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
    (rig.packages.store.package_dir(install_id) / "view.py").write_text("import sys\nsys.exit('broken now')\n")
    failed = client.post(f"/v1/apps/{install_id}/actions/add", json={"values": {"amount": "12.50"}})
    assert failed.status_code == 409 and "couldn't do that" in failed.json()["error"]["message"], failed.text
    rig.packages.runtime.backend = None  # the workroom went away: opening shows the last view, an action is refused
    opened = ok(client.get(f"/v1/apps/{install_id}"), contract.APP_VIEW)
    assert opened["status"] == "needs_workroom"
    refused = client.post(f"/v1/apps/{install_id}/actions/add", json={"values": {"amount": "12.50"}})
    assert refused.status_code == 409 and "can't do that now" in refused.json()["error"]["message"], refused.text

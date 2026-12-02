"""What June did (contract 0.9): the log, Undo for each kind that can be undone, 409, the 90 days and the evening recap."""

import dataclasses
import datetime as dt
import json
import os

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from fake_apns import FakeApns
from helpers import fails, ok, until
from june_server import clock, push
from june_server.activity import ActivityLog, Undo
from june_server.app import create_app
from june_server.config import YouSettings
from june_server.models import Proposal

from test_push import KEY_ID, TEAM_ID, BUNDLE, TOKEN, at, key, run, sweep  # noqa: F401 (the fixtures are used by name)
from june_server.config import PushSettings


@pytest.fixture
def now(monkeypatch):
    moment = {"now": at(12)}
    monkeypatch.setattr(clock, "now", lambda: moment["now"])
    return moment


@pytest.fixture
def real_settings(settings, tmp_path):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    return dataclasses.replace(settings, source=config, you=YouSettings(name="Sam"))


def start(settings):
    client = TestClient(create_app(settings), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    return client


@pytest.fixture
def real(real_settings, now):
    client = start(real_settings)
    yield client
    client.__exit__(None, None, None)


def state(client):
    return client.app.state.june


def tool(client, tool_name, /, **args):
    """June uses one of her tools in a chat turn."""
    call = {"function": {"name": tool_name, "arguments": json.dumps(args)}}
    return run(client, state(client)._use_tool, call, "what they asked")


def items(client, **query):
    return ok(client.get("/v1/activity", params=query), contract.ACTIVITY_PAGE)


def newest(client):
    return items(client)["items"][0]


def undo(client, item):
    return client.post(f"/v1/activity/{item['id']}/undo", json={})


# --- the list ------------------------------------------------------------------------------------------------------------


def test_a_new_server_has_done_nothing(real):
    assert items(real) == {"items": []}


def test_the_list_is_newest_first_in_pages(real, now):
    log = state(real).activity
    for number in range(5):
        now["now"] = at(8 + number)
        log.record("other", f"Thing {number}")
    first = items(real, limit=2)
    assert [item["title"] for item in first["items"]] == ["Thing 4", "Thing 3"] and first["more"] is True
    second = items(real, limit=2, before=first["items"][-1]["id"])
    assert [item["title"] for item in second["items"]] == ["Thing 2", "Thing 1"] and second["more"] is True
    last = items(real, limit=2, before=second["items"][-1]["id"])
    assert [item["title"] for item in last["items"]] == ["Thing 0"] and "more" not in last
    assert items(real, before="atv_gone") == {"items": []}
    fails(real.get("/v1/activity", params={"limit": 0}), 422, "invalid_request")


def test_the_log_is_private_and_only_grows(real, real_settings, now):
    log = state(real).activity
    log.record("made", "Made a thing", undo=Undo("sample"))
    path = real_settings.server.data_dir / "activity.jsonl"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    before = path.read_text()
    log.record("other", "Another")
    assert path.read_text().startswith(before)


def test_what_it_says_is_left_out_when_empty_and_never_null(real):
    state(real).activity.record("other", "Plain")
    item = newest(real)
    assert set(item) == {"id", "at", "kind", "title", "on_her_own"}


# --- a few days of it, and the 90 days ---------------------------------------------------------------------------------------


def test_items_are_kept_for_90_days(tmp_path, now):
    path = tmp_path / "activity.jsonl"
    log = ActivityLog(path)
    log.record("other", "Old", at=now["now"] - dt.timedelta(days=91))
    log.record("other", "Edge", at=now["now"] - dt.timedelta(days=89))
    log.record("other", "New")
    again = ActivityLog(path)
    assert [item.title for item in again.page().items] == ["New", "Edge"]
    assert "Old" not in path.read_text()


# --- recording what June changes, and Undo ----------------------------------------------------------------------------------


def test_a_file_June_writes_is_recorded_and_undo_removes_it(real, real_settings):
    said = tool(real, "write_file", path="notes/plan.txt", content="First draft")[0]
    assert said.startswith("Wrote")
    item = newest(real)
    assert (item["kind"], item["title"], item["on_her_own"], item["undo"]) == ("made", "Wrote notes/plan.txt", False, {"label": "Remove"})
    path = real_settings.server.data_dir / "workspace" / "notes" / "plan.txt"
    assert path.read_text() == "First draft"
    undone = ok(undo(real, item), contract.ACTIVITY)
    assert undone["undone_at"] and "undo" not in undone
    assert not path.exists()
    # The same again changes nothing.
    assert ok(undo(real, item), contract.ACTIVITY)["undone_at"] == undone["undone_at"]
    assert newest(real)["undone_at"] == undone["undone_at"]


def test_a_file_June_changes_is_put_back_as_it_was(real, real_settings):
    path = real_settings.server.data_dir / "workspace" / "plan.txt"
    tool(real, "write_file", path="plan.txt", content="Version one")
    tool(real, "write_file", path="plan.txt", content="Version two")
    item = newest(real)
    assert (item["kind"], item["title"], item["undo"]) == ("changed", "Changed plan.txt", {"label": "Undo"})
    ok(undo(real, item), contract.ACTIVITY)
    assert path.read_text() == "Version one"


def test_writing_the_same_words_again_changes_nothing_so_it_is_not_recorded(real):
    tool(real, "write_file", path="plan.txt", content="Same")
    tool(real, "write_file", path="plan.txt", content="Same")
    assert len(items(real)["items"]) == 1


def test_undo_is_refused_once_the_file_was_changed_since(real, real_settings):
    tool(real, "write_file", path="plan.txt", content="Mine")
    item = newest(real)
    (real_settings.server.data_dir / "workspace" / "plan.txt").write_text("Edited by you since")
    fails(undo(real, item), 409, "conflict")
    assert (real_settings.server.data_dir / "workspace" / "plan.txt").read_text() == "Edited by you since"
    assert "undone_at" not in newest(real)


def test_undo_survives_a_restart(real_settings, now):
    first = start(real_settings)
    tool(first, "write_file", path="plan.txt", content="One")
    tool(first, "write_file", path="plan.txt", content="Two")
    first.__exit__(None, None, None)
    second = start(real_settings)
    try:
        item = newest(second)
        assert item["undo"] == {"label": "Undo"}
        ok(undo(second, item), contract.ACTIVITY)
        assert (real_settings.server.data_dir / "workspace" / "plan.txt").read_text() == "One"
    finally:
        second.__exit__(None, None, None)
    third = start(real_settings)
    try:
        assert "undone_at" in newest(third) and "undo" not in newest(third)
    finally:
        third.__exit__(None, None, None)


def test_a_skill_June_learns_is_removed_or_put_back(real):
    tool(real, "save_skill", name="packing-list", description="Make a packing list", instructions="List what to pack, by day.")
    item = newest(real)
    assert (item["kind"], item["title"], item["on_her_own"], item["undo"]) == ("made", "Learned the packing-list skill", True, {"label": "Remove"})
    ok(undo(real, item), contract.ACTIVITY)
    assert "packing-list" not in [skill.name for skill in state(real).skills.all()]

    tool(real, "save_skill", name="trip-notes", description="Trip notes", instructions="Write the trip notes.")
    tool(real, "save_skill", name="trip-notes", description="Trip notes", instructions="Write the trip notes, with dates.")
    changed = newest(real)
    assert (changed["kind"], changed["undo"]) == ("changed", {"label": "Undo"})
    ok(undo(real, changed), contract.ACTIVITY)
    assert state(real).skills.get("trip-notes").instructions == "Write the trip notes."


def test_a_fact_June_remembers_is_forgotten_by_undo(real):
    tool(real, "remember", about="Sam", kind="person", fact="Likes oat milk")
    item = newest(real)
    assert (item["kind"], item["title"], item["detail"], item["on_her_own"], item["undo"]) == (
        "remembered",
        "Remembered: Likes oat milk",
        "On the page for Sam",
        True,
        {"label": "Forget"},
    )
    page = state(real).mine.store.find("Sam")
    assert [fact.text for fact in page.facts] == ["Likes oat milk"]
    ok(undo(real, item), contract.ACTIVITY)
    page = state(real).mine.store.find("Sam")
    assert page.facts == [] and not any("oat milk" in past.text for past in page.history)
    # It's gone, so a second try with the item's undo (already undone) is the same item.
    assert ok(undo(real, item), contract.ACTIVITY)["undone_at"]


def test_a_fact_you_edited_cannot_be_forgotten_again(real):
    tool(real, "remember", about="Sam", kind="person", fact="Likes oat milk")
    item = newest(real)
    page = state(real).mine.store.find("Sam")
    state(real).mine.store.remove_fact(page.id, page.facts[0].id)  # gone already
    fails(undo(real, item), 409, "conflict")


def test_a_finished_proposal_is_recorded_without_undo(real):
    proposal = Proposal(id="prop_mail", kind="email", title="Send your email to Anna", summary="Hi", details=[], revision=1, can_undo=False, status="waiting")
    state(real).proposals.add(proposal, outcome="Sent")
    ok(real.post("/v1/proposals/prop_mail", json={"decision": "approve", "revision": 1}), contract.PROPOSAL)
    until(lambda: items(real)["items"])
    item = newest(real)
    assert (item["kind"], item["title"], item["detail"], item["on_her_own"]) == ("sent", "Send your email to Anna", "Sent", False)
    assert "undo" not in item
    fails(undo(real, item), 409, "conflict")


@pytest.mark.parametrize(
    "kind, id_, expected",
    [("order", "prop_o", "bought"), ("payment", "prop_p", "bought"), ("message", "prop_m", "sent"), ("calendar", "prop_c", "scheduled"), ("other", "prop_cmd_1_ab", "ran"), ("other", "prop_x", "other")],
)
def test_proposals_are_kinds_of_things_done(real, kind, id_, expected):
    state(real).proposals.add(Proposal(id=id_, kind=kind, title="Do it", summary="s", details=[], revision=1, can_undo=False, status="waiting"))
    real.post(f"/v1/proposals/{id_}", json={"decision": "approve", "revision": 1})
    until(lambda: items(real)["items"])
    assert newest(real)["kind"] == expected


def test_a_denied_or_failed_proposal_is_not_something_June_did(real):
    async def breaks():
        raise RuntimeError("nope")

    state(real).proposals.add(Proposal(id="prop_no", kind="other", title="No", summary="s", details=[], revision=1, can_undo=False, status="waiting"))
    state(real).proposals.add(Proposal(id="prop_bad", kind="other", title="Bad", summary="s", details=[], revision=1, can_undo=False, status="waiting"), action=breaks)
    real.post("/v1/proposals/prop_no", json={"decision": "deny", "revision": 1})
    real.post("/v1/proposals/prop_bad", json={"decision": "approve", "revision": 1})
    until(lambda: state(real).proposals.get("prop_bad").status == "failed")
    assert items(real) == {"items": []}


def test_other_parts_of_june_record_with_an_undo_of_their_own(real, now):
    """What apps, connectors and the scheduler do: record(), and say how to take it back."""
    log = state(real).activity
    cancelled = []
    log.on_undo("schedule.cancel", lambda args: cancelled.append(args["id"]))
    log.record("scheduled", "Reminder: call the dentist", undo=Undo("schedule.cancel", "Cancel", {"id": "rem_1"}))
    log.record("scheduled", "Report every Monday", undo=Undo("schedule.cancel", "Cancel", {"id": "rem_2"}, until=now["now"] + dt.timedelta(hours=1)))
    log.record("sent", "Sent the report")
    log.record("made", "Made the Budget app", undo=Undo("not.registered", "Remove"))
    assert [item.get("undo") for item in items(real)["items"]] == [None, None, {"label": "Cancel", "until": (now["now"] + dt.timedelta(hours=1)).isoformat()}, {"label": "Cancel"}]
    ok(undo(real, items(real)["items"][3]), contract.ACTIVITY)
    assert cancelled == ["rem_1"]
    # An undo that has a time limit stops once it has passed.
    limited = items(real)["items"][2]
    now["now"] = now["now"] + dt.timedelta(hours=2)
    assert "undo" not in items(real)["items"][2]
    fails(undo(real, limited), 409, "conflict")
    assert cancelled == ["rem_1"]


def test_an_undo_that_fails_leaves_the_item_as_it_was(real):
    log = state(real).activity

    def breaks(args):
        raise OSError("disk full: secret path /private/place")

    log.on_undo("breaks", breaks)
    log.record("made", "A thing", undo=Undo("breaks"))
    item = newest(real)
    body = fails(undo(real, item), 409, "conflict")
    assert "secret" not in body["error"]["message"]
    assert newest(real)["undo"] == {"label": "Undo"}


def test_an_unknown_item_is_404(real):
    fails(real.post("/v1/activity/atv_nope/undo", json={}), 404, "not_found")


def test_undo_takes_an_empty_body_too(real):
    state(real).activity.on_undo("fine", lambda args: None)
    state(real).activity.record("made", "A thing", undo=Undo("fine"))
    assert real.post(f"/v1/activity/{newest(real)['id']}/undo").status_code == 200


# --- the sample server -----------------------------------------------------------------------------------------------------


def test_the_sample_server_shows_a_few_invented_items(client):
    shown = ok(client.get("/v1/activity"), contract.ACTIVITY_PAGE)["items"]
    assert 5 <= len(shown) <= 10
    assert {"made", "remembered", "sent", "bought"} <= {item["kind"] for item in shown}
    assert all("undo" not in item for item in shown if item["kind"] in ("sent", "bought"))
    removable = next(item for item in shown if item["kind"] == "made")
    assert removable["undo"]["label"] == "Remove"
    undone = ok(undo(client, removable), contract.ACTIVITY)
    assert undone["undone_at"]
    fails(undo(client, next(item for item in shown if item["kind"] == "sent")), 409, "conflict")


# --- the evening recap ---------------------------------------------------------------------------------------------------------


def recap_cards(client):
    return [card for card in client.get("/v1/today").json()["cards"] if card["tag"] == "What June did"]


def test_the_recap_card_comes_in_the_evening_if_June_did_something_on_her_own(real, now):
    log = state(real).activity
    now["now"] = at(8)
    log.record("filed", "Filed 12 emails", on_her_own=True, count=12, noun="email")
    log.record("made", "Made the Budget app", on_her_own=True, noun="app")
    log.record("remembered", "Remembered: Sam likes oat milk", on_her_own=True)
    log.record("sent", "Sent your reply", on_her_own=False)  # you approved it: not on her own
    now["now"] = at(19, 59)
    assert recap_cards(real) == []
    now["now"] = at(20, 0)
    (card,) = recap_cards(real)
    assert card["title"] == "Today I filed 12 emails, made 1 app and remembered 1 thing"
    assert card["actions"] == [{"id": "act_activity", "label": "See", "kind": "link", "target": "june://activity"}]
    assert card["id"].startswith("card_") and card["kind"] == "other"
    # Never what the items were about: only kinds and counts.
    assert "Sam" not in card["title"] and "Budget" not in card["title"]
    # Tomorrow evening there is nothing from today.
    now["now"] = at(20, 30, day=3)
    assert recap_cards(real) == []


def test_there_is_no_recap_when_June_did_nothing_on_her_own(real, now):
    state(real).activity.record("sent", "Sent your reply", on_her_own=False)
    now["now"] = at(21)
    assert recap_cards(real) == []
    assert state(real).activity.recap(now["now"].date()) is None


def test_a_recap_with_many_kinds_says_the_main_ones_and_that_there_is_more(real, now):
    log = state(real).activity
    for kind, count in (("filed", 5), ("made", 4), ("changed", 3), ("ran", 2), ("other", 1)):
        log.record(kind, "x", on_her_own=True, count=count)
    assert log.recap(now["now"].date()) == "Today I filed 5 items, made 4 things and changed 3 things and more"


@pytest.fixture
def pushing(real_settings, tmp_path, key, now, monkeypatch):  # noqa: F811
    fake = FakeApns().start()
    monkeypatch.setitem(push.APNS_HOSTS, "development", fake.url)
    monkeypatch.setattr(push, "SWEEP_SECONDS", 3600.0)
    settings = dataclasses.replace(
        real_settings, push=PushSettings(key_file=str(key[1]), key_id=KEY_ID, team_id=TEAM_ID, bundle_id=BUNDLE)
    )
    client = start(settings)
    assert client.put("/v1/devices/push", json={"token": TOKEN, "environment": "development"}).status_code == 204
    yield client, fake
    client.__exit__(None, None, None)
    fake.stop()


def test_the_recap_is_pushed_once_in_the_evening_and_says_only_counts(pushing, now):
    client, fake = pushing
    log = state(client).activity
    now["now"] = at(9)
    log.record("remembered", "Remembered: the code for the Moonshot lab is 4471", on_her_own=True)
    log.record("filed", "Filed 12 emails", on_her_own=True, count=12, noun="email")
    now["now"] = at(19, 0)
    sweep(client)
    assert fake.pushes == []
    now["now"] = at(20, 5)
    sweep(client)
    sweep(client)
    assert len(fake.pushes) == 1
    body = fake.pushes[0].body
    assert body["aps"]["alert"] == {"title": "What June did today", "body": "Today I filed 12 emails and remembered 1 thing"}
    assert (body["aps"]["thread-id"], body["june"]["link"], body["aps"]["category"]) == ("recap", "june://activity", push.CATEGORY_INFO)
    assert b"Moonshot" not in fake.pushes[0].raw and b"4471" not in fake.pushes[0].raw


def test_no_recap_push_when_the_kind_is_off_or_nothing_was_done_on_her_own(pushing, now):
    client, fake = pushing
    now["now"] = at(20, 30)
    sweep(client)  # nothing was done
    state(client).activity.record("sent", "Sent your reply", on_her_own=False)
    sweep(client)
    assert fake.pushes == []
    state(client).activity.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    client.patch("/v1/notifications", json={"kinds": {"recap": False}})
    sweep(client)
    assert fake.pushes == []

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


def tool(client, tool_name, /, asked="what they asked", turn=None, **args):
    """June uses one of her tools in a chat turn (``asked`` is what they said; a Desk task passes its own ``turn``)."""
    call = {"function": {"name": tool_name, "arguments": json.dumps(args)}}
    return run(client, state(client)._use_tool, call, asked, None, turn)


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
    assert [a["id"] for a in card["actions"]] == ["act_activity", "act_keep", "act_not_now"] and card["actions"][0]["target"] == "june://activity"
    assert card["stream"] == {"from": "recap", "priority": "normal", "checked": True}  # in the stream: it rests on the day's items
    assert [s["kind"] for s in card["sources"]] and all(s["id"].startswith("atv_") for s in card["sources"])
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
    client.patch("/v1/notifications", json={"private": False})  # these tests are about the words a push has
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


# --- Devin's review: Undo only while it is safe, and exactly -------------------------------------------------------------------


def workspace(settings, name):
    return settings.server.data_dir / "workspace" / name


def test_undo_of_a_skill_is_refused_once_a_later_edit_built_on_it(real):
    tool(real, "save_skill", name="trip-notes", description="Trip notes", instructions="Write the trip notes.")
    first = newest(real)
    tool(real, "save_skill", name="trip-notes", description="Trip notes", instructions="Write the trip notes, with dates.")
    second = newest(real)
    # Removing the first change now would throw the later edit away with it.
    fails(undo(real, first), 409, "conflict")
    assert state(real).skills.get("trip-notes").instructions == "Write the trip notes, with dates."
    assert "undone_at" not in items(real)["items"][1] and items(real)["items"][1]["undo"] == {"label": "Remove"}
    ok(undo(real, second), contract.ACTIVITY)
    assert state(real).skills.get("trip-notes").instructions == "Write the trip notes."
    # Back to what the first change wrote: now it can go.
    ok(undo(real, first), contract.ACTIVITY)
    assert state(real).skills.get("trip-notes") is None


def test_saving_the_same_skill_again_changes_nothing_and_has_no_undo(real):
    tool(real, "save_skill", name="trip-notes", description="Trip notes", instructions="Write the trip notes.")
    tool(real, "save_skill", name="trip-notes", description="Trip  notes", instructions="Write the trip notes.\n")  # the same, once tidied
    assert [(item["kind"], item["title"]) for item in items(real)["items"]] == [("made", "Learned the trip-notes skill")]
    # And Learned doesn't gain an entry whose Undo would reverse the real one.
    assert len([change for night in real.get("/v1/learned/nights").json() for change in night["changes"]]) == 1


def test_forgetting_a_fact_keeps_the_older_history_with_the_same_words(real):
    tool(real, "remember", about="Sam", kind="person", fact="Likes oat milk")
    page = state(real).mine.store.find("Sam")
    state(real).mine.store.remove_fact(page.id, page.facts[0].id)  # an older "no longer true" with the same words
    tool(real, "remember", about="Sam", kind="person", fact="Likes oat milk")
    before = [past.text for past in state(real).mine.store.find("Sam").history]
    assert before == ["Likes oat milk"]
    ok(undo(real, newest(real)), contract.ACTIVITY)
    page = state(real).mine.store.find("Sam")
    assert page.facts == [] and [past.text for past in page.history] == before


def test_a_line_separator_in_an_item_does_not_split_it_on_load(tmp_path):
    import asyncio

    separators = ("\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c", "\r")
    path = tmp_path / "activity.jsonl"
    log = ActivityLog(path)
    log.on_undo("fine", lambda args: None)
    for separator in separators:
        # The old words of a file that June changed are kept in the undo, and they can hold any of these.
        log.record("changed", "Changed notes.txt", undo=Undo("fine", args={"before": f"line one{separator}line two"}))
    assert len(path.read_text().split("\n")) == len(separators) + 1  # one line each, and the end of the last
    again = ActivityLog(path)
    given = []
    again.on_undo("fine", lambda args: given.append(args["before"]))
    shown = again.page().items
    assert len(shown) == len(separators) and all(item.undo is not None for item in shown)
    for item in shown:
        asyncio.run(again.undo(item.id))
    assert sorted(given) == sorted(f"line one{separator}line two" for separator in separators)


def test_a_new_log_is_private_from_its_first_byte(tmp_path):
    old = os.umask(0)  # the loosest umask there is
    try:
        path = tmp_path / "data" / "activity.jsonl"
        ActivityLog(path).record("other", "First")
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    finally:
        os.umask(old)


def test_undo_of_a_file_gives_back_the_exact_bytes_even_with_crlf(real, real_settings):
    path = workspace(real_settings, "windows.txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"one\r\ntwo\r\n")
    tool(real, "write_file", path="windows.txt", content="one\ntwo\nthree\n")
    ok(undo(real, newest(real)), contract.ACTIVITY)
    assert path.read_bytes() == b"one\r\ntwo\r\n"
    # And a file June wrote with CRLF is recognised as untouched.
    tool(real, "write_file", path="made.txt", content="a\r\nb\r\n")
    assert workspace(real_settings, "made.txt").read_bytes() == b"a\r\nb\r\n"
    ok(undo(real, newest(real)), contract.ACTIVITY)
    assert not workspace(real_settings, "made.txt").exists()


def test_undo_of_a_file_does_not_bring_back_what_was_deleted_since(real, real_settings):
    path = workspace(real_settings, "plan.txt")
    tool(real, "write_file", path="plan.txt", content="One")
    tool(real, "write_file", path="plan.txt", content="Two")
    item = newest(real)
    path.unlink()  # you deleted it after June's edit
    fails(undo(real, item), 409, "conflict")
    assert not path.exists()
    assert "undone_at" not in newest(real)


def test_what_the_owner_asked_for_is_not_June_acting_on_her_own(real, now):
    tool(real, "remember", asked="Please remember that Sam likes oat milk", about="Sam", kind="person", fact="Likes oat milk")
    tool(real, "remember", asked="Sam just got here", about="Sam", kind="person", fact="Arrived at noon")
    tool(real, "save_skill", asked="Learn how I plan trips", name="trip-plan", description="Plan a trip", instructions="Plan it by day.")
    tool(real, "save_skill", asked="I'm packing", name="packing", description="Pack", instructions="List by day.")
    # In a Desk task everything is asked for.
    tool(real, "remember", turn={"run": object()}, asked="Tidy up", about="Sam", kind="person", fact="Prefers mornings")
    tool(real, "save_skill", turn={"run": object()}, asked="Tidy up", name="tidy", description="Tidy", instructions="Tidy up.")
    own = [(item["title"], item["on_her_own"]) for item in items(real)["items"]]
    assert own == [
        ("Learned the tidy skill", False),
        ("Remembered: Prefers mornings", False),
        ("Learned the packing skill", True),
        ("Learned the trip-plan skill", False),
        ("Remembered: Arrived at noon", True),
        ("Remembered: Likes oat milk", False),
    ]
    # Only what she did by herself makes an evening recap.
    now["now"] = at(21)
    assert state(real).activity.recap(now["now"].date()) == "Today I remembered 1 thing and made 1 thing"
    assert len(state(real).activity.on_her_own(now["now"].date())) == 2


def test_a_recap_is_not_made_when_everything_was_asked_for(real, now):
    tool(real, "remember", asked="Remember Sam likes oat milk", about="Sam", kind="person", fact="Likes oat milk")
    tool(real, "save_skill", asked="Learn this: weekly review", name="weekly-review", description="Weekly review", instructions="Do it on Fridays.")
    now["now"] = at(21)
    assert state(real).activity.recap(now["now"].date()) is None


def test_undo_of_a_skill_with_crlf_lines_works_while_nobody_edited_it(real, real_settings):
    tool(real, "save_skill", name="crlf-notes", description="Trip notes", instructions="Check the dates\r\nList carryovers")
    item = newest(real)
    assert item["undo"] == {"label": "Remove"}
    ok(undo(real, item), contract.ACTIVITY)
    assert state(real).skills.get("crlf-notes") is None
    # Still refused once the file really was edited, even by one byte.
    tool(real, "save_skill", name="crlf-other", description="Other notes", instructions="Line one\r\nLine two")
    item = newest(real)
    path = real_settings.server.data_dir / "skills" / "crlf-other" / "SKILL.md"
    path.write_bytes(path.read_bytes() + b"\n")
    fails(undo(real, item), 409, "conflict")


# --- what the scheduler and the draft tool make (agent tools) ----------------------------------------------------------------


def test_a_reminder_June_sets_is_cancelled_by_undo(real):
    tool(real, "remind_me", text="Call the dentist", when="in 2 hours")
    item = newest(real)
    assert (item["kind"], item["title"], item["on_her_own"], item["undo"]) == ("scheduled", "Set a reminder: Call the dentist", False, {"label": "Cancel"})
    assert [i.title for i in state(real).schedule.items] == ["Call the dentist"]
    ok(undo(real, item), contract.ACTIVITY)
    assert state(real).schedule.items == []
    assert ok(undo(real, item), contract.ACTIVITY)["undone_at"]  # the same again changes nothing


def test_a_task_June_schedules_is_a_scheduled_item_too(real):
    from june_server.schedule import Item

    # The tool needs a model that is ready (tests/test_agent_tools.py makes tasks through it): the item is built the
    # way the tool builds it, and recorded the way the tool records it.
    item = state(real).schedule.add(Item("sch_t1", "task", "Weekly review", at(15, day=3), "weekly", "Review the week", "local"))
    state(real).changes.scheduled(item, "tomorrow at 15:00, weekly")
    shown = newest(real)
    assert (shown["kind"], shown["title"], shown["detail"]) == ("scheduled", "Set a task: Weekly review", "tomorrow at 15:00, weekly")
    ok(undo(real, shown), contract.ACTIVITY)
    assert state(real).schedule.items == []


def test_a_reminder_that_already_went_off_cannot_be_cancelled(real, now):
    tool(real, "remind_me", text="Call the dentist", when="in 2 hours")
    item = newest(real)
    now["now"] = at(15)
    run(real, state(real).schedule.tick, at(15))  # it came due and went off
    assert state(real).schedule.items == []
    fails(undo(real, item), 409, "conflict")


def test_cancelling_what_was_scheduled_is_recorded_and_put_back_by_undo(real):
    tool(real, "remind_me", text="Call the dentist", when="in 2 hours", repeat="daily")
    item_id = state(real).schedule.items[0].id
    tool(real, "scheduled", cancel=item_id)
    gone = newest(real)
    assert (gone["kind"], gone["title"], gone["undo"]) == ("removed", "Cancelled: Call the dentist", {"label": "Put back"})
    assert state(real).schedule.items == []
    ok(undo(real, gone), contract.ACTIVITY)
    (back,) = state(real).schedule.items
    assert (back.id, back.title, back.repeat) == (item_id, "Call the dentist", "daily")


def test_a_draft_June_writes_is_removed_by_undo_unless_it_is_yours_now(real):
    tool(real, "draft", kind="message", to=["Sam"], text="Running late")
    made = newest(real)
    assert (made["kind"], made["title"], made["on_her_own"], made["undo"]) == ("made", "Drafted a message to Sam", False, {"label": "Remove"})
    draft_id = state(real).drafts.all()[0].id
    assert f"card_draft_{draft_id}" in state(real).today.cards
    ok(undo(real, made), contract.ACTIVITY)
    assert state(real).drafts.all() == [] and f"card_draft_{draft_id}" not in state(real).today.cards

    tool(real, "draft", kind="message", to=["Sam"], text="Running late")
    made = newest(real)
    draft_id = state(real).drafts.all()[0].id
    ok(real.patch(f"/v1/drafts/{draft_id}", json={"text": "Running late, sorry"}), contract.DRAFT)  # you edited it
    fails(undo(real, made), 409, "conflict")
    assert [d.text for d in state(real).drafts.all()] == ["Running late, sorry"]


def test_a_change_June_makes_to_a_draft_is_put_back_by_undo(real):
    tool(real, "draft", kind="message", to=["Sam"], text="Running late")
    draft_id = state(real).drafts.all()[0].id
    tool(real, "draft", id=draft_id, text="Running 20 minutes late")
    changed = newest(real)
    assert (changed["kind"], changed["title"], changed["undo"]) == ("changed", "Changed the draft message to Sam", {"label": "Undo"})
    ok(undo(real, changed), contract.ACTIVITY)
    draft = state(real).drafts.get(draft_id)
    assert (draft.text, draft.to) == ("Running late", ["Sam"])
    # Once you changed it yourself since, her change isn't taken back over your words.
    tool(real, "draft", id=draft_id, text="Running 30 minutes late")
    again = newest(real)
    real.patch(f"/v1/drafts/{draft_id}", json={"text": "Running 30 minutes late, sorry"})
    fails(undo(real, again), 409, "conflict")


def test_a_reminder_that_goes_off_is_pushed(pushing, now):
    client, fake = pushing
    tool(client, "remind_me", text="Call the dentist", when="in 2 hours")
    tool(client, "remind_me", text="Pay the rent", when="in 2 hours")  # Money stays home
    now["now"] = at(14, 1)
    run(client, state(client).schedule.tick, at(14, 1))
    until(lambda: len(fake.pushes) >= 2)
    alerts = sorted(push.body["aps"]["alert"]["title"] for push in fake.pushes)
    assert alerts == sorted(["Call the dentist", push.GENERIC_TITLE])
    assert {push.body["aps"]["thread-id"] for push in fake.pushes} == {"reminders"}
    assert not any(b"rent" in push.raw for push in fake.pushes)


# --- Devin's second review ----------------------------------------------------------------------------------------------------


def test_a_reminder_made_from_a_kept_home_fact_is_pushed_without_its_words(pushing, now):
    """The reminder's words may come from a fact whose source stays home: the words alone give that away to no keyword check."""
    from june_server.memory.pagefile import Source

    client, fake = pushing
    store = state(client).mine.store
    page = store.create("person", "Sam")
    store.add_fact(page.id, "Moves into the flat on the 14th", source=Source(kind="message", id="src_m1", title="Text from Sam"))
    other = store.create("person", "Ana")
    store.add_fact(other.id, "Likes the blue mug", source=Source(kind="calendar", id="src_c1", title="Lunch"))
    state(client).mine.index.rebuild(store.pages(), store.head())  # so that a search finds them

    # The pages are in the prompt (a chat turn starts tainted by them, so a reminder is still allowed: it carries the taint).
    june = state(client)
    turn, calm = {}, {}
    june._taint_from_prompt(turn, [], [store.get(page.id)], [], [], "Sam flat")
    june._taint_from_prompt(calm, [], [store.get(other.id)], [], [], "Ana mug")
    tool(client, "remind_me", turn=turn, text="Bring Sam the keys before the 14th", when="in 2 hours")
    tool(client, "remind_me", turn=calm, text="Bring Ana the mug", when="in 2 hours")
    assert sorted(state(client).schedule.items[0].touched) == ["messages"]
    assert sorted(state(client).schedule.items[1].touched) == ["calendar"]
    from june_server.schedule import Item

    # What it was made from is kept with the reminder, so it still holds after a restart.
    assert Item.read(state(client).schedule.items[0].line()).touched == ["messages"]

    now["now"] = at(14, 1)
    run(client, state(client).schedule.tick, at(14, 1))
    until(lambda: len(fake.pushes) >= 2)
    alerts = sorted(push.body["aps"]["alert"]["title"] for push in fake.pushes)
    assert alerts == sorted(["Bring Ana the mug", push.GENERIC_TITLE])  # Messages is kept home by default; a calendar fact isn't
    assert not any(b"keys" in push.raw or b"14th" in push.raw for push in fake.pushes)


def test_what_a_reminder_was_made_from_follows_the_settings_of_the_day_it_goes_off(pushing, now):
    from june_server.memory.pagefile import Source

    client, fake = pushing
    store = state(client).mine.store
    page = store.create("person", "Sam")
    store.add_fact(page.id, "Moves into the flat on the 14th", source=Source(kind="mail", id="src_m2", title="Mail from Sam"))
    state(client).mine.index.rebuild(store.pages(), store.head())
    turn = {}
    state(client)._taint_from_prompt(turn, [], [store.get(page.id)], [], [], "Sam flat")  # in the prompt, as a chat turn has it
    tool(client, "remind_me", turn=turn, text="Bring Sam the keys", when="in 2 hours")
    state(client).privacy.settings.never_send = ["mail"]  # tightened after it was set
    now["now"] = at(14, 1)
    run(client, state(client).schedule.tick, at(14, 1))
    until(lambda: len(fake.pushes) == 1)
    assert fake.pushes[0].body["aps"]["alert"] == {"title": push.GENERIC_TITLE}


def test_undoing_a_change_to_a_draft_puts_its_old_words_on_todays_card_too(real):
    tool(real, "draft", kind="message", to=["Sam"], text="Running late")
    draft_id = state(real).drafts.all()[0].id
    tool(real, "draft", id=draft_id, to=["Sam", "Ana"], text="Running 20 minutes late")
    card = state(real).today.cards[f"card_draft_{draft_id}"]
    assert card.title == "Draft message to Sam, Ana" and "20 minutes" in card.body
    ok(undo(real, newest(real)), contract.ACTIVITY)
    card = state(real).today.cards[f"card_draft_{draft_id}"]
    assert card.title == "Draft message to Sam" and card.body == "Running late"
    shown = [c for c in real.get("/v1/today").json()["cards"] if c["id"] == f"card_draft_{draft_id}"]
    assert [(c["title"], c["body"]) for c in shown] == [("Draft message to Sam", "Running late")]


def test_putting_back_a_cancelled_repeat_goes_on_from_its_next_time_not_the_one_that_went_by(real, now):
    tool(real, "remind_me", text="Stretch", when="in 1 hour", repeat="daily")
    item_id = state(real).schedule.items[0].id
    tool(real, "scheduled", cancel=item_id)
    gone = newest(real)
    now["now"] = at(13, 15)  # the cancelled time (13:00) went by
    ok(undo(real, gone), contract.ACTIVITY)
    (back,) = state(real).schedule.items
    assert back.id == item_id and back.at == at(13, 0, day=3)  # tomorrow at the same clock on the wall
    assert run(real, state(real).schedule.tick, at(13, 16)) == []  # and it doesn't go off now
    assert not [m for m in state(real).messages if "missed" in m.text]
    # A reminder for once, whose time went by, can't be put back.
    tool(real, "remind_me", text="Call the dentist", when="in 1 hour")
    once = [i for i in state(real).schedule.items if i.repeat == ""][0]
    tool(real, "scheduled", cancel=once.id)
    cancelled = newest(real)
    now["now"] = at(15)
    fails(undo(real, cancelled), 409, "conflict")


def test_only_the_facts_the_model_saw_decide_what_a_reminder_was_made_from(pushing):
    """A page shows a few of its facts: a private one it left out is not what the reminder was made from."""
    from june_server.memory.pagefile import Source

    client, fake = pushing
    store = state(client).mine.store
    page = store.create("person", "Sam")
    store.add_fact(page.id, "Moves into the flat on the 14th", source=Source(kind="message", id="src_old", title="Text from Sam"))
    for n in range(8):  # newer facts of his own, so the text from Sam is not among the few shown
        store.add_fact(page.id, f"Likes the colour number {n}", source=Source(kind="chat", id=f"src_chat{n}", title="Told June"))
    state(client).mine.index.rebuild(store.pages(), store.head())
    turn = {}
    tool(client, "search_memory", turn=turn, query="colour")
    assert "messages" not in turn["touched"]


# --- Devin's third review: the gate, Face ID and Desk approvals ----------------------------------------------------------------


def test_the_old_words_of_a_file_are_looked_at_when_it_is_written_not_when_it_was_asked(real, real_settings):
    """A write that waits for an approval is written later: the owner may have changed the file meanwhile."""
    import asyncio

    from june_server import gate as hands

    path = workspace(real_settings, "notes.txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("draft")
    seen = {}
    hand = hands.write_file(state(real).commands.workspace, "notes.txt", "June's replacement", first=lambda: seen.update(before=state(real).changes.file_before("notes.txt")))
    path.write_text("revised draft")  # you saved it while the approval was waiting
    assert seen == {}
    run(real, hand._go)  # approved: it is written now
    assert seen["before"] == (True, "revised draft")
    state(real).changes.file_written("notes.txt", seen["before"], "June's replacement")
    ok(undo(real, newest(real)), contract.ACTIVITY)
    assert path.read_text() == "revised draft"  # not "draft"
    # And a file you made while it waited is not deleted by Undo: it was there.
    fresh = workspace(real_settings, "later.txt")
    seen = {}
    hand = hands.write_file(state(real).commands.workspace, "later.txt", "June's text", first=lambda: seen.update(before=state(real).changes.file_before("later.txt")))
    fresh.write_text("yours")
    run(real, hand._go)
    state(real).changes.file_written("later.txt", seen["before"], "June's text")
    ok(undo(real, newest(real)), contract.ACTIVITY)
    assert fresh.read_text() == "yours"


def test_a_skill_saved_again_before_an_approval_runs_gets_no_undo_of_its_own(real):
    """``SkillStore.save_noting`` says under its lock whether the save changed anything."""
    store = state(real).skills
    _, new, _, changed = store.save_noting("trip-notes", "Trip notes", "Version A.")
    assert (new, changed) == (True, True)
    _, new, commit, changed = store.save_noting("trip-notes", "Trip notes", "Version A.")
    assert (new, changed) == (False, False)  # the same words: nothing was written
    # A asks for B and waits; you save B yourself; the approved save of B changes nothing and has no Undo.
    store.save_noting("trip-notes", "Trip notes", "Version B.")
    state(real)._skill_kept(*store.save_noting("trip-notes", "Trip notes", "Version B.")[:3], False, False, False)
    assert items(real) == {"items": []}
    # The reverse: you changed it meanwhile, and the approved save of the old words is a real change that is recorded.
    skill, new, commit, changed = store.save_noting("trip-notes", "Trip notes", "Version A.")
    state(real)._skill_kept(skill, new, commit, changed, False, False)
    assert [(i["kind"], i["title"]) for i in items(real)["items"]] == [("changed", "Changed the trip-notes skill")]


def push_notifier(client):
    return state(client).notifier


def test_a_desk_approval_is_one_alert_with_fixed_words_and_only_the_task_says_it_finished(pushing, now):
    client, fake = pushing

    async def work(task):
        data = {"id": f"apr_{task.task.id.removeprefix('task_')}_1", "title": "Read the Moonshot balance sheet", "command": "cat balance.txt", "explain": "Count the 4,000 in the Moonshot file"}
        state(client)._desk_proposal(task, data)  # the approval is a proposal too, and its id goes on the same event
        await task.ask(data)  # and the task waits, needing you
        task.emit("status", {"status": "done"})

    async def make():
        return state(client).tasks.create_real("Check the files", "agent", "model", work)

    task = run(client, make)
    waiting_id = f"prop_apr_{task.id.removeprefix('task_')}_1"
    until(lambda: any(p.id == waiting_id for p in state(client).proposals.all("waiting")))
    sweep(client)
    sweep(client)
    # One alert for the step, not one for the proposal and one for the task, and none of the model's own words.
    assert [p.body["aps"]["alert"] for p in fake.pushes] == [{"title": push.GENERIC_TITLE}]
    assert not any(b"Moonshot" in p.raw or b"4,000" in p.raw or b"balance" in p.raw for p in fake.pushes)
    assert fake.pushes[0].body["aps"]["category"] == push.CATEGORY_OPEN  # a command is signed with Face ID: opens the app
    # Approving only lets the task go on. The one "finished" push is the task's own, when it is done.
    revision = state(client).proposals.get(waiting_id).revision
    ok(client.post(f"/v1/proposals/{waiting_id}", json={"decision": "approve", "revision": revision}), contract.PROPOSAL)
    until(lambda: len(fake.pushes) == 2)
    sweep(client)
    assert [(p.body["aps"]["thread-id"], p.body["aps"]["alert"]) for p in fake.pushes[1:]] == [("done", {"title": "Done", "body": "June finished a task"})]
    assert len(fake.pushes) == 2
    # And What June Did has the task, not the approval.
    until(lambda: items(client)["items"])
    assert [i["title"] for i in items(client)["items"]] == ["Finished the task Check the files"]
    assert task.id


def test_a_command_with_no_cost_still_opens_the_app_when_it_must_be_signed(pushing):
    client, fake = pushing
    proposal = Proposal(id="prop_x", kind="other", title="Look at the disk", summary="Check the free space", details=[], revision=1, can_undo=False, status="waiting")
    note = push_notifier(client).waiting_note(proposal)
    assert note.category == push.CATEGORY_APPROVE  # nothing to sign beyond a tap
    proposal.tier = "auth"
    assert push_notifier(client).waiting_note(proposal).category == push.CATEGORY_OPEN


def test_a_reminder_that_comes_due_while_june_is_paused_is_pushed_when_she_goes_on(pushing, now):
    client, fake = pushing
    tool(client, "remind_me", text="Call the dentist", when="in 2 hours")
    notifier = state(client).notifier
    gate = state(client).gate
    gate.pause() if hasattr(gate, "pause") else None
    now["now"] = at(14, 1)
    held_before = len(fake.pushes)
    # The gate holds the push (paused): the reminder is kept, not lost.
    real_act = gate.act
    refuse = {"on": True}

    async def act(*args, **more):
        if refuse["on"]:
            from june_server.gate import Acted

            return Acted(decision=None, ran=False)
        return await real_act(*args, **more)

    gate.act = act
    run(client, state(client).schedule.tick, at(14, 1))
    until(lambda: any(k.startswith("card_reminder_") for k in notifier._parked))
    assert len(fake.pushes) == held_before
    refuse["on"] = False  # she goes on
    sweep(client)
    until(lambda: len(fake.pushes) == held_before + 1)
    assert fake.pushes[-1].body["aps"]["alert"]["title"] == "Call the dentist"
    sweep(client)
    assert len(fake.pushes) == held_before + 1  # once
    assert notifier._parked == {}


def test_a_held_reminder_is_checked_again_against_the_settings_of_the_moment_it_is_sent(pushing, now):
    from june_server.push import Note

    client, fake = pushing
    notifier = state(client).notifier
    note = Note(kind="reminders", key="r_held", title="Bring Sam the keys", body="Reminder", categories=("task", "messages"))
    assert not note.private
    run(client, notifier.process, note)
    until(lambda: len(fake.pushes) == 1)
    assert fake.pushes[0].body["aps"]["alert"] == {"title": push.GENERIC_TITLE}  # Messages is kept home by default
    state(client).privacy.settings.never_send = []
    run(client, notifier.process, Note(kind="reminders", key="r_other", title="Bring Ana the mug", body="Reminder", categories=("task", "messages")))
    until(lambda: len(fake.pushes) == 2)
    assert fake.pushes[1].body["aps"]["alert"]["title"] == "Bring Ana the mug"


def test_a_page_with_a_summary_counts_for_every_fact_it_could_have_been_made_from(real):
    from june_server.memory.pagefile import Source

    store = state(real).mine.store
    notifier = state(real).notifier

    def with_facts(name, summary):
        page = store.create("person", name, summary=summary)
        # An old fact from Messages, then more recent ones than a prompt shows for a page.
        store.add_fact(page.id, "Told me the move date by text", date=dt.date(2025, 1, 1), source=Source(kind="message", id=f"src_{name}", title="Text"))
        for number in range(7):
            store.add_fact(page.id, f"Likes thing {number}", date=dt.date(2026, 6, 1 + number), source=Source(kind="calendar", id=f"src_{name}{number}", title="Lunch"))
        return store.find(name)

    ana, sam = with_facts("Ana", ""), with_facts("Sam", "Sam moves into the flat soon.")
    # No summary: the prompt shows only the six newest facts, so the old Messages fact was never in it.
    assert notifier.categories_of([ana], ["moved"]) == {"calendar"}
    # A summary is shown whole and may have been written from any fact: the Messages one counts.
    assert notifier.categories_of([sam], ["moved"]) == {"calendar", "messages"}


def test_an_item_shows_no_undo_when_what_it_changed_has_changed_since(real):
    """``available`` is how a part of June says an Undo no longer fits (a sign-in that was replaced)."""
    log = state(real).activity
    still = {"yes": True}
    log.on_undo("thing.remove", lambda args: None, available=lambda args: still["yes"] and args["id"] == "a")
    first = log.record("made", "Made a", undo=Undo("thing.remove", "Remove", {"id": "a"}))
    second = log.record("made", "Made b", undo=Undo("thing.remove", "Remove", {"id": "b"}))
    shown = {item["id"]: item.get("undo") for item in items(real)["items"]}
    assert shown[first] is not None and shown[second] is None  # b is not available: no button
    still["yes"] = False
    assert all(item.get("undo") is None for item in items(real)["items"])  # and a is not any more
    fails(undo(real, {"id": first}), 409, "conflict")  # a stale tap does nothing

    def broken(args):
        raise RuntimeError("can't tell")

    log.on_undo("thing.remove", lambda args: None, available=broken)
    assert items(real)["items"][0].get("undo") is None  # when it can't be told, there is no Undo

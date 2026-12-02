"""Reminders on the phone (contract 0.9, "On the phone"): the task queue, add_to_reminders, Done on a card.

Every sample here is invented. The phone is the test client: it asks for tasks and reports what it did.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import sys
import types

import pytest

import contract
from conftest import PAIR_CODE
from helpers import fails, ok, until
from inbox_rig import rig  # noqa: F401 (fixture)
from june_server import clock
from june_server.config import GpuSettings
from june_server.models import Proposal
from test_agent_tools import call, line_of, use, june
from test_claude import claude_settings, on_claude  # noqa: F401 (fixtures)
from fake_anthropic import fake_claude  # noqa: F401 (fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, local, real, real_settings, send_items, start  # noqa: F401 (fixtures)

NOW = dt.datetime(2026, 12, 1, 9, 0).astimezone()
GROCERIES = {"items": [{"title": "Milk", "list": "Groceries"}, {"title": "Eggs", "list": "Groceries"}, {"title": "Bread", "list": "Groceries"}]}


def with_reminders(client, *items):
    """Reminders connected and sent from this phone: the one June asks."""
    send_items(client, "reminders", *items)
    return client.app.state.june


def my_key(client):
    return client.app.state.devices.key_of(client.headers["Authorization"].removeprefix("Bearer "))


def tasks(client, **headers):
    return ok(client.get("/v1/phone/tasks", headers=headers or None), [contract.PHONE_TASK])


def report(client, task_id, status="done", **more):
    response = client.post(f"/v1/phone/tasks/{task_id}", json={"status": status, **more})
    assert response.status_code == 204, response.text


def due_card(client):
    cards = [c for c in client.get("/v1/today").json()["cards"] if c["kind"] == "reminder" and c.get("actions")]
    assert len(cards) == 1, cards
    return cards[0]


@pytest.fixture
def phone(real):
    """A real server with Reminders connected from this phone, and one reminder due today."""
    with_reminders(real, {"id": "r1", "kind": "reminder", "at": local(8), "title": "Pay rent", "data": {"due": True}})
    return real


# --- the queue ------------------------------------------------------------------------------------------------------


def test_the_app_asks_for_its_tasks_and_reports_each_one_once(phone):
    state = june(phone)
    assert tasks(phone) == []
    said = use(phone, state, "add_to_reminders", **GROCERIES)
    assert said.startswith("Asked their phone to add 3 to the Reminders app")
    waiting = tasks(phone)
    assert [(t["kind"], t["reminder"]["title"], t["reminder"]["list"]) for t in waiting] == [
        ("reminder_add", "Milk", "Groceries"), ("reminder_add", "Eggs", "Groceries"), ("reminder_add", "Bread", "Groceries")
    ]  # oldest first
    report(phone, waiting[0]["id"], external_id="x-milk")
    report(phone, waiting[0]["id"], "failed", error="late")  # said twice: nothing changes
    assert [t["reminder"]["title"] for t in tasks(phone)] == ["Eggs", "Bread"]
    assert state.phone.added("x-milk") and not state.phone.added("x-eggs")
    report(phone, waiting[1]["id"], "failed", error="No access to Reminders")
    assert [t["reminder"]["title"] for t in tasks(phone)] == ["Bread"]
    fails(phone.post("/v1/phone/tasks/ptk_nope", json={"status": "done"}), 404, "not_found")
    assert phone.post(f"/v1/phone/tasks/{waiting[2]['id']}", json={"status": "maybe"}).status_code == 422


def test_a_task_belongs_to_one_device_and_only_one_with_reminders_on(phone):
    state = june(phone)
    other = phone.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Second phone"}).json()["token"]
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    assert [t["reminder"]["title"] for t in tasks(phone)] == ["Milk"]
    assert tasks(phone, Authorization=f"Bearer {other}") == []  # it never sent Reminders: nothing is asked of it
    task_id = tasks(phone)[0]["id"]
    fails(phone.post(f"/v1/phone/tasks/{task_id}", json={"status": "done"}, headers={"Authorization": f"Bearer {other}"}), 404, "not_found")
    # The second phone sends Reminders: it is the one that gets the tasks from now on.
    phone.post("/v1/ingest", json={"source": "reminders", "items": []}, headers={"Authorization": f"Bearer {other}"})
    use(phone, state, "add_to_reminders", items=[{"title": "Eggs"}])
    assert [t["reminder"]["title"] for t in tasks(phone, Authorization=f"Bearer {other}")] == ["Eggs"]
    assert [t["reminder"]["title"] for t in tasks(phone)] == []  # the first one's task isn't asked of it any more either


def test_nothing_is_asked_without_reminders_connected_and_disconnecting_clears_what_waits(real):
    state = june(real)
    assert use(real, state, "add_to_reminders", **GROCERIES).startswith("Reminders isn't connected on their phone yet")
    assert tasks(real) == []
    with_reminders(real)
    use(real, state, "add_to_reminders", items=[{"title": "Milk"}])
    assert len(tasks(real)) == 1
    assert real.delete("/v1/sources/reminders").status_code == 204
    assert tasks(real) == []
    assert use(real, state, "add_to_reminders", items=[{"title": "Eggs"}]).startswith("Reminders isn't connected")


def test_a_task_nobody_picks_up_in_a_week_fails_and_says_so(phone, monkeypatch):
    state = june(phone)
    failed = []
    state.phone.on_failed = failed.append
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    state.phone.sweep(NOW + dt.timedelta(days=6, hours=23))
    assert len(tasks(phone)) == 1 and failed == []
    state.phone.sweep(NOW + dt.timedelta(days=7, hours=1))
    assert tasks(phone) == [] and [(f["kind"], f["status"], f["error"]) for f in failed] == [("reminder_add", "failed", "The phone didn't pick this up in 7 days.")]
    state.phone.sweep(NOW + dt.timedelta(days=15))  # and what finished a week ago is forgotten
    assert state.phone._tasks == []


def test_the_phone_is_woken_when_a_task_is_queued_and_a_push_that_fails_changes_nothing(phone):
    state = june(phone)
    woken = []
    state.phone.on_queued = woken.append
    use(phone, state, "add_to_reminders", **GROCERIES)
    assert woken == [my_key(phone)] * 3  # the hook the silent push {"june": {"tasks": true}} goes through

    def broken(device):
        raise OSError("no push")

    state.phone.on_queued = broken
    assert use(phone, state, "add_to_reminders", items=[{"title": "Rice"}]).startswith("Asked their phone to add 1")
    assert len(tasks(phone)) == 4


def test_tasks_and_what_june_added_survive_a_restart_and_a_bad_entry_is_skipped(real_settings, frozen):
    first = start(real_settings)
    try:
        state = with_reminders(first)
        use(first, state, "add_to_reminders", items=[{"title": "Milk", "list": "Groceries"}])
        report(first, tasks(first)[0]["id"], external_id="x-milk")
        use(first, state, "add_to_reminders", items=[{"title": "Eggs"}])
        token = first.headers["Authorization"]
    finally:
        first.__exit__(None, None, None)
    path = real_settings.server.data_dir / "phone_tasks.json"
    saved = json.loads(path.read_text())
    saved["tasks"] += [{"id": "ptk_bad"}, "junk"]
    path.write_text(json.dumps(saved))
    assert path.stat().st_mode & 0o077 == 0  # the titles of your reminders are private
    again = start(real_settings)
    again.headers["Authorization"] = token  # the app keeps its token across a restart
    try:
        assert [t["reminder"]["title"] for t in tasks(again)] == ["Eggs"]
        assert again.app.state.june.phone.added("x-milk")
    finally:
        again.__exit__(None, None, None)


# --- add_to_reminders ---------------------------------------------------------------------------------------------------


def test_a_batch_in_one_call_with_a_list_a_due_notes_and_a_priority(phone):
    state = june(phone)
    said, line, _, proposal = line_of(
        phone, state, "add_to_reminders",
        items=[
            {"title": "Buy milk", "list": "Groceries", "due": "2026-12-03", "priority": "high"},
            {"title": "Call Dana", "due": "2026-12-03 09:30", "notes": "About the lease"},
            "Pick up the parcel",  # a bare title is an item too
            {"title": "Water plants", "due": "tomorrow"},
        ],
    )
    assert proposal is None and line.summary.startswith("added 4 to Reminders: Buy milk")
    found = {t["reminder"]["title"]: t["reminder"] for t in tasks(phone)}
    assert found["Buy milk"] == {"title": "Buy milk", "list": "Groceries", "due": "2026-12-03", "priority": "high"}
    assert found["Call Dana"]["due"].startswith("2026-12-03T09:30:00") and found["Call Dana"]["notes"] == "About the lease" and "list" not in found["Call Dana"]
    assert found["Pick up the parcel"] == {"title": "Pick up the parcel"}
    assert found["Water plants"]["due"] == "2026-12-02"


def test_what_isnt_a_whole_item_is_refused_before_anything_is_asked(phone):
    state = june(phone)
    for args, word in (
        ({}, "Give the items"), ({"items": []}, "Give the items"), ({"items": [{"list": "Groceries"}]}, "needs a title"),
        ({"items": [{"title": "A"}, {"title": "B", "due": "someday"}]}, "couldn't read the due time for B"),
        ({"items": [{"title": "A", "due": "2026-02-30"}]}, "isn't a real day"),
        ({"items": [{"title": "A", "priority": "urgent"}]}, "priority is none, low, medium or high"),
        ({"items": [{"title": f"T{n}"} for n in range(21)]}, "Send up to 20"),
    ):
        assert word in use(phone, state, "add_to_reminders", **args), args
    assert tasks(phone) == []


def test_the_same_add_twice_in_a_row_is_one_add(phone):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk", "list": "Groceries"}])
    use(phone, state, "add_to_reminders", items=[{"title": "Milk", "list": "Groceries"}])
    use(phone, state, "add_to_reminders", items=[{"title": "Milk", "list": "Other"}])
    assert [(t["reminder"]["title"], t["reminder"]["list"]) for t in tasks(phone)] == [("Milk", "Groceries"), ("Milk", "Other")]


def test_after_reading_something_adding_is_a_proposal_not_a_refusal(phone):
    state = june(phone)
    for flag in ("read", "browsed", "fetched"):
        said, line, _, proposal = line_of(phone, state, "add_to_reminders", {flag: True}, **GROCERIES)
        assert isinstance(proposal, Proposal) and proposal.kind == "reminder" and proposal.status == "waiting"
        assert "waits for their OK on the card" in said
        assert [d.value for d in proposal.details] == ["Milk", "Eggs", "Bread"] and {d.label for d in proposal.details} == {"Groceries"}
        assert proposal.title == "Add 3 to your Reminders" and proposal.summary == "Milk, Eggs, Bread"
        assert tasks(phone) == []  # nothing was asked of the phone
        waiting = ok(phone.get(f"/v1/proposals/{proposal.id}"), contract.PROPOSAL)
        assert waiting["kind"] == "reminder"
        denied = phone.post(f"/v1/proposals/{proposal.id}", json={"decision": "deny", "revision": proposal.revision})
        assert denied.status_code == 200 and tasks(phone) == []
    _, _, _, proposal = line_of(phone, state, "add_to_reminders", {"read": True}, items=[{"title": "Milk", "due": "2026-12-03"}])
    approved = phone.post(f"/v1/proposals/{proposal.id}", json={"decision": "approve", "revision": proposal.revision})
    assert approved.status_code == 200
    done = until(lambda: (p := phone.get(f"/v1/proposals/{proposal.id}").json())["status"] in ("done", "failed") and p)
    assert done["status"] == "done"
    assert [(t["kind"], t["reminder"]["title"], t["reminder"]["due"]) for t in tasks(phone)] == [("reminder_add", "Milk", "2026-12-03")]


def test_in_a_desk_task_after_a_read_adding_waits_for_the_approval(phone):
    state = june(phone)
    asked = []

    async def approver(command, why, folder="", explain=None):
        asked.append((command, why))
        return "approve" if len(asked) == 2 else "deny"

    def run(turn):
        return phone.portal.call(state._use_tool, call("add_to_reminders", **GROCERIES), "asked", approver, turn)

    said, *_ = run({"read": True})
    assert said == "They said no. Don't add them." and tasks(phone) == []
    said, *_ = run({"read": True})
    assert said.startswith("Asked their phone to add 3") and len(tasks(phone)) == 3
    assert asked[0][1] == "Add to Reminders" and "Milk" in asked[0][0] and "Groceries" in asked[0][0]


def test_remind_me_stays_junes_own_nudge_and_the_two_tools_say_which_is_which(phone):
    from june_server.brain import TOOLS

    description = {t["function"]["name"]: t["function"]["description"] for t in TOOLS}
    assert "not in their Reminders app" in description["remind_me"] and "add_to_reminders" in description["remind_me"]
    assert "Reminders app on the iPhone" in description["add_to_reminders"] and "remind_me" in description["add_to_reminders"]
    state = june(phone)
    assert use(phone, state, "remind_me", text="Stretch", when="in 1 hour").startswith("Set for")
    assert tasks(phone) == [] and len(state.schedule.items) == 1  # a nudge of June's is no task for the phone


# --- What June Did and its Undo (a hook until that log is on this server) -------------------------------------------------


class Log:
    """What the activity log offers (see push-activity's ``activity.record`` and ``on_undo``)."""

    def __init__(self):
        self.records, self.handlers = [], {}

    def record(self, kind, title, **fields):
        self.records.append((kind, title, fields))

    def on_undo(self, name, handler):
        self.handlers[name] = handler


@pytest.fixture
def activity(phone, monkeypatch):
    undo = types.ModuleType("june_server.activity")

    @dataclasses.dataclass
    class Undo:
        name: str
        label: str
        args: dict

    undo.Undo = Undo
    monkeypatch.setitem(sys.modules, "june_server.activity", undo)
    log = Log()
    june(phone).activity = log
    return log


def test_each_add_is_in_what_june_did_with_an_undo_that_takes_the_reminders_away(phone, activity):
    state = june(phone)
    use(phone, state, "add_to_reminders", **GROCERIES)
    (kind, title, fields), = activity.records
    assert (kind, title) == ("made", "Added 3 reminders to Groceries")
    assert fields["on_her_own"] is False and fields["count"] == 3 and fields["noun"] == "reminder" and "Milk" in fields["detail"]
    assert (fields["undo"].name, fields["undo"].label) == ("reminders.remove", "Remove")
    waiting = tasks(phone)
    report(phone, waiting[0]["id"], external_id="x-milk")  # the phone has added one; two still wait
    handler = activity.handlers["reminders.remove"]
    handler(fields["undo"].args)  # Undo
    assert [(t["kind"], t["reminder"]["title"]) for t in tasks(phone)] == [("reminder_remove", "Milk")]  # the one it added goes
    assert tasks(phone)[0]["reminder"]["external_id"] == "x-milk"  # and what had not been added yet is called off
    with pytest.raises(Exception, match="can't be taken back"):
        handler(fields["undo"].args)  # and once nothing is left to undo it says so


def test_june_takes_away_only_what_she_added(phone):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    report(phone, tasks(phone)[0]["id"], external_id="x-milk")
    assert state.phone.queue("reminder_remove", {"title": "Milk", "external_id": "x-milk"}) is not None
    with pytest.raises(Exception, match="only take away a reminder June added"):
        state.phone.queue("reminder_remove", {"title": "Pay rent", "external_id": "r1"})  # one of yours


def test_a_task_that_failed_is_said_in_what_june_did(phone, activity):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    report(phone, tasks(phone)[0]["id"], "failed", error="Reminders access was turned off")
    kind, title, fields = activity.records[-1]
    assert (kind, title) == ("other", "Couldn't add a reminder in Reminders") and "Reminders access was turned off" in fields["detail"]


# --- Done, in June ---------------------------------------------------------------------------------------------------------


def test_a_due_reminder_is_a_card_with_done_which_ticks_it_off_on_the_phone(phone):
    state = june(phone)
    card = due_card(phone)
    assert (card["title"], card["tag"], card["body"]) == ("Pay rent", "Reminder", "Due today")
    assert card["sources"][0]["kind"] == "task" and card["sources"][0]["id"] == "r1"  # the reminder's own id: its external_id
    assert card["actions"] == [{"id": "act_reminder_done", "label": "Done", "kind": "server", "target": ""}]
    contract.check(card, contract.CARD)
    answered = ok(phone.post(f"/v1/cards/{card['id']}/actions/act_reminder_done"), contract.CARD)
    assert answered["id"] == card["id"] and answered["actions"] == []
    assert [c for c in phone.get("/v1/today").json()["cards"] if c["kind"] == "reminder"] == []  # gone from Today
    assert [(t["kind"], t["reminder"]["title"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_done", "Pay rent", "r1")]
    fails(phone.post(f"/v1/cards/{card['id']}/actions/act_reminder_done"), 404, "not_found")  # the card is gone: nothing twice
    assert len(tasks(phone)) == 1
    assert state.importer.items("reminders")["r1"]["data"]["done"] is True
    # The phone has the last word: its next batch puts the reminder back as it is there.
    send_items(phone, "reminders", {"id": "r1", "kind": "reminder", "at": local(8), "title": "Pay rent", "data": {"due": True, "done": False}})
    assert due_card(phone)["title"] == "Pay rent"


def test_done_needs_a_phone_that_has_reminders_on(phone):
    card = due_card(phone)
    june(phone).phone.forget()
    fails(phone.post(f"/v1/cards/{card['id']}/actions/act_reminder_done"), 409, "conflict")
    assert due_card(phone)["title"] == "Pay rent"  # still there: nothing was ticked
    fails(phone.post("/v1/cards/card_nope/actions/act_reminder_done"), 404, "not_found")


def test_june_completes_a_reminder_of_yours_only_when_you_ask(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "r2", "kind": "reminder", "title": "Buy milk"}, {"id": "r3", "kind": "reminder", "title": "Buy bread"},
               {"id": "r4", "kind": "reminder", "title": "Buy milk powder", "data": {"done": True}})
    assert use(phone, state, "complete_reminder", title="Buy").startswith("More than one matches: ")
    assert use(phone, state, "complete_reminder", title="the dentist").startswith("No open reminder matches")
    assert tasks(phone) == []
    # After something was read in the turn, it waits for them to ask: a message can't tick off your reminders.
    for flag in ("read", "browsed", "fetched"):
        assert use(phone, state, "complete_reminder", {flag: True}, title="Buy milk").startswith("You read something from outside in this turn")
    assert tasks(phone) == []
    said, line, *_ = line_of(phone, state, "complete_reminder", title="buy MILK")
    assert said == "Asked their phone to tick off Buy milk. Tell them in a few words." and line.summary == "ticked off Buy milk"
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_done", "r2")]
    assert use(phone, state, "complete_reminder", title="Buy milk").startswith("No open reminder matches")  # it is done now


# --- a cloud model --------------------------------------------------------------------------------------------------------


def test_claude_can_add_but_cant_see_or_tick_off_reminders_kept_home(on_claude):
    state = june(on_claude)
    send_items(on_claude, "reminders", {"id": "r2", "kind": "reminder", "title": f"Marigold-7731 prescription"})
    turn = {"withheld": state.withheld_for(state.cloud_brain())}
    assert use(on_claude, state, "add_to_reminders", turn, items=[{"title": "Milk"}]).startswith("Asked their phone to add 1")
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["messages", "health", "money", "location", "reminders"]})
    turn = {"withheld": state.withheld_for(state.cloud_brain())}
    said = use(on_claude, state, "complete_reminder", turn, title="prescription")
    assert "Marigold" not in said and "can't see it here" in said and [t["reminder"]["title"] for t in tasks(on_claude)] == ["Milk"]
    assert use(on_claude, state, "complete_reminder", {"withheld": frozenset()}, title="prescription").startswith("Asked their phone to tick off")

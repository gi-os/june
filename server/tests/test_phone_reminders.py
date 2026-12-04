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
from helpers import fails, ok, set_privacy, until
from inbox_rig import rig  # noqa: F401 (fixture)
from june_server import clock
from june_server.config import GpuSettings
from june_server.models import Proposal
from test_agent_tools import call, home, line_of, use, june  # noqa: F401 (home: fixture)
from test_chat import send
from test_claude import add_page, claude_settings, on_claude  # noqa: F401 (fixtures)
from fake_anthropic import fake_claude  # noqa: F401 (fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, local, real, real_settings, send_items, start  # noqa: F401 (fixtures)

NOW = dt.datetime(2026, 12, 1, 9, 0).astimezone()
GROCERIES = {"items": [{"title": "Milk", "list": "Groceries"}, {"title": "Eggs", "list": "Groceries"}, {"title": "Bread", "list": "Groceries"}]}


def with_reminders(client, *items):
    """Reminders connected and sent from this phone, whose app asks for its tasks: the one June asks."""
    send_items(client, "reminders", *items)
    client.get("/v1/phone/tasks")  # an app that does tasks asks for them when it opens
    return client.app.state.june


def pair_second(client):
    """Another paired phone: its headers, and its key."""
    token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Second phone"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}, client.app.state.devices.key_of(token)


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


def test_a_task_stays_with_the_phone_it_was_given_to_and_a_new_phone_only_gets_new_ones(phone):
    state = june(phone)
    second, _ = pair_second(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    assert tasks(phone, **second) == []  # it never sent Reminders: nothing is given to it
    task_id = tasks(phone)[0]["id"]
    fails(phone.post(f"/v1/phone/tasks/{task_id}", json={"status": "done"}, headers=second), 404, "not_found")
    # The second phone sends Reminders and asks for tasks: new adds go to it, and the first keeps what it was given.
    phone.post("/v1/ingest", json={"source": "reminders", "items": []}, headers=second)
    assert tasks(phone, **second) == []
    use(phone, state, "add_to_reminders", items=[{"title": "Eggs"}])
    assert [t["reminder"]["title"] for t in tasks(phone, **second)] == ["Eggs"]
    assert [t["reminder"]["title"] for t in tasks(phone)] == ["Milk"]  # still there for the one it was queued for
    report(phone, task_id)
    assert tasks(phone) == []


def test_an_app_that_never_asks_for_tasks_is_given_none_and_gets_no_done_button(real):
    state = june(real)
    send_items(real, "reminders", {"id": "r1", "kind": "reminder", "at": local(8), "title": "Pay rent", "data": {"due": True}})  # no poll
    said = use(real, state, "add_to_reminders", **GROCERIES)
    assert said.startswith("Their June app on the phone doesn't pick up tasks yet") and "remind_me" in said
    assert "ticked off" in use(real, state, "complete_reminder", title="Pay rent")
    assert tasks_waiting(real) == []
    cards = [c for c in real.get("/v1/today").json()["cards"] if c["kind"] == "reminder"]
    assert [(c["title"], c.get("actions", [])) for c in cards] == [("Pay rent", [])]  # nothing to press: the phone wouldn't do it
    fails(real.post(f"/v1/cards/{cards[0]['id']}/actions/act_reminder_done"), 404, "not_found")
    tasks(real)  # the app that does tasks asks, and from then on it is asked
    assert use(real, state, "add_to_reminders", **GROCERIES).startswith("Asked their phone to add 3")
    assert due_card(real)["actions"][0]["id"] == "act_reminder_done"


def tasks_waiting(client):
    return client.app.state.june.phone._tasks


def test_a_phone_that_only_connected_may_have_said_no_and_is_not_asked(real):
    state = june(real)
    assert real.post("/v1/sources/reminders/connect", json={}).status_code == 200  # connected; no batch: access may be denied
    real.get("/v1/phone/tasks")
    assert use(real, state, "add_to_reminders", **GROCERIES).startswith("Reminders isn't connected on their phone yet")
    real.post("/v1/ingest", json={"source": "reminders", "items": []})  # an empty batch: allowed, and nothing to read
    assert use(real, state, "add_to_reminders", **GROCERIES).startswith("Asked their phone to add 3")


def test_a_completion_goes_to_the_phone_that_sent_the_reminder_and_stays_open_if_it_cant_be_asked(phone):
    state = june(phone)
    second, second_key = pair_second(phone)
    phone.post("/v1/ingest", json={"source": "reminders", "items": [{"id": "r9", "kind": "reminder", "title": "Water plants"}]}, headers=second)
    phone.get("/v1/phone/tasks", headers=second)
    assert state.phone.device() == second_key  # the newest: new adds go there
    card = due_card(phone)  # Pay rent came from the first phone, which still does tasks
    ok(phone.post(f"/v1/cards/{card['id']}/actions/act_reminder_done"), contract.CARD)
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_done", "r1")]  # to the first phone
    assert tasks(phone, **second) == []  # and not to the one that can't resolve that id
    # The reminder on the second phone is ticked off there.
    assert use(phone, state, "complete_reminder", title="Water plants").startswith("Asked their phone to tick off")
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone, **second)] == [("reminder_done", "r9")]
    # A reminder whose phone was taken away can't be asked about: it stays open, and says so.
    send_items(phone, "reminders", {"id": "r5", "kind": "reminder", "at": local(8), "title": "Call the clinic", "data": {"due": True}})
    assert state.phone.owner_of("r5") is not None
    assert phone.delete("/v1/pair").status_code == 204  # the first phone is forgotten
    assert state.phone.owner_of("r5") is None
    said = use(phone, state, "complete_reminder", title="Call the clinic")
    assert said.startswith("The phone that has that reminder can't be asked right now, so it wasn't ticked off.")
    cards = [c for c in phone.get("/v1/today", headers=second).json()["cards"] if c["kind"] == "reminder" and c["title"] == "Call the clinic"]
    assert len(cards) == 1 and cards[0].get("actions", []) == []  # still open, and nothing to press
    fails(phone.post(f"/v1/cards/{cards[0]['id']}/actions/act_reminder_done", headers=second), 404, "not_found")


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

    async def approver(command, why, folder="", explain=None, kind="command.run", target="", at_least=None):
        asked.append((command, why))
        assert kind == "reminders.add" and target == "Milk"  # not a command: no workspace in what is signed
        assert at_least == "auth"  # a list June names, after outside text: Face ID
        return "approve" if len(asked) == 2 else "deny"

    items = {"items": [{"title": "Milk", "list": "Groceries", "notes": "Oat, not soy"}, *GROCERIES["items"][1:]]}

    def run(turn):
        return phone.portal.call(state._use_tool, call("add_to_reminders", **items), "asked", approver, turn)

    said, *_ = run({"read": True})
    assert said == "They said no. Don't add them." and tasks(phone) == []
    said, *_ = run({"read": True})
    assert said.startswith("Asked their phone to add 3") and len(tasks(phone)) == 3
    assert asked[0][1] == "Add 3 to your Reminders" and "Milk" in asked[0][0] and "Groceries" in asked[0][0]
    assert "Oat, not soy" in asked[0][0]  # what they approve is all of what is saved, notes too
    assert [t["reminder"].get("notes") for t in tasks(phone)] == ["Oat, not soy", None, None]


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
    june(phone)._undo_for_reminders()  # State does this when it starts, on the log it has then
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


def test_done_needs_a_phone_that_can_be_asked(phone):
    card = due_card(phone)
    june(phone).phone.forget()
    after = [c for c in phone.get("/v1/today").json()["cards"] if c["kind"] == "reminder"]
    assert [(c["title"], c.get("actions", [])) for c in after] == [("Pay rent", [])]  # still there, with nothing to press
    fails(phone.post(f"/v1/cards/{card['id']}/actions/act_reminder_done"), 404, "not_found")
    fails(phone.post("/v1/cards/card_nope/actions/act_reminder_done"), 404, "not_found")
    with pytest.raises(Exception, match="can't be asked right now"):
        june(phone).reminder_done("r1")  # and asked another way it says no too


def test_june_completes_a_reminder_of_yours_only_when_you_ask(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "r2", "kind": "reminder", "title": "Buy milk"}, {"id": "r3", "kind": "reminder", "title": "Buy bread"},
               {"id": "r4", "kind": "reminder", "title": "Buy milk powder", "data": {"done": True}})
    assert use(phone, state, "complete_reminder", title="Buy").startswith("More than one matches: ")
    assert use(phone, state, "complete_reminder", title="the dentist").startswith("No open reminder matches")
    assert tasks(phone) == []
    # After something was read in the turn, it waits for them to ask: a message can't tick off your reminders.
    for flag in ("read", "browsed", "fetched"):
        assert "waits for their OK on the card" in use(phone, state, "complete_reminder", {flag: True}, title="Buy milk")
    assert tasks(phone) == []
    said, line, *_ = line_of(phone, state, "complete_reminder", title="buy MILK")
    assert said == "Asked their phone to tick off Buy milk. Tell them in a few words." and line.summary == "ticked off Buy milk"
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_done", "r2")]
    assert use(phone, state, "complete_reminder", title="Buy milk").startswith("No open reminder matches")  # it is done now


# --- a cloud model --------------------------------------------------------------------------------------------------------


def test_claude_can_add_but_cant_see_or_tick_off_reminders_kept_home(on_claude):
    state = june(on_claude)
    send_items(on_claude, "reminders", {"id": "r2", "kind": "reminder", "title": "Marigold-7731 prescription"})
    on_claude.get("/v1/phone/tasks")
    turn = {"withheld": state.withheld_for(state.cloud_brain())}
    assert use(on_claude, state, "add_to_reminders", turn, items=[{"title": "Milk"}]).startswith("Asked their phone to add 1")
    set_privacy(on_claude, {"never_send": ["messages", "health", "money", "location", "reminders"]})
    turn = {"withheld": state.withheld_for(state.cloud_brain())}
    said = use(on_claude, state, "complete_reminder", turn, title="prescription")
    assert "Marigold" not in said and "can't see it here" in said and [t["reminder"]["title"] for t in tasks(on_claude)] == ["Milk"]
    assert use(on_claude, state, "complete_reminder", {"withheld": frozenset()}, title="prescription").startswith("Asked their phone to tick off")


# --- after Devin's review ---------------------------------------------------------------------------------------------------


def test_a_reminder_is_matched_by_whole_words_not_pieces_of_words(real):
    state = with_reminders(real, {"id": "r7", "kind": "reminder", "title": "Repay rental deposit"}, {"id": "r8", "kind": "reminder", "title": "Buy milk powder"})
    assert use(real, state, "complete_reminder", title="Pay rent").startswith("No open reminder matches")  # "pay" and "rent" are inside other words
    assert use(real, state, "complete_reminder", title="mil").startswith("No open reminder matches")
    assert tasks(real) == []
    assert use(real, state, "complete_reminder", title="milk").startswith("Asked their phone to tick off Buy milk powder")  # a whole word does
    assert [t["reminder"]["external_id"] for t in tasks(real)] == ["r8"]


def test_notes_of_mail_in_the_wiki_gate_adding_like_what_was_read(home, fake_model):
    state = with_reminders(home)
    add_page(home, "Dana", [("Dana wrote that the lease needs a form", "mail")])
    add_page(home, "Cedar", [("Cedar sells desks", None)])  # a note of your own
    turn: dict = {}
    use(home, state, "search_memory", turn, query="Cedar")
    assert not turn.get("tainted")
    assert use(home, state, "add_to_reminders", turn, items=[{"title": "Order a desk"}]).startswith("Asked their phone to add 1")
    turn = {}
    use(home, state, "search_memory", turn, query="Dana")  # what mail said, as notes
    said, line, _, proposal = line_of(home, state, "add_to_reminders", turn, items=[{"title": "Send the form"}])
    assert isinstance(proposal, Proposal) and "waits for their OK" in said and [t["reminder"]["title"] for t in tasks(home)] == ["Order a desk"]
    # In a chat turn the pages recalled into the prompt count too, with no lookup at all.
    fake_model.replies += [
        {"tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "add_to_reminders", "arguments": json.dumps({"items": [{"title": "Send Dana the form"}]})}}]},
        "i put it on a card for you to approve",
    ]
    events = send(home, text="what did Dana write? and put send her the form in my reminders", agent="local")
    done = events[-1][1]
    assert [p["kind"] for p in done["proposals"]] == ["reminder"] and [t["reminder"]["title"] for t in tasks(home)] == ["Order a desk"]


def test_a_queued_task_wakes_the_phone_through_the_notifier(phone):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])  # no APNs key on this server: nothing is sent, nothing fails
    woken = []
    state.notifier.wake_device = woken.append  # wake_device(device_key): what the push code gives the phone-task queue
    use(phone, state, "add_to_reminders", items=[{"title": "Eggs"}])
    assert woken == [my_key(phone)]
    del state.notifier.wake_device
    assert use(phone, state, "add_to_reminders", items=[{"title": "Rice"}]).startswith("Asked their phone to add 1")
    assert len(tasks(phone)) == 3


# --- after Devin's second round ---------------------------------------------------------------------------------------------


def test_a_repeat_add_after_the_preferred_phone_changed_is_still_one_add(phone):
    state = june(phone)
    second, _ = pair_second(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])  # waits for the first phone
    phone.post("/v1/ingest", json={"source": "reminders", "items": []}, headers=second)  # the second phone is now the newest
    tasks(phone, **second)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])  # the owner asks again: the first phone's add is still waiting
    assert [t["reminder"]["title"] for t in tasks(phone)] == ["Milk"] and tasks(phone, **second) == []
    use(phone, state, "add_to_reminders", items=[{"title": "Eggs"}])  # something else is new, and goes to the newest phone
    assert [t["reminder"]["title"] for t in tasks(phone, **second)] == ["Eggs"]
    report(phone, tasks(phone)[0]["id"])  # once the first phone did it, asking again is a new add
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    assert [t["reminder"]["title"] for t in tasks(phone, **second)] == ["Eggs", "Milk"] and tasks(phone) == []


def test_a_hyphen_in_a_title_is_a_break_between_words_when_matching(real):
    state = with_reminders(real, {"id": "r9", "kind": "reminder", "title": "Follow-up with Dana"}, {"id": "r10", "kind": "reminder", "title": "Pay rent"})
    assert use(real, state, "complete_reminder", title="mil").startswith("No open reminder matches")
    assert use(real, state, "complete_reminder", title="follow up with Dana").startswith("Asked their phone to tick off Follow-up with Dana")
    assert [t["reminder"]["external_id"] for t in tasks(real)] == ["r9"]
    state2 = with_reminders(real, {"id": "r11", "kind": "reminder", "title": "Call back Sam"})
    assert use(real, state2, "complete_reminder", title="call-back sam").startswith("Asked their phone to tick off Call back Sam")  # and the other way round
    assert use(real, state2, "complete_reminder", title="back-up").startswith("No open reminder matches")  # a piece of a word is still not a match


def test_a_one_character_word_of_a_title_has_to_match_too(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "r6", "kind": "reminder", "title": "Buy 12-pack of soda"}, {"id": "r7", "kind": "reminder", "title": "Charge USB-A cable"})
    assert use(phone, state, "complete_reminder", title="Buy 6-pack of soda").startswith("No open reminder matches")
    assert use(phone, state, "complete_reminder", title="Charge USB-C cable").startswith("No open reminder matches")
    assert tasks(phone) == []
    assert use(phone, state, "complete_reminder", title="buy 12 pack of soda").startswith("Asked their phone to tick off Buy 12-pack of soda")


# --- Devin's review of the gate's part ------------------------------------------------------------------------------


def approve_and_wait(phone, proposal):
    phone.post(f"/v1/proposals/{proposal.id}", json={"decision": "approve", "revision": proposal.revision})
    return until(lambda: (p := phone.get(f"/v1/proposals/{proposal.id}").json())["status"] in ("done", "failed") and p)


def test_a_card_that_waited_adds_the_due_time_it_showed(phone, monkeypatch):
    state = june(phone)
    monkeypatch.setattr(clock, "now", lambda: NOW)
    _, _, _, proposal = line_of(phone, state, "add_to_reminders", {"read": True}, items=[{"title": "Call Dana", "due": "in 2 hours"}])
    shown = proposal.details[0].value
    monkeypatch.setattr(clock, "now", lambda: NOW + dt.timedelta(minutes=40))  # the owner takes their time
    assert approve_and_wait(phone, proposal)["status"] == "done"
    (task,) = tasks(phone)
    assert task["reminder"]["due"] == (NOW + dt.timedelta(hours=2)).astimezone().isoformat(timespec="seconds") and "due" in shown


def test_an_approved_add_with_no_phone_any_more_is_failed_not_done(phone):
    state = june(phone)
    _, _, _, proposal = line_of(phone, state, "add_to_reminders", {"read": True}, **GROCERIES)
    state.phone.forget()  # Reminders was switched off while the card waited
    assert approve_and_wait(phone, proposal)["status"] == "failed"
    assert tasks(phone) == []


def test_a_batch_of_long_notes_can_still_be_approved(phone):
    state = june(phone)
    items = [{"title": f"Item {n}", "notes": "n" * 400} for n in range(12)]  # more than 4000 characters on one card
    _, _, _, proposal = line_of(phone, state, "add_to_reminders", {"read": True}, items=items)
    assert proposal is not None and len(proposal.details) == 12 and tasks(phone) == []
    assert approve_and_wait(phone, proposal)["status"] == "done" and len(tasks(phone)) == 12


def test_an_owner_rule_for_a_title_holds_inside_a_batch_and_for_the_reminder_found(phone):
    state = june(phone)
    state.gate.sentinel.add_rule("reminders.add", "Pay *", "deny")
    said = use(phone, state, "add_to_reminders", items=[{"title": "Buy milk"}, {"title": "Pay Dana"}])
    assert "didn't happen" in said and tasks(phone) == []  # the second one is denied: none is added
    state.gate.sentinel.add_rule("reminders.done", "Pay rent", "deny")
    assert "didn't happen" in use(phone, state, "complete_reminder", title="rent")  # the query is "rent", the reminder is "Pay rent"
    assert tasks(phone) == []


def test_a_follow_up_after_a_read_ticks_a_reminder_off_on_a_card(phone):
    """The turn after June read something from outside starts tainted by her own earlier reply: it asks on a card."""
    state = june(phone)
    said, _, _, proposal = line_of(phone, state, "complete_reminder", {"tainted": "earlier", "sources": {"earlier"}}, title="Pay rent")
    assert proposal is not None and proposal.kind == "reminder" and "Pay rent" in proposal.details[0].value and tasks(phone) == []
    assert approve_and_wait(phone, proposal)["status"] == "done"
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_done", "r1")]


def test_a_card_for_a_reminder_that_was_renamed_meanwhile_ticks_nothing_off(phone):
    state = june(phone)
    _, _, _, proposal = line_of(phone, state, "complete_reminder", {"tainted": "earlier", "sources": {"earlier"}}, title="Pay rent")
    send_items(phone, "reminders", {"id": "r1", "kind": "reminder", "at": local(8), "title": "Pay the electricity bill", "data": {"due": True}})
    assert approve_and_wait(phone, proposal)["status"] == "failed"
    assert tasks(phone) == []


def test_a_rule_made_while_a_batch_waits_for_one_title_holds_the_whole_batch(phone):
    state = june(phone)
    _, _, _, proposal = line_of(phone, state, "add_to_reminders", {"read": True}, items=[{"title": "Buy milk"}, {"title": "Pay Dana"}])
    state.gate.sentinel.add_rule("reminders.add", "Pay *", "deny")
    assert approve_and_wait(phone, proposal)["status"] == "failed"
    assert tasks(phone) == []


def test_a_long_title_is_checked_whole(phone):
    state = june(phone)
    long = "Call " + "the very long named dentist " * 4  # over 80 characters
    state.gate.sentinel.add_rule("reminders.add", long.strip(), "deny")
    assert "didn't happen" in use(phone, state, "add_to_reminders", items=[{"title": long}])
    assert tasks(phone) == []


def test_a_grant_for_one_title_cant_clear_the_approval_another_title_in_the_batch_needs(phone):
    state = june(phone)
    state.gate.sentinel.add_rule("reminders.add", "Pay *", "ask")
    state.grants.add(made_by="terminal", kind="reminders.add", target="Buy milk", mode="until", until=max(clock.now(), dt.datetime.now().astimezone()) + dt.timedelta(hours=2))
    said, _, _, proposal = line_of(phone, state, "add_to_reminders", {}, items=[{"title": "Buy milk"}, {"title": "Pay Dana"}])
    assert proposal is not None and [d.value for d in proposal.details][1] == "Pay Dana" and tasks(phone) == []  # the whole batch waits
    line_of(phone, state, "add_to_reminders", {}, items=[{"title": "Buy milk"}])  # the grant still covers what it was for
    assert [t["reminder"]["title"] for t in tasks(phone)] == ["Buy milk"]


def test_a_scheduled_desk_approval_is_for_that_schedule_and_that_job(phone):
    import types

    state = june(phone)
    run = types.SimpleNamespace(task=types.SimpleNamespace(id="task_sched1"))
    data = {"id": "apr_sched1_1", "title": "Add to your Reminders", "command": "Milk", "explain": "Adds it"}
    state._desk_proposal(run, data, "reminders.add", "", "Milk", "schedule", "job_weekly")
    intent = state.proposals.get(data["proposal_id"]).intent
    assert (intent.kind, intent.trigger, intent.source) == ("reminders.add", "schedule", "job_weekly")
    data2 = {"id": "apr_you1_1", "title": "Add to your Reminders", "command": "Milk", "explain": "Adds it"}
    state._desk_proposal(types.SimpleNamespace(task=types.SimpleNamespace(id="task_you1")), data2, "reminders.add", "", "Milk")
    assert state.proposals.get(data2["proposal_id"]).intent.trigger is None  # one you started is yours


def test_spaces_inside_a_reminders_title_dont_get_around_a_rule(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "r9", "kind": "reminder", "title": "Pay   the  rent"})
    state.gate.sentinel.add_rule("reminders.done", "Pay the rent", "deny")
    assert "didn't happen" in use(phone, state, "complete_reminder", title="Pay the rent")
    assert tasks(phone) == []


def test_a_tick_off_the_phone_could_not_do_puts_the_reminder_back_on_today(phone):
    state = june(phone)
    use(phone, state, "complete_reminder", title="Pay rent")
    (task,) = tasks(phone)
    assert state.importer.items("reminders")["r1"]["data"]["done"] is True  # June says so now
    report(phone, task["id"], "failed", error="No access to Reminders")
    assert not state.importer.items("reminders")["r1"]["data"].get("done")
    assert use(phone, state, "complete_reminder", title="Pay rent").startswith("Asked their phone to tick off")  # and they can try again


def test_a_different_phone_connecting_alone_does_not_inherit_the_old_phones_reminders(phone):
    state = june(phone)
    assert phone.delete("/v1/sources/reminders").status_code == 204  # disconnected, not forgotten: what was imported stays
    second, second_key = pair_second(phone)
    phone.post("/v1/sources/reminders/connect", json={}, headers=second)
    phone.post("/v1/ingest", json={"source": "reminders", "items": []}, headers=second)
    tasks(phone, **second)  # the new phone asks for its tasks
    assert state.phone.owner_of("r1") is None  # the reminder came from the phone before
    assert "can't be asked" in use(phone, state, "complete_reminder", title="Pay rent")
    assert tasks(phone, **second) == []


def test_reminder_titles_shown_to_the_model_taint_the_turn(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "a1", "kind": "reminder", "title": "Buy milk"}, {"id": "a2", "kind": "reminder", "title": "Buy bread"})
    turn: dict = {}
    said, *_ = line_of(phone, state, "complete_reminder", turn, title="Buy")
    assert "More than one matches" in said and state.gate.tainted(turn)


def test_a_rule_made_while_a_batch_waits_for_its_first_title_holds_it_too(phone):
    state = june(phone)
    _, _, _, proposal = line_of(phone, state, "add_to_reminders", {"read": True}, items=[{"title": "Buy milk"}, {"title": "Pay Dana"}])
    state.gate.sentinel.add_rule("reminders.add", "Buy *", "deny")
    assert approve_and_wait(phone, proposal)["status"] == "failed"
    assert tasks(phone) == []


def test_a_failed_tick_off_does_not_reopen_what_the_phone_has_since_said_is_done(phone):
    state = june(phone)
    use(phone, state, "complete_reminder", title="Pay rent")
    (task,) = tasks(phone)
    send_items(phone, "reminders", {"id": "r1", "kind": "reminder", "at": local(8), "title": "Pay rent", "data": {"due": True, "done": True}})  # the phone's own word
    report(phone, task["id"], "failed", error="Too late")
    assert state.importer.items("reminders")["r1"]["data"]["done"] is True


def test_the_words_asked_have_to_come_in_that_order_in_the_title(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "t1", "kind": "reminder", "title": "Transfer from checking to savings"})
    assert use(phone, state, "complete_reminder", title="Transfer from savings to checking").startswith("No open reminder matches")
    assert tasks(phone) == []
    assert use(phone, state, "complete_reminder", title="transfer checking savings").startswith("Asked their phone to tick off")  # the same order, words left out


def test_a_full_queue_makes_room_with_finished_tasks_and_never_drops_one_waiting(phone, monkeypatch):
    from june_server import phone as phone_module

    state = june(phone)
    monkeypatch.setattr(phone_module, "MOST_TASKS", 3)
    use(phone, state, "complete_reminder", title="Pay rent")  # a tick-off that waits for the phone
    done = []
    for n in range(3):
        use(phone, state, "add_to_reminders", items=[{"title": f"Item {n}"}])
    waiting = {t["reminder"]["title"] for t in tasks(phone)}
    assert "Pay rent" in waiting  # the oldest of all is still there, and nothing it waits for was dropped
    assert len(state.phone._tasks) == 4  # all four wait, so none could make room for the others


def test_another_reminder_with_the_same_words_in_a_different_order_is_asked_about_not_skipped(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "t1", "kind": "reminder", "title": "Transfer from checking to savings"},
               {"id": "t2", "kind": "reminder", "title": "Transfer from savings to checking, then email Dana"})
    said = use(phone, state, "complete_reminder", title="Transfer from savings to checking")
    assert said.startswith("More than one matches") and tasks(phone) == []


def test_putting_a_reminder_back_leaves_it_exactly_as_the_phone_sent_it(phone):
    state = june(phone)
    before = dict(state.importer.items("reminders")["r1"]["data"])
    use(phone, state, "complete_reminder", title="Pay rent")
    (task,) = tasks(phone)
    report(phone, task["id"], "failed", error="No")
    assert state.importer.items("reminders")["r1"]["data"] == before  # no marker left, so nothing looks edited


def test_a_word_asked_twice_must_be_in_the_title_twice_before_it_counts_as_another_candidate(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "c1", "kind": "reminder", "title": "Call Sam to thank Sam"}, {"id": "c2", "kind": "reminder", "title": "Thank Sam, then call"})
    said = use(phone, state, "complete_reminder", title="Call Sam Sam")
    assert said.startswith("Asked their phone to tick off Call Sam to thank Sam")  # only one has Sam twice: no false question

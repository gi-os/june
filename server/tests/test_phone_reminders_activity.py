"""Reminders on the phone and What June Did: the Undo of an add, and what an add tells the model."""

from __future__ import annotations

import datetime as dt

from june_server import clock
from june_server.state import State
from june_server.uploads import Uploads
from test_agent_tools import june, use  # noqa: F401
from helpers import fails
from test_phone_reminders import GROCERIES, due_card, phone, report, tasks  # noqa: F401 (phone: fixture)
from test_real_server import frozen, local, real, real_settings, send_items, start  # noqa: F401 (fixtures)


def newest(client):
    return client.get("/v1/activity").json()["items"][0]


def test_an_add_can_still_be_taken_back_after_a_restart(phone):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    (task,) = tasks(phone)
    report(phone, task["id"], external_id="x-milk")
    assert newest(phone)["undo"]["label"] == "Remove"
    fresh = State(state.settings, Uploads(state.settings.server.data_dir))  # a new process, the same files
    entry = fresh.activity.page().items[0]
    assert entry.undo is not None and entry.undo.label == "Remove"  # the Undo is known from the start, not after the next add


def test_an_add_can_be_taken_back_after_its_task_was_swept_away(phone, monkeypatch):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    (task,) = tasks(phone)
    report(phone, task["id"], external_id="x-milk")
    entry = newest(phone)
    later = clock.now() + dt.timedelta(days=9)
    state.phone.sweep(later)  # finished tasks go after a week
    assert state.phone._tasks == []
    monkeypatch.setattr(clock, "now", lambda: later)
    assert phone.post(f"/v1/activity/{entry['id']}/undo", json={}).status_code == 200
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_remove", "x-milk")]


def test_an_undo_while_the_phone_is_adding_still_takes_the_reminder_away(phone):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    (task,) = tasks(phone)  # the phone fetches it (reading the queue claims nothing)
    entry = newest(phone)
    assert phone.post(f"/v1/activity/{entry['id']}/undo", json={}).status_code == 200  # Undo, while the phone is adding
    assert tasks(phone) == []  # the add is called off, nothing is asked of the phone any more
    report(phone, task["id"], external_id="x-milk")  # the phone added it and says so, late
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_remove", "x-milk")]
    report(phone, task["id"], external_id="x-milk")  # the same report again
    assert [(t["kind"], t["reminder"]["external_id"]) for t in tasks(phone)] == [("reminder_remove", "x-milk")]  # one removal, not two
    assert state.phone.added("x-milk")


def test_a_late_report_is_only_taken_away_for_the_phone_that_added_it(phone):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    (task,) = tasks(phone)
    assert phone.post(f"/v1/activity/{newest(phone)['id']}/undo", json={}).status_code == 200
    report(phone, task["id"], external_id="x-milk")
    (removal,) = tasks(phone)
    assert removal["kind"] == "reminder_remove" and removal["id"] != task["id"]
    kept = next(t for t in state.phone._tasks if t["id"] == removal["id"])
    assert kept["device"] == next(t for t in state.phone._tasks if t["id"] == task["id"])["device"]
    report(phone, removal["id"])  # the phone took it away: nothing is left waiting
    assert tasks(phone) == []


def test_a_late_failure_after_undo_changes_nothing_and_a_late_report_without_an_id_queues_no_removal(phone):
    state = june(phone)
    use(phone, state, "add_to_reminders", items=[{"title": "Milk"}, {"title": "Eggs"}])
    first, second = tasks(phone)
    assert phone.post(f"/v1/activity/{newest(phone)['id']}/undo", json={}).status_code == 200
    report(phone, first["id"], status="failed", error="no")  # it was undone anyway: no new entry about a failure
    report(phone, second["id"])  # done, but it gave no id: nothing can be taken away
    assert tasks(phone) == []


def test_the_same_add_asked_twice_is_one_entry_in_what_june_did(phone):
    state = june(phone)
    said = use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    again = use(phone, state, "add_to_reminders", items=[{"title": "Milk"}])
    items = phone.get("/v1/activity").json()["items"]
    assert len([i for i in items if i["title"].startswith("Added 1 reminder")]) == 1
    assert "already waiting" in again and "already waiting" not in said
    assert phone.post(f"/v1/activity/{newest(phone)['id']}/undo", json={}).status_code == 200  # and its Remove works


def test_two_open_reminders_with_one_name_are_not_ticked_off_and_the_model_is_told_why(phone):
    state = june(phone)
    send_items(phone, "reminders", {"id": "w1", "kind": "reminder", "title": "Send invoice"}, {"id": "p1", "kind": "reminder", "title": "Send invoice"})
    said = use(phone, state, "complete_reminder", title="Send invoice")
    assert "2 reminders called Send invoice" in said and "Reminders app" in said
    assert tasks(phone) == []


def test_pressing_done_on_a_card_is_checked_against_the_whole_title(phone):
    state = june(phone)
    card = due_card(phone)  # "Pay rent"
    state.gate.sentinel.add_rule("reminders.done", card["title"], "deny")
    fails(phone.post(f"/v1/cards/{card['id']}/actions/act_reminder_done"), 409, "conflict")
    assert tasks(phone) == []

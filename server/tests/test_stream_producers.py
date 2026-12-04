"""What raises things in the stream: the evening recap, what she learned overnight, the apps she offers, and what a job wants you to see.

Each rests on sources, comes at the stream's pace, and has Keep and Not now.
"""

import datetime as dt

import pytest

import contract
from june_server import clock
from june_server.activity import RECAP_AT  # noqa: F401
from june_server.models import Change, Night
from june_server.stream import Stream
from test_activity import at, now, real, real_settings, state  # noqa: F401 (fixtures)
from test_apps_suggestions import decide, home, offered, today_cards  # noqa: F401 (fixtures)
from test_apps_suggestions import state_of as home_state  # noqa: F401
from test_real_server import frozen  # noqa: F401 (fixture)
from test_worker import lm, steps  # noqa: F401 (fixtures)


def stream_cards(client, *kinds):
    cards = [c for c in client.get("/v1/today").json()["cards"] if c.get("stream") and (not kinds or c["stream"]["from"] in kinds)]
    for card in cards:
        contract.check(card, contract.CARD)
    return cards


def press(client, card_id, action_id):
    return client.post(f"/v1/cards/{card_id}/actions/{action_id}")


# --- the evening recap ---


def test_the_recap_rests_on_the_days_items_and_has_keep_and_not_now(real, now):
    log = state(real).activity
    now["now"] = at(8)
    log.record("filed", "Filed 12 emails", on_her_own=True, count=12, noun="email")
    log.record("made", "Made the Budget app", on_her_own=True, noun="app")
    now["now"] = at(20, 5)
    (card,) = stream_cards(real, "recap")
    assert card["stream"] == {"from": "recap", "priority": "normal", "checked": True}
    assert len(card["sources"]) == 2 and {s["kind"] for s in card["sources"]} == {"activity"} and all(s["id"].startswith("atv_") for s in card["sources"])
    assert [a["id"] for a in card["actions"]] == ["act_activity", "act_keep", "act_not_now"]
    assert press(real, card["id"], "act_not_now").status_code == 200
    assert stream_cards(real, "recap") == []  # and it is not back on the next read
    now["now"] = at(20, 30)
    assert stream_cards(real, "recap") == []


def test_the_recap_waits_for_the_stream_to_have_room(real, now, monkeypatch):
    state(real).activity.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    now["now"] = at(21)
    for number in range(3):
        state(real).stream.offer(from_="check_in", title=f"Dentist at 15:00 n{number}", subject=f"s{number}", kind_key=f"app:k{number}",
                                 evidence=[__import__("june_server.stream", fromlist=["evidence"]).evidence("task", f"t{number}", "Dentist", "Dentist at 15:00", outside=False)], now=now["now"])
    assert stream_cards(real, "recap") == []  # three cards are already there that are not kept


# --- what she learned overnight ---


def test_what_she_learned_overnight_rests_on_what_changed(real, now):
    june = state(real)
    now["now"] = at(9)
    june.nights.append(Night(date=now["now"].date(), pebble="sage", note="x", changes=[
        Change(id="chg_1", kind="skill", text="Learned a skill: Tidy the downloads", undo_label="Undo"),
        Change(id="chg_2", kind="wiki", text="Added Sam's new address", undo_label="Undo"),
    ]))
    (card,) = stream_cards(real, "overnight")
    assert card["title"] == "2 new things June learned" and card["stream"]["checked"] is True
    assert [s["kind"] for s in card["sources"]] == ["note", "note"] and [a["id"] for a in card["actions"]] == ["act_learned", "act_keep", "act_not_now"]
    press(real, card["id"], "act_not_now")
    assert stream_cards(real, "overnight") == []


# --- the apps she offers ---


def test_an_app_offer_is_a_stream_card_keep_is_its_approve_and_not_now_takes_it_back(home):
    app = offered(home)
    (card,) = stream_cards(home, "suggestion")
    assert card["stream"]["app"]["id"] == app["id"] and card["proposal_id"] == app["proposal_id"] and card["tag"] == "New app"
    keep = [a for a in card["actions"] if a["id"] == "act_keep"][0]
    assert (keep["kind"], keep["target"]) == ("approve", app["proposal_id"])  # Keep is the approve action on its proposal
    answer = press(home, card["id"], "act_not_now")
    assert answer.status_code == 200
    assert home.get(f"/v1/proposals/{app['proposal_id']}").json()["status"] == "expired"  # nothing waits where no card shows it
    assert stream_cards(home, "suggestion") == []
    assert not [a for a in home.get("/v1/apps").json() if a["id"] == app["id"]]  # and the app is gone, never offered again


def test_keeping_an_offered_app_through_its_proposal_counts_as_keep(home):
    app = offered(home)
    (card,) = stream_cards(home, "suggestion")
    done = decide(home, app["proposal_id"], "approve")
    assert done["status"] == "done"
    assert stream_cards(home, "suggestion") == []
    assert home_state(home).stream.keeps("suggestion:budget") == 1


def test_an_app_offer_waits_out_quiet_hours_and_then_comes(home, monkeypatch):
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: False)
    app = offered(home)
    assert stream_cards(home, "suggestion") == []  # not now: the proposal is open, its card is held
    assert home.get(f"/v1/proposals/{app['proposal_id']}").json()["status"] == "waiting"
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: True)
    assert len(stream_cards(home, "suggestion")) == 1


# --- what a job wants you to see ---


def make_job(client, **more):
    body = {"kind": "reminder", "title": "Sweep the mail", "at": "2026-12-04 09:00", "repeat": "daily", **more}
    return client.post("/v1/jobs", json=body).json()["job"]


def test_a_job_that_failed_or_hit_its_budget_is_a_stream_card_from_the_job(real, now):
    state_ = state(real)
    now["now"] = at(10)
    job = make_job(real, budget={"per_day": 1})
    item = state_.schedule.items[0]
    state_.jobs.ran(item, "done", "Said it")
    assert stream_cards(real, "job") == []  # a run that went well is not news
    state_.jobs.ran(item, "skipped", "June was off")
    assert stream_cards(real, "job") == []  # nor is one skipped because she was off
    state_.jobs.ran(item, "skipped", "Over its budget for today (1 a day)")
    (card,) = stream_cards(real, "job")
    assert card["title"] == "Sweep the mail skipped a run" and card["body"] == "Over its budget for today (1 a day)"
    assert card["stream"]["job_id"] == job["id"] and card["stream"]["checked"] is True
    assert [(a["id"], a["target"]) for a in card["actions"]] == [("act_job", f"june://jobs/{job['id']}"), ("act_keep", ""), ("act_not_now", "")]
    assert card["sources"][0]["kind"] == "task"
    press(real, card["id"], "act_not_now")
    state_.jobs.ran(item, "failed", "The model wasn't ready")
    assert stream_cards(real, "job") == []  # the job's kind is held after a Not now


def test_the_card_for_a_skipped_one_time_job_has_no_open_that_leads_to_a_job_that_is_gone(real, now):
    state_ = state(real)
    now["now"] = at(10)
    make_job(real, repeat="", budget={"per_day": 1})
    item = state_.schedule.items[0]
    state_.jobs.ran(item, "done", "Said it")
    state_.jobs.ran(item, "skipped", "Over its budget for today (1 a day)")  # the job is still on the list as this is told, and leaves it as it is due
    (card,) = stream_cards(real, "job")
    assert card["title"] == "Sweep the mail skipped a run"
    assert [a["id"] for a in card["actions"]] == ["act_keep", "act_not_now"]


def test_a_job_its_budget_paused_says_so(real, now):
    state_ = state(real)
    now["now"] = at(10)
    make_job(real, budget={"total": 1})
    state_.jobs.ran(state_.schedule.items[0], "done", "ok")
    (card,) = stream_cards(real, "job")
    assert card["title"] == "Sweep the mail is paused" and "1 runs" in card["body"]


# --- after review: a recap that quiet hours held, an offer decided while it waited, a task that fails after it starts ---


def test_a_recap_quiet_hours_held_comes_in_the_morning_worded_as_yesterdays_and_only_once(real, now, monkeypatch):
    log = state(real).activity
    now["now"] = at(10)
    log.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: moment.hour < 20)  # quiet hours begin at 20:00
    now["now"] = at(21)
    assert stream_cards(real, "recap") == []  # held
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: True)
    now["now"] = at(9, day=3)
    (card,) = stream_cards(real, "recap")
    assert card["title"] == "Yesterday I filed 3 emails" and card["stream"]["checked"] is True
    now["now"] = at(13, day=3)
    assert stream_cards(real, "recap") == []  # only until noon


def test_a_recap_that_came_in_the_evening_is_not_brought_again_the_next_morning(real, now):
    state(real).activity.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    now["now"] = at(20, 30)
    assert len(stream_cards(real, "recap")) == 1
    now["now"] = at(9, day=3)
    assert stream_cards(real, "recap") == []


def test_an_offer_decided_while_it_waited_for_room_is_gone_and_counts_once(home, monkeypatch):
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: False)
    app = offered(home)
    stream_ = home_state(home).stream
    assert [i["from"] for i in stream_.queue] == ["suggestion"]  # waiting, though the proposal is open in Apps
    assert decide(home, app["proposal_id"], "approve")["status"] == "done"
    assert stream_.queue == [] and stream_.keeps("suggestion:budget") == 1
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: True)
    assert stream_cards(home, "suggestion") == []  # it doesn't come back as a closed offer


def test_a_denied_offer_that_waited_is_gone_and_counts_as_nothing(home, monkeypatch):
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: False)
    app = offered(home)
    decide(home, app["proposal_id"], "deny")
    stream_ = home_state(home).stream
    assert stream_.queue == [] and stream_.keeps("suggestion:budget") == 0


def test_a_task_of_a_job_that_fails_after_it_started_is_told_in_the_stream_once(real, now):
    import asyncio

    state_ = state(real)
    now["now"] = at(10)
    job = make_job(real, kind="task", prompt="Do it", at="2026-12-04 09:00")
    item = state_.schedule.items[0]

    async def fails(run):
        raise RuntimeError("the tool server went away")

    async def go():
        task = state_.tasks.create_real("Sweep the mail", "local", "m", fails)
        state_.jobs.ran(item, "running", task_id=task.id)
        await asyncio.sleep(0.1)
        return task

    task = asyncio.run(go())
    (card,) = stream_cards(real, "job")
    assert card["title"] == "Sweep the mail didn't run" and card["stream"]["job_id"] == job["id"]
    assert state_.jobs.budget_of(item)["runs"] == 1  # no second run, no more budget charged
    state_.tasks.get(task.id).emit("status", {"status": "failed"})  # said again: told once
    assert len(stream_cards(real, "job")) == 1


def test_a_job_you_stop_or_remove_puts_no_card_on_today_for_the_task_it_ended(real, now):
    import asyncio

    state_ = state(real)
    now["now"] = at(10)
    job = make_job(real, kind="task", prompt="Do it", at="2026-12-04 09:00")
    item = state_.schedule.items[0]

    async def waits(run):
        await asyncio.sleep(60)

    async def go():
        task = state_.tasks.create_real("Sweep the mail", "local", "m", waits)
        state_.jobs.ran(item, "running", task_id=task.id)
        await asyncio.sleep(0.05)
        await state_.jobs.stop(job["id"])
        await asyncio.sleep(0.1)
        return task

    task = asyncio.run(go())
    assert state_.tasks.get(task.id).task.status == "failed"
    assert state_.jobs.runs_of(job["id"])["items"][0]["summary"] == "Stopped with its job"  # the run still says so
    assert stream_cards(real, "job") == []  # but it is not news: you asked


def test_a_morning_recap_stays_when_today_is_read_again_and_keep_works_on_it(real, now):
    state(real).activity.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    # The evening before, nothing was sent (as if quiet hours held it): the first read is the morning.
    now["now"] = at(9, day=3)
    (card,) = stream_cards(real, "recap")
    assert card["title"] == "Yesterday I filed 3 emails"
    assert [c["id"] for c in stream_cards(real, "recap")] == [card["id"]]  # read twice before noon: it is still there
    assert press(real, card["id"], "act_keep").json()["stream"]["kept"] is True
    assert press(real, card["id"], "act_not_now").status_code == 200


def test_the_failure_of_a_one_time_job_has_no_link_to_a_job_that_is_gone(real, now):
    import asyncio

    state_ = state(real)
    now["now"] = at(10)
    make_job(real, kind="task", prompt="Do it", at="2026-12-04 09:00", repeat="")
    item = state_.schedule.items[0]

    async def fails(run):
        raise RuntimeError("the tool server went away")

    async def go():
        task = state_.tasks.create_real("Sweep the mail", "local", "m", fails)
        state_.schedule.cancel(item.id)  # the scheduler takes a one-time job off before it starts the task
        state_.jobs.ran(item, "running", task_id=task.id)
        await asyncio.sleep(0.1)

    asyncio.run(go())
    (card,) = stream_cards(real, "job")
    assert [a["id"] for a in card["actions"]] == ["act_keep", "act_not_now"]  # no Open to a job that has no screen


def test_a_recap_you_kept_stays_in_the_afternoon_and_the_next_days_until_you_remove_it(real, now):
    state(real).activity.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    now["now"] = at(9, day=3)  # the morning after: a recap quiet hours held
    (card,) = stream_cards(real, "recap")
    assert card["title"] == "Yesterday I filed 3 emails"
    assert press(real, card["id"], "act_keep").json()["stream"]["kept"] is True
    now["now"] = at(15, day=3)  # past noon
    (still,) = stream_cards(real, "recap")
    assert still["id"] == card["id"] and still["stream"]["kept"] is True and still["title"] == "Yesterday I filed 3 emails"
    now["now"] = at(10, day=6)  # days later, worded for its own day
    (later,) = stream_cards(real, "recap")
    assert later["id"] == card["id"] and later["title"] == "On Dec 2 I filed 3 emails"
    assert press(real, card["id"], "act_not_now").status_code == 200
    assert stream_cards(real, "recap") == []
    now["now"] = at(10, day=7)
    assert stream_cards(real, "recap") == []


def test_a_recap_for_an_earlier_day_stays_checked_and_keeps_its_see_link(real, now):
    state(real).activity.record("filed", "Filed 3 emails", on_her_own=True, count=3, noun="email")
    now["now"] = at(9, day=3)
    (card,) = stream_cards(real, "recap")
    press(real, card["id"], "act_keep")
    now["now"] = at(10, day=8)
    (later,) = stream_cards(real, "recap")
    assert later["title"] == "On Dec 2 I filed 3 emails"
    assert later["stream"]["checked"] is True and "act_activity" in [a["id"] for a in later["actions"]]  # See stays


def test_kept_recaps_never_push_a_due_reminder_or_what_is_coming_off_todays_first_cards(real, now):
    from test_real_server import send_items

    log = state(real).activity
    for day in range(2, 11):  # nine days of recaps, each kept the next morning
        log.record("filed", f"Filed {day} emails", on_her_own=True, count=day, noun="email", at=at(10, day=day))
    for day in range(3, 12):
        now["now"] = at(9, day=day)
        for card in stream_cards(real, "recap"):
            if not card["stream"].get("kept"):
                press(real, card["id"], "act_keep")
    now["now"] = at(14, day=12)
    send_items(real, "reminders", {"id": "r1", "kind": "reminder", "at": at(9, day=12).isoformat(), "title": "Pay rent", "data": {"due": True}})
    send_items(real, "calendar", {"id": "e1", "kind": "event", "at": at(15, day=12).isoformat(), "title": "Dentist"})
    cards = real.get("/v1/today").json()["cards"]
    assert len(cards) == 8
    titles = " | ".join(c["title"] for c in cards[:3])
    assert "Pay rent" in titles or any("Pay rent" in c["title"] for c in cards[:2])
    assert any(c["tag"] == "Coming up" for c in cards[:3])
    assert [c.get("stream", {}).get("kept") for c in cards[:2]] != [True, True]  # kept recaps come last
    assert all(c.get("stream", {}).get("kept") for c in cards[-3:])  # and are what is left at the end


# --- notes from apps ---


def a_note(**more):
    from june_server.app_packages.notes import Item, Note

    when = at(10).isoformat()
    fields = dict(
        id="ntf_1", app_id="app_00000001", key="due-1", text="Dune is due Dec 5", priority="normal", account="a1",
        items=[Item("book:1", "Dune", {"due": "2026-12-05"})], at=when, expires_at=(at(10) + dt.timedelta(days=7)).isoformat(),
        links=[{"label": "Renew", "url": "https://api.library.example.org/renew"}],
    )
    fields.update(more)
    return Note(**fields)


class Rec:
    install_id, name = "app_00000001", "Library"


def raise_note(client, note, rec=Rec):
    from june_server.app_packages.hooks import StateHooks

    state(client).packages.notebook(rec.install_id).add([note], at(10))
    StateHooks(state(client)).card(rec, note.text, note)


def test_a_note_from_an_app_is_a_stream_card_that_speaks_as_the_app(real, now):
    now["now"] = at(10)
    raise_note(real, a_note(priority="high"))
    (card,) = stream_cards(real, "app")
    assert card["tag"] == "Library" and card["title"] == "Library" and card["body"] == "Dune is due Dec 5"
    assert card["stream"]["priority"] == "high" and card["stream"]["checked"] is True  # the note's own push rules decide what notifies
    assert card["stream"]["app"]["id"] == "app_00000001" and card["stream"]["note_id"] == "ntf_1"
    assert [(s["kind"], s["title"]) for s in card["sources"]] == [("app", "Dune")]
    assert [(a["id"], a["kind"], a["target"]) for a in card["actions"]] == [
        ("act_link_0", "link", "https://api.library.example.org/renew"), ("act_keep", "server", ""), ("act_not_now", "server", "")
    ]  # its link, as the notes check let it through; nothing that runs


class PlantCare:
    install_id, name = "app_00000002", "Plant Care"


def test_an_apps_name_on_its_card_is_who_speaks_not_a_word_the_items_must_hold(real, now):
    # Issue 508: the title (the app's name) was checked with the note's text, so "Care" made every such card unchecked.
    from june_server.app_packages.notes import Item

    now["now"] = at(10)
    fern = Item("plant:fern", "fern", {"last_watered": "2026-12-06", "every_days": "4"})
    note = a_note(id="ntf_9", app_id=PlantCare.install_id, key="water-fern", text="The fern was last watered on Dec 6 and wants water every 4 days.",
                  priority="high", items=[fern], links=[{"label": "Open", "url": "https://plants.example.org/fern"}])
    raise_note(real, note, PlantCare)
    (card,) = stream_cards(real, "app")
    assert card["title"] == "Plant Care" and card["stream"]["checked"] is True
    assert card["stream"]["priority"] == "high"  # a checked high note can notify
    assert [a["id"] for a in card["actions"]] == ["act_link_0", "act_keep", "act_not_now"]  # its link is kept


def test_the_notes_own_text_is_still_checked_on_its_card(real, now):
    now["now"] = at(10)
    raise_note(real, a_note(app_id=PlantCare.install_id, text="Dune is due Dec 5, says Margaret", priority="high"), PlantCare)
    (card,) = stream_cards(real, "app")
    assert card["stream"]["checked"] is False and card["stream"]["priority"] == "normal"  # a name no item holds
    assert [a["id"] for a in card["actions"]] == ["act_keep", "act_not_now"]


def test_a_note_that_could_not_be_checked_says_so_and_has_no_link(real, now):
    now["now"] = at(10)
    raise_note(real, a_note(checked=False))
    (card,) = stream_cards(real, "app")
    assert card["stream"]["checked"] is False and [a["id"] for a in card["actions"]] == ["act_keep", "act_not_now"]


def test_a_note_with_no_items_has_no_source_and_no_card(real, now):
    now["now"] = at(10)
    raise_note(real, a_note(items=[]))
    assert stream_cards(real, "app") == []


def test_keep_and_not_now_on_a_note_are_the_notes_status_and_a_repeat_stays_away(real, now):
    now["now"] = at(10)
    raise_note(real, a_note())
    (card,) = stream_cards(real, "app")
    assert press(real, card["id"], "act_keep").json()["stream"]["kept"] is True
    assert state(real).packages.notebook(Rec.install_id).get("ntf_1", at(10)).status == "kept"
    assert press(real, card["id"], "act_not_now").status_code == 200
    assert state(real).packages.notebook(Rec.install_id).get("ntf_1", at(10)).status == "not_now"
    assert stream_cards(real, "app") == []
    raise_note(real, a_note(id="ntf_2", text="Dune is due Dec 5 again"))  # the same note key, a day on: Not now said so
    assert stream_cards(real, "app") == []


def test_a_repeat_of_a_note_replaces_its_card(real, now):
    now["now"] = at(10)
    raise_note(real, a_note())
    raise_note(real, a_note(text="Dune is due Dec 5, one day left"))
    (card,) = stream_cards(real, "app")
    assert card["body"] == "Dune is due Dec 5, one day left"


def test_two_different_notes_of_one_app_both_reach_today(real, now):
    now["now"] = at(10)
    raise_note(real, a_note())
    raise_note(real, a_note(id="ntf_2", key="due-2", text="Emma is due Dec 7", items=[__import__("june_server.app_packages.notes", fromlist=["Item"]).Item("book:2", "Emma", {"due": "2026-12-07"})]))
    assert sorted(c["body"] for c in stream_cards(real, "app")) == ["Dune is due Dec 5", "Emma is due Dec 7"]  # the app's name is no way to tell them apart


def test_a_kept_note_that_repeats_is_updated_in_place_and_stays_kept(real, now, monkeypatch):
    now["now"] = at(10)
    raise_note(real, a_note())
    (card,) = stream_cards(real, "app")
    press(real, card["id"], "act_keep")
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: False)  # quiet hours: a new card would wait
    raise_note(real, a_note(text="Dune is due Dec 5, one day left"))
    (again,) = stream_cards(real, "app")
    assert again["id"] == card["id"] and again["body"] == "Dune is due Dec 5, one day left" and again["stream"]["kept"] is True
    assert state(real).stream.queue == []


def test_not_now_on_a_note_holds_only_that_note_of_that_app_and_account(real, now):
    now["now"] = at(10)
    raise_note(real, a_note())
    (card,) = stream_cards(real, "app")
    press(real, card["id"], "act_not_now")

    class Other:
        install_id, name = "app_00000002", "Money"

    raise_note(real, a_note(id="ntf_4", app_id="app_00000002", text="Dune is due Dec 5, said by another app"), Other)
    assert [c["tag"] for c in stream_cards(real, "app")] == ["Money"]  # another app is not held (the first app is, for a day)
    now["now"] = at(10, day=4)  # the day's hold on that app is over; the 90 days on that one note are not
    raise_note(real, a_note(id="ntf_2", key="due_1", text="Dune is due Dec 5 too"))  # another key: due_1 is not due-1
    raise_note(real, a_note(id="ntf_3", account="a2", text="Dune is due Dec 5 on the other account"))
    raise_note(real, a_note(id="ntf_5", text="Dune is due Dec 5 once more"))  # the held note itself
    assert sorted(c["id"] for c in stream_cards(real, "app")) == ["card_ntf_2", "card_ntf_3", "card_ntf_4"]


def test_a_repeat_the_stream_turns_away_takes_the_old_card_with_it(real, now, monkeypatch):
    now["now"] = at(10)
    raise_note(real, a_note())
    assert len(stream_cards(real, "app")) == 1
    raise_note(real, a_note(items=[], text="Dune is due Dec 5, still"))  # now it names nothing it rests on
    assert stream_cards(real, "app") == []  # the old card isn't left standing for words that can't be shown


def test_a_queued_note_repeated_with_a_link_in_it_leaves_no_old_entry_to_overwrite_the_plain_card(real, now, monkeypatch):
    now["now"] = at(10)
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: False)
    raise_note(real, a_note())
    assert len(state(real).stream.queue) == 1
    monkeypatch.setattr(Stream, "_in_hours", lambda self, moment: True)
    raise_note(real, a_note(text="Renew it at library.example.org now"))  # a link in the words: the old plain card goes up
    assert state(real).stream.queue == [] and "card_ntf_1" not in state(real).stream.items
    (card,) = [c for c in real.get("/v1/today").json()["cards"] if c["id"] == "card_ntf_1"]
    assert card["body"] == "Renew it at library.example.org now" and "stream" not in card
    state(real).stream.release(now["now"])
    (again,) = [c for c in real.get("/v1/today").json()["cards"] if c["id"] == "card_ntf_1"]
    assert again["body"] == "Renew it at library.example.org now"  # a release doesn't bring the old words back


def test_a_kept_note_turned_away_on_a_repeat_stays_kept_and_a_later_repeat_updates_it(real, now):
    now["now"] = at(10)
    raise_note(real, a_note())
    (card,) = stream_cards(real, "app")
    press(real, card["id"], "act_keep")
    raise_note(real, a_note(items=[], text="Dune is due Dec 5, said with nothing to rest on"))  # turned away: no sources
    (same,) = stream_cards(real, "app")
    assert same["body"] == "Dune is due Dec 5" and same["stream"]["kept"] is True  # left exactly as it was
    raise_note(real, a_note(text="Dune is due Dec 5, one day left"))  # a grounded repeat
    (again,) = stream_cards(real, "app")
    assert again["body"] == "Dune is due Dec 5, one day left" and again["stream"]["kept"] is True and again["id"] == card["id"]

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


def test_a_job_its_budget_paused_says_so(real, now):
    state_ = state(real)
    now["now"] = at(10)
    make_job(real, budget={"total": 1})
    state_.jobs.ran(state_.schedule.items[0], "done", "ok")
    (card,) = stream_cards(real, "job")
    assert card["title"] == "Sweep the mail is paused" and "1 runs" in card["body"]

"""Autonomy choices that meet a caller with nobody to ask: a button the owner presses, a run the owner starts.

Ask me for a group is the owner's general choice. A step they took themselves (Done on a card, a research question they
wrote) is its own asking; Never, a pause, outside text and a rule of theirs still stop it.
"""

from __future__ import annotations

import asyncio

import contract
from helpers import fails, ok
from test_phone_reminders import due_card, phone  # noqa: F401 (fixture)
from test_agent_tools import june  # noqa: F401
from test_research import HEAT, PAGES, Scripted, Web, call, make_state, research, steps
from test_real_server import frozen, local, real, real_settings, send_items, start  # noqa: F401 (fixtures)

DONE = "/v1/cards/{}/actions/act_reminder_done"


def test_their_tap_on_done_counts_when_reminders_is_ask_me_and_never_still_stops_it(phone):
    state = june(phone)
    state.gate.sentinel.autonomy.set({"reminders": "deny"})
    card = due_card(phone)
    fails(phone.post(DONE.format(card["id"])), 409, "conflict")  # Never: nothing is ticked off
    assert due_card(phone)["id"] == card["id"]
    state.gate.sentinel.autonomy.set({"reminders": "ask"})
    answered = ok(phone.post(DONE.format(card["id"])), contract.CARD)  # Ask me: their own tap is the asking
    assert answered["actions"] == []


def test_a_question_the_owner_wrote_runs_when_browse_and_click_is_ask_me_and_never_stops_it(tmp_path):
    state = make_state(tmp_path)
    state.gate.sentinel.autonomy.set({"browsing": "ask"})
    brain = Scripted(call("search", query="heat pumps"), call("open_page", url=HEAT), "They move heat rather than make it [1]. See " + HEAT)
    web = Web(PAGES, results=[("Heat pumps", HEAT)])
    run = research(state, brain, web, "how do heat pumps work")
    assert run.task.status == "done" and "Read 'Heat pumps', energy.example" in steps(run)  # started by them, and its pages opened

    (tmp_path / "never").mkdir()
    never = make_state(tmp_path / "never")
    never.gate.sentinel.autonomy.set({"browsing": "deny"})
    stopped = research(never, Scripted("NOTHING"), Web(PAGES), "how do heat pumps work")
    assert stopped.task.status == "failed"


def test_a_settings_file_that_cannot_be_read_is_not_the_owners_word_so_their_step_is_not_the_asking(tmp_path):
    from june_server.research import started_by_owner
    from june_server.state import _their_tap

    state = make_state(tmp_path)
    autonomy = state.gate.sentinel.autonomy
    autonomy.problem = "autonomy.json can't be read (ValueError)"  # what a bad file leaves: groups that were Just do it ask
    seen = {kind: state.gate.sentinel.check_now(kind, "x") for kind in ("reminder.write", "browser.navigate")}
    assert all(d.verdict == "ask" and d.rule != "setting" for d in seen.values())
    for decision in seen.values():
        assert asyncio.run(started_by_owner(decision)) is None and asyncio.run(_their_tap(decision)) is None

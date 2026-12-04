"""A Desk task that gave up waiting for you ends ``failed`` and says so (issue 581).

It used to end ``done``: the model was told "They didn't take over in time. Stop, and say in your summary what you
needed", wrote its summary, and the task finished like any other, with a push that said June finished a task. The card
that asked for you went away with the wait and nothing told you. Now a task that stopped waiting for you in the browser,
or for your OK on a purchase card, ends ``failed`` after its summary, and June says once in the chat that she stopped
waiting. A card you turned down is your answer, not a wait that ran out, and ends as before.
"""

from __future__ import annotations

import datetime as dt

import pytest

from helpers import until
from june_server import browser as browser_module
from june_server import state as state_module
from test_browser import approve, browsing, call as tool_call, fake_browser, tool_soon, yes  # noqa: F401 (browsing is a fixture)
from test_desk_real import events, new_task, status
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_places_and_notes import real_with_model  # noqa: F401 (fixture)
from test_real_server import frozen, real, real_settings, start  # noqa: F401 (fixtures)
from test_skills import call

pytestmark = pytest.mark.timeout(40)  # a task that waits for ever fails here in seconds, not in a minute


def chat(client) -> list[str]:
    return [message["text"] for message in client.get("/v1/chat/messages").json() if message["role"] == "june"]


def ended(client, task_id) -> str:
    return until(lambda: status(client, task_id) in ("done", "failed") and status(client, task_id))


def test_a_task_nobody_helped_in_the_browser_ends_failed_and_june_says_so(real_with_model, fake_model, monkeypatch):
    client = real_with_model
    monkeypatch.setattr(browser_module, "WAIT_STEP", 0.02)
    monkeypatch.setattr(state_module, "wait_ends", lambda now, seconds, quiet: now + dt.timedelta(seconds=0.3))
    june, fake = fake_browser(client)
    monkeypatch.setattr(june.notifier, "remind_browser", lambda ends: None)
    fake_model.replies += [
        call("browser_ask_for_help", note="Solve the captcha so I can continue"),
        "I could not finish: the captcha needed you and nobody was there",
    ]
    task = new_task(client, "Open the shop's order page and check the status.")
    assert ended(client, task["id"]) == "failed"  # it ended "done" before
    summary = [data for name, data in events(client, task["id"]) if name == "message"]
    assert len(summary) == 1 and "captcha" in summary[0]["text"]  # its own words stay: they say what it needed
    assert events(client, task["id"])[-1] == ("status", {"status": "failed"})
    assert "They didn't take over in time" in fake_model.calls[1]["messages"][-1]["content"]
    assert june.browser.state == "idle"  # the card that asked for you is gone ...
    assert [c["id"] for c in client.get("/v1/today").json()["cards"] if c["id"] == "card_browser"] == []
    assert chat(client).count("I stopped waiting for you in the browser, so “Disk check” ended without finishing.") == 1  # ... and you are told


def test_a_task_you_handed_the_browser_back_to_still_ends_done_and_says_nothing(real_with_model, fake_model, monkeypatch):
    client = real_with_model
    monkeypatch.setattr(browser_module, "WAIT_STEP", 0.02)
    june, fake = fake_browser(client)
    fake_model.replies += [call("browser_ask_for_help", note="Solve the captcha"), "done after the captcha"]
    task = new_task(client, "Open the report")
    until(lambda: status(client, task["id"]) == "needs_you")
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    assert ended(client, task["id"]) == "done"
    assert not [text for text in chat(client) if "stopped waiting" in text]


def parked_run(browsing, monkeypatch):
    """A Desk task for the tools below, with a card that waits only a moment."""
    client, june, fake = browsing
    fake.card_field = True  # a page with a card field: the click is a spending step June may ask about, not one she hands over
    monkeypatch.setattr(state_module, "BROWSER_HELP_WAIT", 0.3)
    run = june.tasks._new("Buy the lamps", "local", "test-model")
    turn = {"run": run, "task": run.task.id}
    return client, june, fake, run, turn


def test_a_purchase_card_nobody_answers_is_a_task_that_gave_up(browsing, monkeypatch):
    client, june, fake, run, turn = parked_run(browsing, monkeypatch)
    client.portal.call(june._use_tool, tool_call("browser_open", url="https://shop.example"), "asked", yes, turn)
    result, *_ = client.portal.call(
        june._use_tool, tool_call("browser_click", ref="e2", amount="42.50", currency="USD", why="Two lamps"), "asked", yes, turn
    )
    assert result.startswith("It didn't happen (expired)")
    assert run.gave_up == "your OK" and fake.clicked == []
    assert chat(client).count("I stopped waiting for your OK, so “Buy the lamps” ended without finishing.") == 1


def test_a_purchase_card_you_turned_down_is_an_answer_and_not_a_wait_that_ran_out(browsing, monkeypatch):
    client, june, fake, run, turn = parked_run(browsing, monkeypatch)
    monkeypatch.setattr(state_module, "BROWSER_HELP_WAIT", 20.0)
    client.portal.call(june._use_tool, tool_call("browser_open", url="https://shop.example"), "asked", yes, turn)
    pending = client.portal.start_task_soon(
        june._use_tool, tool_call("browser_click", ref="e2", amount="42.50", currency="USD", why="Two lamps"), "asked", yes, turn
    )
    try:
        proposal = until(lambda: [p for p in client.get("/v1/proposals").json() if p["id"].startswith("prop_web_")])[0]
        client.post(f"/v1/proposals/{proposal['id']}", json={"decision": "deny", "revision": proposal["revision"]})
        result, *_ = pending.result(timeout=10)
    finally:
        pending.cancel()
    assert result.startswith("It didn't happen (denied)")
    assert run.gave_up == "" and not [text for text in chat(client) if "stopped waiting" in text]


def test_a_task_says_once_that_it_gave_up_however_many_waits_ran_out(browsing, monkeypatch):
    client, june, fake, run, turn = parked_run(browsing, monkeypatch)
    june._gave_up(run, "you in the browser")
    june._gave_up(run, "your OK")
    june._gave_up(None, "your OK")  # a chat turn has no task to end
    assert run.gave_up == "you in the browser"
    told = [text for text in chat(client) if "stopped waiting" in text]
    assert told == ["I stopped waiting for you in the browser, so “Buy the lamps” ended without finishing."]

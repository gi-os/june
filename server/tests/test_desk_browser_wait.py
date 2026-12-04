"""A Desk task that needs you in June's browser waits for you (issue 410, part 3): up to a limit you set, past your quiet
hours, with one reminder, instead of failing after 15 minutes."""

import asyncio
import contextlib
import dataclasses
import datetime as dt

import pytest

from helpers import until
from june_server import clock
from june_server import gate as gate_module
from june_server import state as state_module
from june_server.config import BrowserSettings, load_settings
from june_server.config_types import ConfigError
from june_server.push import BROWSER_REMINDER, Quiet, remind_at, wait_ends
from test_browser import browsing, call, yes  # noqa: F401 (fixture)
from test_grants import SHOP, door
from test_push import at, fake, june, key, now, phone, push_settings, sweep  # noqa: F401 (fixtures)

QUIET = Quiet(**{"from": "22:00", "to": "07:00"})
HOURS = 3600.0


def day(offset: int, time: str) -> dt.datetime:
    """A moment for the pure functions below: never compared with the real clock."""
    return clock.at(dt.date(2027, 3, 8) + dt.timedelta(days=offset), time)


def test_the_wait_ends_after_the_hours_you_set():
    assert wait_ends(day(0, "09:00"), 12 * HOURS, QUIET) == day(0, "21:00")
    assert wait_ends(day(0, "15:00"), 12 * HOURS, None) == day(1, "03:00")


def test_a_wait_that_would_end_in_your_quiet_hours_ends_an_hour_after_them():
    assert wait_ends(day(0, "15:00"), 12 * HOURS, QUIET) == day(1, "08:00")  # 03:00 is in them
    assert wait_ends(day(0, "11:00"), 12 * HOURS, QUIET) == day(1, "08:00")  # 23:00 is too, before midnight
    early = Quiet(**{"from": "01:00", "to": "06:00"})
    assert wait_ends(day(0, "15:00"), 12 * HOURS, early) == day(1, "07:00")
    assert wait_ends(day(0, "15:00"), 12 * HOURS, Quiet(**{"from": "09:00", "to": "09:00"})) == day(1, "03:00")  # no quiet hours


def test_one_reminder_an_hour_before_or_halfway_through_a_short_wait():
    assert remind_at(day(0, "15:00"), day(1, "08:00")) == day(1, "07:00")
    assert remind_at(day(0, "15:00"), day(0, "16:00")) == day(0, "15:30")


def test_the_limit_stays_between_a_quarter_hour_and_a_day():
    assert BrowserSettings().wait_for_you == 12 * HOURS
    assert BrowserSettings(wait_for_you_hours=0.01).wait_for_you == 0.25 * HOURS
    assert BrowserSettings(wait_for_you_hours=100).wait_for_you == 24 * HOURS
    with pytest.raises(ConfigError, match="wait_for_you_hours accepts only a number"):
        BrowserSettings(wait_for_you_hours=float("nan"))  # never a wait that can't end


@pytest.mark.parametrize("value", ["nan", "inf", "0", "-3", '"soon"', "true"])
def test_a_wait_that_isnt_a_number_of_hours_stops_the_server_at_startup(tmp_path, value):
    config = tmp_path / "june.local.toml"
    config.write_text(f"[browser]\nwait_for_you_hours = {value}\n")
    with pytest.raises(ConfigError, match="wait_for_you_hours") as refused:
        load_settings(config)
    assert "\n" not in str(refused.value)
    config.write_text("[browser]\nwait_for_you_hours = 6\n")
    assert load_settings(config).browser.wait_for_you == 6 * HOURS


@pytest.fixture
def parked(browsing, monkeypatch):
    """A short wait and a reminder soon, so a test sees a parked task go on, give up and remind."""
    client, june_state, fake_browser = browsing
    reminded: list[dt.datetime] = []
    monkeypatch.setattr(state_module, "wait_ends", lambda now, seconds, quiet: now + dt.timedelta(seconds=30))
    monkeypatch.setattr(state_module, "remind_at", lambda now, ends: now + dt.timedelta(seconds=0.05))
    monkeypatch.setattr(june_state.notifier, "remind_browser", lambda ends: reminded.append(ends))
    return client, june_state, fake_browser, reminded


def test_a_desk_task_parks_and_goes_on_when_you_hand_back(parked):
    client, june_state, fake_browser, reminded = parked
    run = june_state.tasks._new("Book a table for Friday", "local", "test-model")
    pending = client.portal.start_task_soon(
        june_state._use_tool, call("browser_ask_for_help", note="Tick the box", reason="person_check"), "asked", yes, {"run": run}
    )
    try:
        until(lambda: june_state.browser.state == "needs_you")
        task = next(t for t in client.get("/v1/tasks").json() if t["id"] == run.task.id)
        assert task["status"] == "needs_you" and task["waiting_for"] == "browser"
        assert dt.datetime.fromisoformat(task["until"]) > dt.datetime.fromisoformat(task["updated_at"])
        assert ("status", {"status": "needs_you", "waiting_for": "browser", "until": task["until"]}) in run.events
        until(lambda: len(reminded) == 1)  # one reminder, before it gives up
        client.portal.call(june_state.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back. The page now:")
    assert run.events[-1] == ("status", {"status": "working"})
    task = next(t for t in client.get("/v1/tasks").json() if t["id"] == run.task.id)
    assert "waiting_for" not in task and "until" not in task
    assert len(reminded) == 1


def test_a_parked_task_nobody_helps_gives_up_at_its_time(parked, monkeypatch):
    client, june_state, fake_browser, reminded = parked
    monkeypatch.setattr(state_module, "wait_ends", lambda now, seconds, quiet: now + dt.timedelta(seconds=0.2))
    result, *_ = client.portal.call(june_state._use_tool, call("browser_ask_for_help", note="Enter the code"), "asked", yes)
    assert result.startswith("They didn't take over in time")
    assert june_state.browser.state == "idle"


def test_a_wait_that_cant_be_worked_out_asks_for_nothing(parked, monkeypatch):
    client, june_state, fake_browser, reminded = parked

    def broken(now, seconds, quiet):
        raise ValueError("no wait")

    monkeypatch.setattr(state_module, "wait_ends", broken)
    with contextlib.suppress(Exception):
        client.portal.call(june_state._use_tool, call("browser_ask_for_help", note="Enter the code"), "asked", yes)
    assert june_state.browser.state != "needs_you" and june_state.browser.help is None  # no request left without a task


def test_the_wait_comes_from_your_settings(parked, monkeypatch):
    client, june_state, fake_browser, reminded = parked
    asked: list[float] = []
    monkeypatch.setattr(state_module, "wait_ends", lambda now, seconds, quiet: asked.append(seconds) or now + dt.timedelta(seconds=0.1))
    client.portal.call(june_state._use_tool, call("browser_ask_for_help", note="Enter the code"), "asked", yes)
    assert asked == [june_state.settings.browser.wait_for_you]


# --- coming back cold (security read, point 3) ---


def test_a_task_that_waited_comes_back_cold(parked):
    client, june_state, fake_browser, reminded = parked
    run = june_state.tasks._new("Book a table for Friday", "local", "test-model")
    task = run.task.id
    turn = {"run": run, "task": task, "owner_said": "Book a table on shop.example"}
    june_state.grants.add(kind="browser.click", target=SHOP, mode="task", task_id=task)  # given before the wait
    pending = client.portal.start_task_soon(
        june_state._use_tool, call("browser_ask_for_help", note="Enter the code", reason="one_time_code"), "asked", yes, turn
    )
    try:
        until(lambda: june_state.browser.state == "needs_you")
        assert task not in june_state.gate.cold_tasks
        client.portal.call(june_state.browser.your_input, {"type": "hand_back"})
        pending.result(timeout=5)
    finally:
        pending.cancel()
    assert june_state.grants.covering("browser.click", SHOP, task=task) is None  # its grants from before aren't used
    assert task in june_state.gate.cold_tasks and june_state.gate.tainted(turn)  # it asks, and has read outside text


def test_a_task_that_came_back_cold_asks_before_it_sends_or_spends(tmp_path):
    door_, grants, _ = door(tmp_path)
    until_later = (dt.datetime.now(dt.UTC) + dt.timedelta(days=5)).isoformat()
    grants.add(kind="browser.submit", target=SHOP, mode="task", task_id="task_1")
    grants.add(kind="browser.click", target=SHOP, mode="until", until=until_later)  # standing: not the task's own
    turn = {"task": "task_1", "owner_said": "send the form on the shop"}

    async def main():
        rule = lambda kind: door_.check(kind, SHOP, turn=turn, ask_anyway=True, says="")  # noqa: E731
        before = [(await rule("browser.submit")).rule, (await rule("browser.click")).rule]
        door_.cold("task_1")
        # A click on a button that sends a form is checked as a click: after the wait no grant may cover it.
        after = [await door_.check(kind, SHOP, turn=turn, says="") for kind in ("browser.submit", "browser.click", "browser.type")]
        reading = await door_.check("browser.navigate", SHOP, turn=turn, says="")
        door_.thawed("task_1")
        return before, after, reading, (await rule("browser.click")).rule

    before, after, reading, thawed = asyncio.run(main())
    assert before == ["grant", "grant"]
    assert all(decision.needs_approval and decision.rule != "grant" for decision in after)  # sending always asks
    assert not reading.needs_approval  # going to a page sends nothing: it doesn't ask for that
    assert thawed == "grant"  # the task is over
    assert {"purchase", "payment", "browser.checkout", "app.spend", "mail.send", "message.send", "browser.submit", "browser.click",
            "browser.type", "mcp.call", "app.change"} <= gate_module.COLD_ASKS


# --- the reminder push ---


def test_one_reminder_goes_out_and_waits_out_quiet_hours(phone, fake, now):
    browser = june(phone).browser
    browser.ask_for_help("shop.example is checking for a person", "person_check", "shop.example")
    sweep(phone)
    assert len(fake.pushes) == 1
    now["now"] = at(23, 0)  # quiet hours: the reminder waits
    june(phone).notifier.remind_browser(at(8, 0, day=3))
    sweep(phone)
    assert len(fake.pushes) == 1
    now["now"] = at(7, 5, day=3)
    sweep(phone)
    sweep(phone)
    assert [p.body["aps"]["alert"] for p in fake.pushes[1:]] == [
        {"title": "shop.example is checking for a person", "body": "Still waiting. The task stops at 8:00 AM."}
    ]
    assert fake.pushes[1].body["june"]["link"] == "june://browser" and fake.pushes[1].body["june"]["card_id"] == "card_browser"


def test_the_reminder_is_under_the_hourly_ceiling_too(phone, fake, now):
    browser = june(phone).browser
    for number in range(3):
        browser._set("idle", None)
        until(lambda: not june(phone).notifier.store.sent("card_browser"))
        browser.ask_for_help(f"site{number}.example is checking for a person", "person_check", f"site{number}.example")
        sweep(phone)
    june(phone).notifier.remind_browser(at(18, 0))  # the third one's task still waits: its reminder would be a fourth
    sweep(phone)
    assert len(fake.pushes) == 3 and all("Still waiting" not in (p.body["aps"]["alert"].get("body") or "") for p in fake.pushes)


def test_the_reminder_ends_with_the_request(phone, fake, now):
    browser = june(phone).browser
    now["now"] = at(23, 0)  # quiet hours: the request and its reminder both wait
    browser.ask_for_help("Enter the code", "one_time_code", "shop.example")
    june(phone).notifier.remind_browser(at(8, 0, day=3))
    sweep(phone)
    assert fake.pushes == []
    browser._set("idle", None)  # you looked, and June went on
    now["now"] = at(7, 30, day=3)
    sweep(phone)
    assert fake.pushes == []  # nothing is left to remind you of

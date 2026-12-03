"""Daily token budgets for chat, tasks and calls on a Claude brain (budgets.py), and nothing on a model at home."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt

import pytest

from fake_anthropic import KEY, fake_claude  # noqa: F401 (fixture)
from helpers import until
from june_server import budgets as budgets_module
from june_server import clock, doctor, home
from june_server.brain import ModelError
from june_server.budgets import PURPOSE, BudgetSpent, Budgets, metered, tokens_in
from june_server.claude import ClaudeBrain
from june_server.config import BudgetSettings, load_settings
from test_claude import claude_settings, collect, on_claude  # noqa: F401 (fixtures)
from test_desk_real import new_task, status as task_status
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)

SMALL = BudgetSettings(chat_daily_tokens=100, tasks_daily_tokens=200, calls_daily_tokens=0)


def ask(brain: ClaudeBrain, purpose: str | None):
    """One Claude call made while ``purpose`` says what it is for."""

    async def go():
        if purpose is None:
            return [item async for item in brain.turn([{"role": "user", "content": "hi"}])]

        @metered(purpose)
        async def inside():
            return [item async for item in brain.turn([{"role": "user", "content": "hi"}])]

        return await inside()

    return asyncio.run(go())


# --- the count ---------------------------------------------------------------------------------------------


def test_a_budget_counts_per_purpose_and_refuses_when_used_up(tmp_path):
    counted = Budgets(tmp_path / "budgets.json", SMALL)
    counted.check("chat")  # nothing used yet
    counted.spend("chat", 99)
    counted.check("chat")
    counted.spend("chat", 1)
    with pytest.raises(BudgetSpent) as stopped:
        counted.check("chat")
    said = str(stopped.value)
    assert "chat budget" in said and "100 tokens" in said and "midnight" in said and " in " in said and "chat_daily_tokens" in said
    assert isinstance(stopped.value, ModelError)  # chat, tasks and calls already show a ModelError as a model problem
    counted.check("tasks")  # another purpose has its own
    counted.spend("calls", 10**9)
    counted.check("calls")  # 0 turns a budget off
    counted.check(None)  # unmarked work (the background worker counts its own) is never refused here
    assert counted.snapshot() == {"chat": (100, 100), "tasks": (0, 200), "calls": (10**9, 0)}


def test_the_count_survives_a_restart_and_starts_again_tomorrow(tmp_path, monkeypatch):
    first = Budgets(tmp_path / "budgets.json", SMALL)
    first.spend("chat", 100)
    assert oct((tmp_path / "budgets.json").stat().st_mode & 0o777) == "0o600"
    assert Budgets(tmp_path / "budgets.json", SMALL).used("chat") == 100
    tomorrow = clock.today() + dt.timedelta(days=1)
    monkeypatch.setattr(clock, "today", lambda: tomorrow)
    assert Budgets(tmp_path / "budgets.json", SMALL).used("chat") == 0 and first.used("chat") == 0
    first.check("chat")


def test_a_count_file_that_cannot_be_read_starts_from_nothing(tmp_path):
    (tmp_path / "budgets.json").write_text("{ not json")
    assert Budgets(tmp_path / "budgets.json", SMALL).used("chat") == 0


def test_tokens_count_what_went_in_what_was_cached_and_what_came_out_but_not_cache_reads():
    usage = dataclasses.make_dataclass("Usage", ["input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"])(10, 5, 1000, 20)
    assert tokens_in(usage) == 35 and tokens_in(None) == 0


def test_the_defaults_are_set_and_a_typo_stops_the_server(tmp_path):
    defaults = BudgetSettings()
    assert (defaults.chat_daily_tokens, defaults.tasks_daily_tokens, defaults.calls_daily_tokens) == (400_000, 1_000_000, 150_000)
    config = tmp_path / "june.toml"
    config.write_text("[budgets]\nchat_daily_tokens = 5000\ncalls_daily_tokens = 0\n")
    loaded = load_settings(config).budgets
    assert (loaded.chat_daily_tokens, loaded.tasks_daily_tokens, loaded.calls_daily_tokens) == (5000, 1_000_000, 0)
    for bad in ('chat_daily_tokens = "lots"', "chat_daily_tokens = -1", "chat_daily_tokens = true"):
        config.write_text(f"[budgets]\n{bad}\n")
        with pytest.raises(ValueError):
            load_settings(config)


# --- the brain ----------------------------------------------------------------------------------------------


def test_claude_refuses_a_call_when_the_budget_is_used_up_and_counts_what_a_call_used(fake_claude, tmp_path):
    brain = ClaudeBrain(KEY, "claude-opus-5-5", base_url=fake_claude.url)
    brain.meter = Budgets(None, SMALL)
    ask(brain, "chat")
    spent = brain.meter.used("chat")
    assert spent > 0 and len(fake_claude.calls) == 1  # what the API said the call used
    brain.meter.spend("chat", 100)
    with pytest.raises(BudgetSpent):
        ask(brain, "chat")
    assert len(fake_claude.calls) == 1  # refused before anything was sent
    ask(brain, "tasks")  # a purpose with room
    ask(brain, None)  # unmarked work, as the background worker's, isn't counted or refused
    assert len(fake_claude.calls) == 3 and brain.meter.used("tasks") > 0


def test_a_brain_with_no_meter_is_never_refused(fake_claude):
    brain = ClaudeBrain(KEY, "claude-opus-5-5", base_url=fake_claude.url)
    assert brain.meter is None
    ask(brain, "chat")
    assert PURPOSE.get() is None  # and the mark is put back when the turn ends


# --- the server ---------------------------------------------------------------------------------------------


def test_chat_on_a_claude_server_is_refused_with_when_it_resets_and_counts_what_it_used(claude_settings, fake_claude, frozen):
    settings = dataclasses.replace(claude_settings, budgets=BudgetSettings(chat_daily_tokens=40))
    client = start(settings)
    try:
        state = client.app.state.june
        assert state.brain.meter is state.budgets
        first = client.post("/v1/chat/messages", json={"text": "hey"})
        assert "budget" not in first.text
        used = state.budgets.used("chat")
        assert used > 0 and state.budgets.used("tasks") == 0 and state.budgets.used("calls") == 0
        state.budgets.spend("chat", 40)
        calls = len(fake_claude.calls)
        second = client.post("/v1/chat/messages", json={"text": "and again"})
        assert "used today's chat budget on Claude" in second.text and "midnight" in second.text
        assert len(fake_claude.calls) == calls  # nothing went to Claude
    finally:
        client.__exit__(None, None, None)


def test_a_task_and_a_call_count_against_their_own_budgets(claude_settings, fake_claude, frozen):
    client = start(dataclasses.replace(claude_settings, budgets=BudgetSettings(chat_daily_tokens=10**6, tasks_daily_tokens=10**6, calls_daily_tokens=10**6)))
    try:
        state = client.app.state.june
        task = new_task(client, agent="claude")
        until(lambda: task_status(client, task["id"]) in ("done", "failed", "waiting"))
        assert state.budgets.used("tasks") > 0 and state.budgets.used("chat") == 0

        async def speak():
            return [piece async for piece in state.call_words("hello there")]

        client.portal.call(speak)
        assert state.budgets.used("calls") > 0
    finally:
        client.__exit__(None, None, None)


def test_a_model_at_home_is_never_counted_or_refused(real_settings, fake_model, fake_claude, frozen):
    from june_server.config import GpuSettings

    settings = dataclasses.replace(
        real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model", fast_model="test-fast"), budgets=BudgetSettings(chat_daily_tokens=1),
    )
    client = start(settings)
    try:
        state = client.app.state.june
        state.budgets.spend("chat", 10)  # even a used-up budget means nothing at home
        assert state.on_claude is False
        cloud = state.cloud_brain()  # Claude as the cloud agent next to a model at home
        assert cloud is not None and cloud.meter is None
        reply = client.post("/v1/chat/messages", json={"text": "hey"})
        assert "budget" not in reply.text
    finally:
        client.__exit__(None, None, None)


# --- june doctor --------------------------------------------------------------------------------------------


def doctor_for(tmp_path, provider: str, spent: int = 0):
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n[brain]\nprovider = "{provider}"\n[budgets]\nchat_daily_tokens = 100\n')
    settings = load_settings(config)
    Budgets(settings.server.data_dir / "budgets.json", settings.budgets).spend("chat", spent)
    return doctor.Doctor(home.load_view(config), None, settings)


def test_the_doctor_shows_what_was_used_today_on_a_claude_brain(tmp_path):
    line = doctor_for(tmp_path, "claude", 30).budgets()
    assert line.state == "ok" and "chat 30 of 100" in line.text and "tasks 0 of 1,000,000" in line.text and "midnight" in line.text


def test_the_doctor_warns_when_a_budget_is_used_up_and_says_how_to_raise_it(tmp_path):
    line = doctor_for(tmp_path, "claude", 100).budgets()
    assert line.state == "warn" and "chat_daily_tokens" in line.text and "[budgets]" in line.fix


def test_the_doctor_skips_budgets_on_a_model_at_home(tmp_path):
    line = doctor_for(tmp_path, "local").budgets()
    assert line.state == "skip" and "home" in line.text


def test_a_reply_that_was_cut_off_by_the_listener_still_counts_what_it_used(fake_claude):
    brain = ClaudeBrain(KEY, "claude-opus-5-5", base_url=fake_claude.url)
    brain.meter = Budgets(None, SMALL)

    async def go():
        @metered("calls")
        async def inside():
            stream = brain.turn([{"role": "user", "content": "hi"}])
            async for kind, _ in stream:
                if kind == "text":
                    break  # talked over: the reply is dropped half way
            await stream.aclose()

        await inside()

    asyncio.run(go())
    assert brain.meter.used("calls") > 0


def test_a_reply_closed_after_its_turn_ended_still_counts_against_what_it_was_for(fake_claude):
    brain = ClaudeBrain(KEY, "claude-opus-5-5", base_url=fake_claude.url)
    brain.meter = Budgets(None, SMALL)

    async def go():
        token = PURPOSE.set("tasks")
        stream = brain.turn([{"role": "user", "content": "hi"}])
        async for kind, _ in stream:
            if kind == "text":
                break
        PURPOSE.reset(token)  # the turn that started it is over...
        await stream.aclose()  # ...and the reply is closed afterwards

    asyncio.run(go())
    assert brain.meter.used("tasks") > 0 and brain.meter.used("chat") == 0

"""``june selftest``: June can do her job, not only answer /healthz (docs/self-repair.md, point 2)."""

import json

import pytest

from june_server import cli, selftest
from june_server.checks import Verdict
from june_server.selftest import BROKEN, CARRIED_ON, COMMAND, OK, OUTSIDE, SEEN, Line, Probe, ScriptedModel
from june_server.state import State
from test_local_model import fake_model  # noqa: F401 (fixture)

STEPS = ["started", "paired", "tool", "card", "approved", "ran"]


def config(tmp_path, *, provider="local", extra=""):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    path = tmp_path / "june.local.toml"
    path.write_text(
        f'[server]\ndata_dir = "{data}"\nport = 8799\n\n[brain]\nprovider = "{provider}"\n\n'
        f'[machines.gpu]\nbase_url = "http://127.0.0.1:9/v1"\nmain_model = "test-model"\n{extra}'
    )
    return path, data


def probe(**changes) -> tuple[Probe, list[str]]:
    """A probe where the server answers, the model answers, the turn passes and time only moves when waited."""
    said: list[str] = []
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    values = dict(
        say=said.append,
        healthy=lambda address, timeout: True,
        models_at=lambda url, timeout: ["test-model"],
        complete=lambda url, model, timeout: "",
        claude_answers=lambda key, model: Verdict(True),
        sleep=sleep,
        now=lambda: clock[0],
        turn=lambda p: Line("Turn", "ok", "stubbed"),
    )
    values.update(changes)
    return Probe(**values), said


def run(tmp_path, *argv, **changes) -> tuple[int, str]:
    path, _ = config(tmp_path) if not (tmp_path / "june.local.toml").exists() else (tmp_path / "june.local.toml", None)
    found, said = probe(**changes)
    code = selftest.run(["--config", str(path), *argv], found)
    return code, "\n".join(said)


# --- the exit status the updater acts on ------------------------------------------------------------


def test_everything_works(tmp_path):
    code, out = run(tmp_path)
    assert code == OK
    assert [line.split()[1] for line in out.splitlines()[1:-1]] == ["Config", "Server", "State", "Policy", "Model", "Turn"]
    assert all(line.startswith("ok") for line in out.splitlines()[1:-1])
    assert out.endswith("June can do her job.")


def test_a_server_that_never_answers_is_june_broken(tmp_path):
    code, out = run(tmp_path, "--wait", "30", healthy=lambda address, timeout: False)
    assert code == BROKEN
    assert "!!  Server   does not answer at http://127.0.0.1:8799 after 30 s" in out


def test_it_waits_for_a_server_that_is_starting(tmp_path):
    answers = iter([False, False, True])
    code, out = run(tmp_path, "--wait", "30", healthy=lambda address, timeout: next(answers))
    assert code == OK and "ok  Server   answers at http://127.0.0.1:8799" in out


@pytest.mark.parametrize(
    "changes, said",
    [
        (dict(models_at=lambda url, timeout: None), "the model server at http://127.0.0.1:9/v1 does not answer"),
        (dict(models_at=lambda url, timeout: ["another-model"]), "test-model is not loaded on the model server"),
        (dict(complete=lambda url, model, timeout: "no answer in 60 s"), "test-model did not answer: no answer in 60 s"),
    ],
)
def test_a_model_that_is_down_is_outside_june(tmp_path, changes, said):
    code, out = run(tmp_path, **changes)
    assert code == OUTSIDE  # the updater keeps the version: going back won't bring the model box up
    assert said in out and out.endswith("Going back to an older version won't help.")


def test_june_broken_wins_over_the_model_being_down(tmp_path):
    code, _ = run(tmp_path, models_at=lambda url, timeout: None, turn=lambda p: Line("Turn", "fail", "no"))
    assert code == BROKEN


def test_a_failed_turn_is_june_broken(tmp_path):
    code, out = run(tmp_path, turn=lambda p: Line("Turn", "fail", "June did not carry on after the approval"))
    assert code == BROKEN and "!!  Turn     June did not carry on" in out


def test_no_model_and_no_server_skip_their_checks(tmp_path):
    asked = []
    code, out = run(tmp_path, "--no-model", "--no-server", healthy=lambda *a: asked.append(a), models_at=lambda *a: asked.append(a))
    assert code == OK and asked == []
    assert "--  Model    not asked (--no-model)" in out and "--  Server   not looked at (--no-server)" in out


# --- settings -----------------------------------------------------------------------------------------------


def test_no_settings_is_june_broken(tmp_path, monkeypatch):
    monkeypatch.setattr(selftest, "resolve_config", lambda explicit: None)
    found, said = probe()
    assert selftest.run([], found) == BROKEN
    assert "!!  Config   no settings file found" in "\n".join(said)


def test_a_checkout_with_no_settings_tests_only_the_code(tmp_path, monkeypatch):
    monkeypatch.setattr(selftest, "resolve_config", lambda explicit: None)
    found, said = probe()
    assert selftest.run(["--no-server", "--no-model"], found) == OK
    out = "\n".join(said)
    assert "--  Config   no settings file, so only the code is tested" in out and "ok  Turn" in out


def test_settings_that_dont_read_are_june_broken(tmp_path):
    path = tmp_path / "june.local.toml"
    path.write_text("[brain]\nprovider = 'gpt'\n")
    found, said = probe()
    assert selftest.run(["--config", str(path)], found) == BROKEN
    assert "!!  Config   cannot read" in "\n".join(said)


# --- state files ----------------------------------------------------------------------------------------------


def test_a_state_file_that_doesnt_parse_is_named_never_shown(tmp_path):
    _, data = config(tmp_path)
    (data / "devices.json").write_text(json.dumps({"devices": []}))
    (data / "proposals.json").write_text('{"proposals": [{"canary-7f3a": ')  # cut off mid-write
    code, out = run(tmp_path)
    assert code == BROKEN
    assert f"!!  State    can't read proposals.json in {data}" in out
    assert "canary-7f3a" not in out


def test_a_bad_line_in_a_log_is_a_note(tmp_path):
    _, data = config(tmp_path)
    (data / "chat.jsonl").write_text('{"id": 1}\n{"id": 2, "te\n{"id": 3}\n')
    code, out = run(tmp_path)
    assert code == OK
    assert "ok  State    1 file read in" in out and "chat.jsonl has 1 line it skips" in out


def test_secrets_and_hidden_files_are_never_opened(tmp_path):
    _, data = config(tmp_path)
    (data / "secrets").mkdir()
    (data / "secrets" / "keys.json").write_text("not json")
    (data / ".changes.json").write_text("not json")
    code, out = run(tmp_path)
    assert code == OK and "0 files read" in out


def test_a_policy_file_the_gate_cannot_read_stops_june_and_says_so_apart_from_the_model(tmp_path):
    _, data = config(tmp_path)
    (data / "sentinel.json").write_text(json.dumps({"verdicts": {"mail.sendd": "allow"}}))
    code, out = run(tmp_path)
    assert code == OUTSIDE  # going back to an older version doesn't fix a file
    assert "!!  Policy   sentinel.json isn't valid (verdicts: 'mail.sendd' is not a kind of action June knows), so June does nothing, reading included, until it's fixed" in out
    assert "ok  Model" in out and "ok  State" in out  # the model is fine: that's not what stops her
    assert out.endswith("June's policy file stops her, reading included. Going back to an older version won't help: fix the file.")


def test_a_policy_file_that_is_not_json_is_the_policy_line_not_the_state_line(tmp_path):
    _, data = config(tmp_path)
    (data / "sentinel.json").write_text("{not json")
    code, out = run(tmp_path)
    assert code == OUTSIDE and "ok  State" in out and "!!  Policy   sentinel.json isn't valid" in out


def test_a_paused_june_is_a_note(tmp_path):
    _, data = config(tmp_path)
    (data / "sentinel.json").write_text(json.dumps({"profile": "default"}))
    (data / "paused.json").write_text(json.dumps({"since": "", "by": "owner", "reason": ""}))
    code, out = run(tmp_path)
    assert code == OK and "??  Policy   sentinel.json reads. June is paused: reading works, nothing else" in out


def test_no_policy_file_is_the_defaults(tmp_path):
    code, out = run(tmp_path)
    assert code == OK and "ok  Policy   no policy file, so the defaults" in out


def test_a_missing_data_folder_is_june_broken(tmp_path):
    _, data = config(tmp_path)
    data.rmdir()
    code, out = run(tmp_path)
    assert code == BROKEN and f"!!  State    no data folder at {data}" in out


# --- the model ---------------------------------------------------------------------------------------------------


def test_slow_switches_the_server_saw_are_a_note_with_the_fix_not_a_failure(tmp_path):
    _, data = config(tmp_path)
    at = __import__("datetime").datetime.now().astimezone().isoformat()
    (data / "brain.json").write_text(json.dumps({"switches": [{"at": at, "from": "fast", "to": "test-model", "seconds": 56.2}]}))
    code, out = run(tmp_path)
    assert code == OK
    assert "??  Models   the first answer after a switch of models took up to 56 s (once in 7 days)" in out
    assert out.splitlines()[-3].endswith("Fix: keep both models loaded on the model server, or set fast_model to the same model as main_model in [machines.gpu]")


def test_a_slow_first_answer_is_named(tmp_path):
    path, _ = config(tmp_path)
    found, said = probe()
    found.complete = lambda url, model, timeout: found.sleep(30) or ""
    assert selftest.run(["--config", str(path)], found) == OK
    assert "ok  Model    test-model answers at http://127.0.0.1:9/v1 (30.0 s, slow: the model server was probably loading it)" in said


def test_the_model_check_asks_for_one_short_answer(fake_model):  # noqa: F811
    assert selftest._complete(fake_model.url, "test-model", 5) == ""
    sent = fake_model.calls[-1]
    assert sent["model"] == "test-model" and sent["max_tokens"] == 8 and sent["stream"] is False


def test_a_model_server_that_is_not_there(tmp_path):
    assert selftest._complete("http://127.0.0.1:9/v1", "test-model", 2).startswith("no answer")


def test_claude_is_asked_and_its_key_never_shown(tmp_path):
    key = "test-key-selftest-zq9x"
    keyfile = tmp_path / "anthropic_key"
    keyfile.write_text(key)
    keyfile.chmod(0o600)
    config(tmp_path, provider="claude", extra=f'\n[claude]\napi_key_file = "{keyfile}"\n')
    asked = []
    code, out = run(tmp_path, claude_answers=lambda k, model: asked.append(k) or Verdict(False, "no credit"))
    assert asked == [key] and code == OUTSIDE
    assert "!!  Model    Claude did not answer: no credit" in out and key not in out and key[-4:] not in out


def test_claude_is_asked_with_the_chat_model_however_the_provider_is_written(tmp_path):
    keyfile = tmp_path / "anthropic_key"
    keyfile.write_text("test-key-selftest-zq9x")
    keyfile.chmod(0o600)
    # "Claude", with a model server set too: the server reads it as Claude, so the self-test must as well.
    config(tmp_path, provider="Claude", extra=f'\n[claude]\napi_key_file = "{keyfile}"\ndefault_model = "chat-model"\nfast_model = "call-model"\n')
    asked, looked = [], []
    code, out = run(tmp_path, claude_answers=lambda k, model: asked.append(model) or Verdict(True), models_at=lambda *a: looked.append(a))
    assert code == OK and asked == ["chat-model"] and looked == []
    assert "ok  Model    Claude answers (chat-model)" in out


# --- the turn -----------------------------------------------------------------------------------------------------


def test_the_scripted_model_takes_the_same_turn_every_time():
    model = ScriptedModel()
    tools = [{"type": "function", "function": {"name": "list_files"}}]
    assert model.reply({"messages": [{"role": "user", "content": "hi"}]}) == "ok"  # a title, a summary
    first = model.reply({"tools": tools, "messages": [{"role": "user", "content": "hi"}]})
    assert first["tool_calls"][0]["function"]["name"] == "list_files"
    assert model.reply({"tools": tools, "messages": [{"role": "tool", "content": "No folder ."}]}) == "I can't see my workspace."
    second = model.reply({"tools": tools, "messages": [{"role": "tool", "content": f"{SEEN}\n"}]})
    assert json.loads(second["tool_calls"][0]["function"]["arguments"])["command"] == COMMAND
    assert model.reply({"tools": tools, "messages": [{"role": "tool"}, {"role": "tool"}]}) == "The card is up."
    model.approved = True
    assert model.reply({"messages": []}) == CARRIED_ON
    model._server.server_close()


def turn(**changes):
    steps: list[str] = []
    found, _ = probe(progress=steps.append, turn_seconds=120, carry_on_seconds=10, **changes)
    found.now = __import__("time").monotonic  # the real turn needs real time
    found.sleep = __import__("time").sleep
    return selftest.turn(found), steps


def test_the_turn_runs_a_tool_raises_a_card_and_runs_it_when_approved():
    line, steps = turn()
    assert steps[: len(STEPS)] == STEPS, line.text


@pytest.mark.xfail(
    strict=True,
    reason="An approved command in chat never wakes June (state.py _run_command has no _carry_on). "
    "The wake fix makes this pass: whoever merges second removes this mark.",
)
def test_the_turn_passes_when_june_carries_on_after_the_approval():
    line, steps = turn()
    assert line.state == "ok" and steps == [*STEPS, "carried on"], line.text


def test_the_turn_passes_once_june_carries_on_after_the_approval(monkeypatch):
    """What the wake fix does, done here by hand: the approved command wakes June when it ends."""
    original = State._run_command

    async def waking(self, command, why, folder="", approver=None, turn=None):
        said = await original(self, command, why, folder, approver, turn)
        if (proposal := said[3]) is not None:
            action = self.proposals._actions[proposal.id]

            async def run_then_wake():
                done = await action()
                self._carry_on("make a file")
                return done

            self.proposals._actions[proposal.id] = run_then_wake
        return said

    monkeypatch.setattr(State, "_run_command", waking)
    line, steps = turn()
    assert line.state == "ok" and steps == [*STEPS, "carried on"], line.text
    assert line.text.startswith("a tool, an approval, the command and June carrying on, in ")


def test_the_turn_catches_a_june_that_never_raises_the_card(monkeypatch):
    async def no_card(self, command, why, folder="", approver=None, turn=None):
        return "Done.", None, None, None

    monkeypatch.setattr(State, "_run_command", no_card)
    line, steps = turn()
    assert line == Line("Turn", "fail", "June did not raise an approval card for the command")
    assert steps == ["started", "paired", "tool"]


def test_the_turn_catches_a_listing_that_does_not_show_the_workspace(monkeypatch):
    monkeypatch.setattr("june_server.state.list_files", lambda *args, **kwargs: "No folder .")
    line, steps = turn()
    assert line == Line("Turn", "fail", "June's workspace listing did not show the file the self-test put there")
    assert steps == ["started", "paired"]


def test_the_turn_catches_a_june_that_cannot_be_built(monkeypatch):
    def broken(settings):
        raise RuntimeError("a bad default")

    monkeypatch.setattr("june_server.app.create_app", broken)
    line, steps = turn()
    assert line == Line("Turn", "fail", "June could not be built: RuntimeError: a bad default") and steps == []


# --- the command ---------------------------------------------------------------------------------------------------


def test_june_selftest_is_a_command(monkeypatch, capsys):
    monkeypatch.setattr(selftest, "run", lambda argv: OUTSIDE)
    with pytest.raises(SystemExit) as stopped:
        cli.june(["selftest", "--no-model"])
    assert stopped.value.code == OUTSIDE  # the updater reads 2 as "keep this version"
    cli.june(["--help"])
    assert "june selftest" in capsys.readouterr().out

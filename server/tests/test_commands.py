"""Commands June runs on the home server: basics at once, anything else after your approval."""

import pytest

from helpers import until
from june_server import commands as commands_module
from june_server.commands import Commands
from test_chat import send
from test_local_model import fake_model, model_chat  # noqa: F401 (fixtures)
from test_skills import call


@pytest.mark.parametrize(
    "command",
    ["df -h", "uptime", "uptime && df -h", "ls", "ls -la notes", "cat notes/today.md", "ps aux", "ping -c 3 example.com", "pmset -g", "echo hi"],
)
def test_read_only_basics_run_at_once(tmp_path, command):
    assert Commands(tmp_path).is_safe(command)


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf notes",  # not on the list
        "brew upgrade",
        "cat /etc/hosts",  # outside the workspace
        "cat ~/.ssh/id_ed25519",
        "ls ../../",
        "echo hi; rm notes",  # chaining
        "uptime && rm -rf notes",  # a chain with one unsafe part
        "uptime &&",
        "echo $(whoami)",
        "cat notes > copy",
        "ping example.com",  # no count: could run forever
        "ping -c 500 example.com",
        "pmset sleepnow",
        "",
        "echo 'unclosed",
    ],
)
def test_anything_else_asks_first(tmp_path, command):
    assert not Commands(tmp_path).is_safe(command)


def test_a_command_runs_in_the_workspace_with_a_time_limit(tmp_path, monkeypatch):
    commands = Commands(tmp_path / "workspace")
    assert commands.run("pwd", shell=True) == (0, str((tmp_path / "workspace").resolve()))
    monkeypatch.setattr(commands_module, "TIMEOUT_SECONDS", 1)
    assert commands.run("sleep 5", shell=True) == (124, "stopped after 1 s")
    code, output = commands.run("yes | head -c 9000", shell=True)
    assert code == 0 and output.startswith("…") and len(output) == commands_module.MOST_OUTPUT + 1


def test_june_runs_a_basic_and_reads_the_output(model_chat, fake_model):
    fake_model.replies += [call("run_command", command="echo plenty of room", why="check"), "plenty of room"]
    events = send(model_chat, text="how's the disk", agent="local")
    assert ("tool", {"summary": "ran echo plenty of room"}) in events
    assert "proposal" not in [name for name, _ in events]
    assert fake_model.calls[-1]["messages"][-1]["content"] == "exit 0\nplenty of room"


def test_anything_else_waits_for_your_approval(model_chat, fake_model):
    workspace = model_chat.app.state.june.commands.workspace
    fake_model.replies += [call("run_command", command="touch made-by-june.txt", why="Make a test file"), "card's up"]
    events = send(model_chat, text="make a file", agent="local")
    proposal = dict(events)["proposal"]
    assert (proposal["kind"], proposal["title"], proposal["status"]) == ("other", "Run a command on the home server", "waiting")
    assert proposal["details"] == [{"id": "command", "label": "Command", "value": "touch made-by-june.txt", "editable": False}]
    assert events[-1][1]["proposals"][0]["id"] == proposal["id"]
    assert not (workspace / "made-by-june.txt").exists()  # nothing yet

    decided = model_chat.post(f"/v1/proposals/{proposal['id']}", json={"decision": "approve", "revision": 1})
    assert decided.json()["status"] == "approved"
    until(lambda: model_chat.get(f"/v1/proposals/{proposal['id']}").json()["status"] == "done")
    assert (workspace / "made-by-june.txt").exists()


def test_a_denied_command_never_runs(model_chat, fake_model):
    workspace = model_chat.app.state.june.commands.workspace
    fake_model.replies += [call("run_command", command="touch nope.txt", why="Make a file"), "ok"]
    proposal = dict(send(model_chat, text="make a file", agent="local"))["proposal"]
    model_chat.post(f"/v1/proposals/{proposal['id']}", json={"decision": "deny", "revision": 1})
    assert model_chat.get(f"/v1/proposals/{proposal['id']}").json()["status"] == "denied"
    assert not (workspace / "nope.txt").exists()


def test_a_command_that_fails_says_so(model_chat, fake_model):
    fake_model.replies += [call("run_command", command="mkdir no-such-folder/inside", why="Make a folder"), "asked"]
    proposal = dict(send(model_chat, text="look", agent="local"))["proposal"]
    model_chat.post(f"/v1/proposals/{proposal['id']}", json={"decision": "approve", "revision": 1})
    until(lambda: model_chat.get(f"/v1/proposals/{proposal['id']}").json()["status"] == "failed")
    assert model_chat.get(f"/v1/proposals/{proposal['id']}").json()["result"].startswith("Exit ")


def test_a_safe_chain_runs_part_by_part(tmp_path):
    commands = Commands(tmp_path)
    assert commands.run("echo one && echo two", shell=False) == (0, "one\ntwo")
    code, output = commands.run("echo one && ls missing-folder && echo never", shell=False)
    assert code != 0 and output.startswith("one") and "never" not in output

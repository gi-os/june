"""June changing its own code (plan step 3): file tools, local git, and the change-my-code skill."""

import subprocess
from pathlib import Path

import pytest

from june_server import state as state_module
from june_server.app import create_app
from june_server.commands import Commands, list_files, read_file, write_file
from june_server.config import load_settings
from june_server.skills import SkillStore
from test_chat import send
from test_local_model import fake_model, model_chat  # noqa: F401 (fixtures)
from test_skills import WEEKLY, call


@pytest.mark.parametrize(
    "command", ["git status", "git diff", "git log --oneline -5", "git switch -c server/weather-card", "git add -A", 'git commit -m "Add a weather card"']
)
def test_local_git_runs_at_once(tmp_path, command):
    assert Commands(tmp_path).is_safe(command)


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push -u origin HEAD",
        "git pull --ff-only",
        "git clone https://github.com/gi-os/june.git june",
        "git -C /etc status",
        "git config user.name someone",
        "git remote add other https://example.com/x.git",
        "git add ../../elsewhere",
        "git status && git push",
        "gh pr create --fill",
    ],
)
def test_git_that_leaves_the_machine_asks_first(tmp_path, command):
    assert not Commands(tmp_path).is_safe(command)


def test_commands_run_in_a_folder_inside_the_workspace(tmp_path):
    commands = Commands(tmp_path)
    (tmp_path / "june").mkdir()
    assert commands.run("pwd", shell=True, folder="june") == (0, str((tmp_path / "june").resolve()))
    assert commands.folder("../elsewhere") is None and commands.folder("/etc") is None
    assert commands.run("pwd", shell=True, folder="missing")[0] == 2


@pytest.mark.parametrize("configured", [None, "1+sample[bot]@users.noreply.github.com"])
def test_june_commits_as_itself(tmp_path, monkeypatch, configured):
    monkeypatch.chdir(tmp_path)
    if configured:
        path = tmp_path / "june.toml"
        path.write_text(f'[server]\ngit_commit_email = "{configured}"\n')
        commands = create_app(load_settings(path)).state.june.commands
    else:
        commands = Commands(tmp_path)
    repo = commands.workspace / "repo"
    repo.mkdir(parents=True)
    assert commands.run(
        "git init -q && echo hi > a.txt && git add -A && git commit -qm first", shell=True, folder="repo"
    ) == (0, "")
    email = configured or "15931917+gi-os@users.noreply.github.com"
    assert commands.run("git log -1 --format=%an/%ae/%cn/%ce", shell=False, folder="repo") == (
        0, f"June/{email}/June/{email}",
    )
    checker = Path(__file__).resolve().parents[2] / "tools" / "privacy-check"
    checked = subprocess.run([checker, "HEAD"], cwd=repo, capture_output=True, text=True)
    assert (checked.returncode, checked.stdout, checked.stderr) == (0, "", "")


def test_file_tools_stay_in_the_workspace(tmp_path):
    assert write_file(tmp_path, "june/notes/idea.md", "# Idea\n") == "Wrote june/notes/idea.md (7 characters)."
    assert read_file(tmp_path, "june/notes/idea.md") == "# Idea\n"
    assert list_files(tmp_path, "june") == "notes/"
    assert write_file(tmp_path, "../outside.txt", "x") == "That path leaves the workspace."
    assert read_file(tmp_path, "/etc/hosts") == "That path leaves the workspace."
    assert write_file(tmp_path, "june/.git/config", "x") == "Leave .git alone; use git commands."
    assert read_file(tmp_path, "june/missing.md") == "No file june/missing.md."


def test_change_my_code_comes_with_the_server(tmp_path):
    store = SkillStore(tmp_path / "skills")
    skill = store.get("change-my-code")
    assert skill is not None and "pull request" in skill.instructions and "AGENTS.md" in skill.instructions
    assert "change-my-code" in [s.name for s in store.all()]
    assert store.archive("change-my-code") is False  # bundled: can't be put away, only replaced
    store.save(name="change-my-code", description="When they ask to change June", instructions="My own way.")
    assert store.get("change-my-code").instructions == "My own way."  # June's own wins


def test_june_reads_and_writes_files_in_chat(model_chat, fake_model, monkeypatch):
    # A clean turn: no pages in the prompt. The sample wiki's facts came from mail and texts, which taint a turn
    # that recalls them, and then this waits for a card (tests/test_taint.py).
    monkeypatch.setattr(state_module, "recall", lambda *args, **kwargs: [])
    fake_model.replies += [
        call("write_file", path="june/notes/idea.md", content="# Weather card\n"),
        call("read_file", path="june/notes/idea.md"),
        call("list_files", path="june/notes"),
        "wrote it down",
    ]
    events = send(model_chat, text="jot that idea down", agent="local")
    lines = [data["summary"] for name, data in events if name == "tool"]
    assert lines == ["wrote june/notes/idea.md", "read june/notes/idea.md", "looked in june/notes"]
    tool_results = [m["content"] for m in fake_model.calls[-1]["messages"] if m["role"] == "tool"]
    assert tool_results == ["Wrote june/notes/idea.md (15 characters).", "# Weather card\n", "idea.md"]


def test_an_approved_command_runs_in_its_folder(model_chat, fake_model):
    from helpers import until

    workspace = model_chat.app.state.june.commands.workspace
    (workspace / "june").mkdir(parents=True)
    fake_model.replies += [call("run_command", command="touch made-here.txt", why="Test", folder="june"), "card's up"]
    proposal = dict(send(model_chat, text="make it", agent="local"))["proposal"]
    assert {"id": "folder", "label": "In", "value": "june", "editable": False} in proposal["details"]
    model_chat.post(f"/v1/proposals/{proposal['id']}", json={"decision": "approve", "revision": 1})
    until(lambda: model_chat.get(f"/v1/proposals/{proposal['id']}").json()["status"] == "done")
    assert (workspace / "june" / "made-here.txt").exists()


def test_the_prompt_lists_change_my_code(model_chat, fake_model):
    send(model_chat, text="hey", agent="local")
    assert "- change-my-code: When they ask you to change" in fake_model.calls[-1]["messages"][0]["content"]


def test_weekly_fixture_still_imports():
    assert WEEKLY["name"] == "weekly-review"

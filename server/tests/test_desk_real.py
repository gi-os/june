"""Desk on a real server: tasks run by June's own tool loop, pausing for your approvals."""

import dataclasses

from helpers import until
from june_server import browser as browser_module
from june_server.config import GpuSettings
from test_browser import fake_browser
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_places_and_notes import real_with_model  # noqa: F401 (fixture)
from test_real_server import frozen, real, real_settings, start  # noqa: F401 (fixtures)
from test_skills import call


def new_task(client, prompt="Check the disk", agent="local"):
    response = client.post("/v1/tasks", json={"title": "Disk check", "agent_id": agent, "prompt": prompt})
    assert response.status_code == 200, response.text
    return response.json()


def status(client, task_id):
    return next(task for task in client.get("/v1/tasks").json() if task["id"] == task_id)["status"]


def events(client, task_id):
    return client.app.state.june.tasks.get(task_id).events


def test_the_agents_are_june_and_the_cloud_ones_arent_built(real_with_model):
    agents = {a["id"]: a for a in real_with_model.get("/v1/agents").json()}
    assert (agents["local"]["ready"], agents["local_fast"]["ready"]) == (True, True)
    assert (agents["claude"]["ready"], agents["claude_hard"]["ready"]) == (False, False)
    refused = real_with_model.post("/v1/tasks", json={"title": "x", "agent_id": "claude", "prompt": "x"})
    assert refused.status_code == 409


def test_without_a_model_no_agent_is_ready(real):
    assert {a["ready"] for a in real.get("/v1/agents").json()} == {False}
    assert real.get("/v1/tasks").json() == []  # no sample tasks either


def test_a_task_runs_to_done(real_with_model, fake_model):
    fake_model.replies += [call("search_memory", query="disk"), "checked. 22 GB free, nothing to do"]
    task = new_task(real_with_model)
    until(lambda: status(real_with_model, task["id"]) == "done")
    names = [name for name, _ in events(real_with_model, task["id"])]
    assert names == ["status", "step", "message", "status"]
    message = events(real_with_model, task["id"])[2][1]
    assert message["text"] == "checked. 22 GB free, nothing to do" and message["tools"] == [{"summary": "looked up disk"}]
    # The stream replays everything and ends with the task.
    streamed = real_with_model.get(f"/v1/tasks/{task['id']}/events").text
    assert streamed.count("event: ") == 4 and '"status":"done"' in streamed
    # Desk tasks may take many rounds; the prompt says so.
    assert "## This is a Desk task" in fake_model.calls[0]["messages"][0]["content"]


def test_a_task_waits_until_you_hand_back_the_browser(real_with_model, fake_model, monkeypatch):
    monkeypatch.setattr(browser_module, "WAIT_STEP", 0.02)
    june, fake = fake_browser(real_with_model)
    fake_model.replies += [call("browser_ask_for_help", note="Solve the captcha"), "done after the captcha"]
    task = new_task(real_with_model, "Open the report")
    until(lambda: status(real_with_model, task["id"]) == "needs_you")
    real_with_model.portal.call(june.browser.your_input, {"type": "tap", "x": 1, "y": 1})
    assert status(real_with_model, task["id"]) == "needs_you" and len(fake_model.calls) == 1
    real_with_model.portal.call(june.browser.your_input, {"type": "hand_back"})
    until(lambda: status(real_with_model, task["id"]) == "done")
    assert "They handed it back." in fake_model.calls[1]["messages"][-1]["content"]


def test_a_command_pauses_the_task_until_you_approve(real_with_model, fake_model):
    workspace = real_with_model.app.state.june.commands.workspace
    fake_model.replies += [call("run_command", command="touch made.txt", why="Make a test file"), "made it"]
    task = new_task(real_with_model, "make a test file")
    until(lambda: status(real_with_model, task["id"]) == "needs_you")
    approval = next(data for name, data in events(real_with_model, task["id"]) if name == "approval")
    assert (approval["title"], approval["command"]) == ("Make a test file", "touch made.txt")
    assert not (workspace / "made.txt").exists()
    assert real_with_model.post(f"/v1/tasks/{task['id']}/approvals/{approval['id']}", json={"decision": "approve"}).status_code == 204
    until(lambda: status(real_with_model, task["id"]) == "done")
    assert (workspace / "made.txt").exists()
    assert ("step", {"summary": "ran touch made.txt"}) in events(real_with_model, task["id"])
    assert fake_model.calls[-1]["messages"][-1]["content"].startswith("exit 0")


def test_a_denied_command_doesnt_run_and_june_is_told(real_with_model, fake_model):
    workspace = real_with_model.app.state.june.commands.workspace
    fake_model.replies += [call("run_command", command="touch nope.txt", why="Make a file"), "ok, left it"]
    task = new_task(real_with_model, "make a file")
    until(lambda: status(real_with_model, task["id"]) == "needs_you")
    approval = next(data for name, data in events(real_with_model, task["id"]) if name == "approval")
    real_with_model.post(f"/v1/tasks/{task['id']}/approvals/{approval['id']}", json={"decision": "deny"})
    until(lambda: status(real_with_model, task["id"]) == "done")
    assert not (workspace / "nope.txt").exists()
    assert fake_model.calls[-1]["messages"][-1]["content"].startswith("They said no.")


def test_a_written_file_is_a_change(real_with_model, fake_model):
    fake_model.replies += [call("write_file", path="notes/plan.md", content="one\ntwo\n"), "wrote the plan"]
    task = new_task(real_with_model, "write a plan")
    until(lambda: status(real_with_model, task["id"]) == "done")
    assert ("change", {"label": "notes/plan.md", "before": "new", "after": "2 lines"}) in events(real_with_model, task["id"])


def test_a_task_fails_cleanly_when_the_model_is_down(real_settings, frozen):
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url="http://127.0.0.1:9/v1", main_model="test-model"))
    client = start(settings)
    try:
        task = new_task(client)
        until(lambda: status(client, task["id"]) == "failed")
        message = next(data for name, data in events(client, task["id"]) if name == "message")
        assert "couldn't reach the model" in message["text"]
    finally:
        client.__exit__(None, None, None)


def test_tasks_outlast_a_restart(real_settings, fake_model, frozen):
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model"))
    first = start(settings)
    fake_model.replies += ["all good", call("run_command", command="touch later.txt", why="Later")]
    done = new_task(first, "quick one")
    until(lambda: status(first, done["id"]) == "done")
    waiting = new_task(first, "needs an ok")
    until(lambda: status(first, waiting["id"]) == "needs_you")
    first.__exit__(None, None, None)

    again = start(settings)
    try:
        assert status(again, done["id"]) == "done"
        assert '"text":"all good"' in again.get(f"/v1/tasks/{done['id']}/events").text
        # One that was waiting when June stopped says so, instead of hanging.
        assert status(again, waiting["id"]) == "failed"
        last = [data for name, data in events(again, waiting["id"]) if name == "message"][-1]
        assert last["text"] == "This stopped when June restarted. Start it again if you still need it."
    finally:
        again.__exit__(None, None, None)


def test_an_approval_shows_the_whole_command(real_with_model, fake_model):
    long_command = "echo " + "x" * 900 + " > made.txt"
    fake_model.replies += [call("run_command", command=long_command, why="Long one"), "asked"]
    task = new_task(real_with_model, "long")
    until(lambda: status(real_with_model, task["id"]) == "needs_you")
    approval = next(data for name, data in events(real_with_model, task["id"]) if name == "approval")
    assert approval["command"] == long_command  # exactly what would run


def test_a_command_too_long_to_read_isnt_asked_about(real_with_model, fake_model):
    fake_model.replies += [call("run_command", command="touch " + "x" * 3000, why="Huge"), "ok"]
    task = new_task(real_with_model, "huge")
    until(lambda: status(real_with_model, task["id"]) == "done")
    assert "approval" not in [name for name, _ in events(real_with_model, task["id"])]
    told = [m["content"] for m in fake_model.calls[-1]["messages"] if m["role"] == "tool"]
    assert told[0].startswith("That command is too long to ask about")


def test_a_malformed_file_call_doesnt_end_the_task(real_with_model, fake_model):
    broken = {"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": "[1, 2]"}}]}
    fake_model.replies += [broken, "tried again later"]
    task = new_task(real_with_model, "write")
    until(lambda: status(real_with_model, task["id"]) == "done")


def test_a_full_disk_doesnt_leave_a_task_hanging(real_with_model, fake_model, monkeypatch):
    def full(self, run):
        raise OSError("No space left on device")

    monkeypatch.setattr(type(real_with_model.app.state.june.tasks), "_save", full)
    fake_model.replies.append("done anyway")
    task = new_task(real_with_model, "quick")
    until(lambda: status(real_with_model, task["id"]) == "done")


def test_a_long_safe_command_still_runs(real_with_model, fake_model):
    names = " ".join(f"file{n}.txt" for n in range(400))  # well over 2000 characters, all read-only
    fake_model.replies += [call("run_command", command=f"ls {names}", why="Check"), "checked"]
    task = new_task(real_with_model, "check files")
    until(lambda: status(real_with_model, task["id"]) == "done")
    assert "approval" not in [name for name, _ in events(real_with_model, task["id"])]
    assert ("step", {"summary": f"ran ls {names}"[:64]}) in events(real_with_model, task["id"])

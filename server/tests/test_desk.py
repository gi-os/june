"""Desk: agents, tasks, the task event stream and approvals."""

import dataclasses

from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import empty, fails, ok
from june_server.app import create_app

NEW_TASK = {"title": "Tidy the downloads folder", "agent_id": "local", "prompt": "Sort files older than a month."}


def live_events(response):
    """Events from an open stream, one at a time, each checked on the way."""
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = []
    for line in response.iter_lines():
        assert line.isascii()
        if line:
            lines.append(line)
            continue
        event = contract.parse_event(lines)
        lines = []
        if event:
            name, data = event
            assert name in contract.TASK_EVENTS, f"unknown task event {name!r}"
            contract.check(data, contract.TASK_EVENTS[name], f"$<{name}>")
            yield event


def finished_events(client, task_id):
    """The whole stream of a task that is done or failed."""
    with client.stream("GET", f"/v1/tasks/{task_id}/events") as response:
        return list(live_events(response))


def follow_until_asked(client, task_id):
    """Read the stream until the task needs you; return the approval."""
    approval = None
    with client.stream("GET", f"/v1/tasks/{task_id}/events") as response:
        for name, data in live_events(response):
            if name == "approval":
                approval = data
            if (name, data) == ("status", {"status": "needs_you"}):
                break
    assert approval is not None
    return approval


def status_of(client, task_id):
    return next(task["status"] for task in client.get("/v1/tasks").json() if task["id"] == task_id)


def test_agents(client, settings):
    body = ok(client.get("/v1/agents"), [contract.AGENT])
    assert {agent["where"] for agent in body} == {"local", "cloud"}
    assert {agent["ready"] for agent in body} == {True, False}
    by_id = {agent["id"]: agent for agent in body}
    # The chat's `agent` values are agent ids.
    assert by_id["local"]["model"] == settings.gpu.main_model
    assert by_id["claude"]["model"] == settings.claude.default_model


def test_tasks(client):
    body = ok(client.get("/v1/tasks"), [contract.TASK])
    assert len(body) == 4
    agents = {agent["id"] for agent in client.get("/v1/agents").json()}
    assert {task["agent_id"] for task in body} <= agents


def test_sample_tasks_cover_every_status(settings):
    # With real pauses the "working" task is still working when we look.
    slow = dataclasses.replace(settings, sample_delay=30)
    with TestClient(create_app(slow), client=("127.0.0.1", 50000)) as client:
        token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPad"}).json()["token"]
        body = ok(client.get("/v1/tasks", headers={"Authorization": f"Bearer {token}"}), [contract.TASK])
    assert {task["status"] for task in body} == {"working", "needs_you", "done", "failed"}


def test_a_finished_task_replays_its_whole_story(client):
    done = next(task for task in client.get("/v1/tasks").json() if task["status"] == "done")
    events = finished_events(client, done["id"])
    assert events[0] == ("status", {"status": "working"})
    assert events[-1] == ("status", {"status": "done"})
    assert {"step", "message", "change"} <= {name for name, _ in events}

    failed = next(task for task in client.get("/v1/tasks").json() if task["status"] == "failed")
    assert finished_events(client, failed["id"])[-1] == ("status", {"status": "failed"})


def test_a_new_task_works_asks_and_finishes(client):
    task = ok(client.post("/v1/tasks", json=NEW_TASK), contract.TASK)
    assert (task["title"], task["agent_id"], task["status"]) == (NEW_TASK["title"], "local", "working")
    assert task["id"] in {listed["id"] for listed in client.get("/v1/tasks").json()}

    seen = []
    with client.stream("GET", f"/v1/tasks/{task['id']}/events") as response:
        for name, data in live_events(response):
            seen.append((name, data))
            if (name, data) == ("status", {"status": "needs_you"}):
                # The stream stays open while the task waits. Answer it.
                approval = next(data for name, data in seen if name == "approval")
                assert status_of(client, task["id"]) == "needs_you"
                empty(
                    client.post(
                        f"/v1/tasks/{task['id']}/approvals/{approval['id']}",
                        json={"decision": "approve"},
                    )
                )
    # The stream ended by itself, after the last status.
    assert seen[-1] == ("status", {"status": "done"})
    assert {name for name, _ in seen} == set(contract.TASK_EVENTS) - {"steer"}  # a steer comes only when you send one
    assert status_of(client, task["id"]) == "done"
    # Opening it again replays the same story.
    assert finished_events(client, task["id"]) == seen


def test_denying_finishes_without_the_change(client):
    waiting = next(task for task in client.get("/v1/tasks").json() if task["status"] == "needs_you")
    approval = follow_until_asked(client, waiting["id"])
    url = f"/v1/tasks/{waiting['id']}/approvals/{approval['id']}"
    empty(client.post(url, json={"decision": "deny"}))

    events = finished_events(client, waiting["id"])
    assert events[-1] == ("status", {"status": "done"})
    assert "change" not in {name for name, _ in events}
    # The same answer again is fine; a different one is too late.
    empty(client.post(url, json={"decision": "deny"}))
    fails(client.post(url, json={"decision": "approve"}), 409, "conflict")


def test_approvals_must_exist_and_be_a_decision(client):
    waiting = next(task for task in client.get("/v1/tasks").json() if task["status"] == "needs_you")
    approval = follow_until_asked(client, waiting["id"])
    fails(client.post(f"/v1/tasks/task_nope/approvals/{approval['id']}", json={"decision": "approve"}), 404, "not_found")
    fails(client.post(f"/v1/tasks/{waiting['id']}/approvals/apr_nope", json={"decision": "approve"}), 404, "not_found")
    fails(
        client.post(f"/v1/tasks/{waiting['id']}/approvals/{approval['id']}", json={"decision": "maybe"}),
        422,
        "invalid_request",
    )
    assert status_of(client, waiting["id"]) == "needs_you"


def test_a_task_needs_a_ready_agent_and_all_fields(client):
    fails(client.post("/v1/tasks", json={**NEW_TASK, "agent_id": "nobody"}), 422, "invalid_request")
    fails(client.post("/v1/tasks", json={**NEW_TASK, "agent_id": "claude_hard"}), 409, "conflict")
    fails(client.post("/v1/tasks", json={"title": "No prompt", "agent_id": "local"}), 422, "invalid_request")
    assert len(client.get("/v1/tasks").json()) == 4


def test_events_of_an_unknown_task(client):
    fails(client.get("/v1/tasks/task_nope/events"), 404, "not_found")


def test_stopping_a_task_ends_it_failed_with_a_last_step_that_says_so(client):
    task = ok(client.post("/v1/tasks", json=NEW_TASK), contract.TASK)
    stopped = ok(client.post(f"/v1/tasks/{task['id']}/stop", json={}), contract.TASK)
    assert stopped["status"] == "failed" and stopped["id"] == task["id"]
    events = finished_events(client, task["id"])  # the stream ends by itself: the task is over
    assert events[-1] == ("status", {"status": "failed"})
    assert events[-2][0] == "step" and "stopped" in events[-2][1]["summary"].lower()
    assert status_of(client, task["id"]) == "failed"
    again = ok(client.post(f"/v1/tasks/{task['id']}/stop", json={}), contract.TASK)  # an ended task is returned as it is
    assert again == stopped and finished_events(client, task["id"]) == events


def test_stopping_a_task_that_waits_for_an_ok_lets_the_ok_go(client):
    task = ok(client.post("/v1/tasks", json=NEW_TASK), contract.TASK)
    approval = follow_until_asked(client, task["id"])
    assert status_of(client, task["id"]) == "needs_you"
    ok(client.post(f"/v1/tasks/{task['id']}/stop"), contract.TASK)  # no body at all works too
    assert status_of(client, task["id"]) == "failed"
    if approval.get("proposal_id"):
        assert client.get(f"/v1/proposals/{approval['proposal_id']}").json()["status"] != "waiting"


def test_stopping_a_finished_task_changes_nothing(client):
    done = next(t for t in client.get("/v1/tasks").json() if t["status"] == "done")
    assert ok(client.post(f"/v1/tasks/{done['id']}/stop", json={}), contract.TASK) == done


def test_stopping_an_unknown_task_is_404(client):
    fails(client.post("/v1/tasks/task_nope/stop", json={}), 404, "not_found")

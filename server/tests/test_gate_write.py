"""``POST /gate/pause`` and ``POST /gate/resume``, and the ``gate`` event (contract 0.10, The gate).

Pausing takes power away, so an ``app`` device may do it with no signature. Resuming gives power back, so it is a
``policy.change`` the owner approves with the key: the gate, still paused, and the request. It lifts the pause it was made
for and no other, and not while the gate has stopped herself. A pause or a resume made anywhere is told to every open
stream, and a stream looks at the gate now and then for what the terminal or the gate herself changed.
"""

from __future__ import annotations

import json
import re
import threading
import time

import pytest

from helpers import fails, until
from phone import Phone
from june_server import today
from june_server.sentinel import Sentinel
from test_device_removal import read_stream
from test_signed_approvals import finished, pair, server  # noqa: F401 (fixture)

# A stream that stays open would hang the run at teardown: the whole process is ended instead, with the stacks.
pytestmark = pytest.mark.timeout(60, method="thread")

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")


def gate(device) -> dict:
    done = device.get("/v1/gate")
    assert done.status_code == 200, done.text
    return done.json()


def pause(device, **body):
    return device.post("/v1/gate/pause", body)


def resume(device):
    return device.post("/v1/gate/resume", {})


def admin_lines(server, kind: str) -> list[dict]:
    lines = [json.loads(line) for line in server.app.state.sentinel.audit_path.read_text().splitlines()]
    return [line for line in lines if line.get("ev") == "admin" and line.get("kind") == kind]


def data_dir(server):
    return server.app.state.settings.server.data_dir


def break_the_policy_file(server) -> None:
    (data_dir(server) / "sentinel.json").write_text(json.dumps({"verdicts": {"mail.send": "Allow"}}))  # "Allow" is not a verdict


def mend_the_policy_file(server) -> None:
    (data_dir(server) / "sentinel.json").write_text("{}")


# --- POST /gate/pause ------------------------------------------------------------------------------------------


def test_an_app_pauses_the_gate_and_it_shows_who_when_and_why(server):
    phone = pair(server, "iPhone", Phone())
    answer = pause(phone, why="away for the weekend")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["paused"] is True and body["by"] == "iPhone" and body["why"] == "away for the weekend" and ISO.match(body["since"])
    assert gate(phone) == body
    assert server.app.state.sentinel.check_now("command.run", "ls").rule == "paused"  # she stops acting at once
    [line] = admin_lines(server, "pause")
    assert line["by"] == "iPhone" and line["device"] == phone.id and line["detail"] == "away for the weekend"


def test_a_pause_with_no_reason_or_a_very_long_one(server):
    phone = pair(server, "iPhone", Phone())
    assert pause(phone).json()["paused"] is True and "why" not in gate(phone)
    server.app.state.sentinel.resume(by="terminal")
    assert len(pause(phone, why="x" * 500).json()["why"]) == 200  # cut, as the command line cuts it


def test_pausing_a_paused_gate_changes_nothing(server):
    phone = pair(server, "iPhone", Phone())
    server.app.state.sentinel.pause("checking a bill", by="terminal")
    before = gate(phone)
    assert pause(phone, why="something else").json() == before  # the same since, who and why
    assert before["by"] == "server" and before["why"] == "checking a bill"
    assert len(admin_lines(server, "pause")) == 1  # and no second line in the log


def test_a_gate_that_stopped_herself_stays_as_she_is_when_an_app_pauses(server):
    phone = pair(server, "iPhone", Phone())
    break_the_policy_file(server)
    before = gate(phone)
    assert before["by"] == "June" and "problem" in before
    assert pause(phone, why="mine").json() == before
    assert admin_lines(server, "pause") == []


@pytest.mark.parametrize("name", ["June", "server", "terminal", "sentinel"])
def test_a_device_called_june_or_server_does_not_pass_for_the_gate_or_the_terminal(server, name):
    named = pair(server, name, Phone())
    assert pause(named, why="away").json()["by"] == f"{name} (device)"
    assert gate(named)["by"] == f"{name} (device)"  # shown as a device, so nobody takes it for the gate stopping herself


@pytest.mark.parametrize("path", ["/v1/gate/pause", "/v1/gate/resume"])
def test_only_an_app_token_may_pause_or_ask_to_resume(server, path):
    phone, reader = pair(server, "iPhone", Phone()), pair(server, "Dashboard", scope="read")
    tools = pair(server, "Claude", scope="mcp")
    fails(reader.post(path, {}), 403, "wrong_scope")  # a device that may read may not change the gate
    fails(tools.post(path, {}), 403, "wrong_scope")
    fails(server.post(path, json={}), 401, "unauthorized")
    assert gate(phone)["paused"] is False  # none of them did anything


# --- POST /gate/resume -----------------------------------------------------------------------------------------


def test_resuming_a_gate_that_is_not_paused_asks_for_nothing(server):
    phone = pair(server, "iPhone", Phone())
    body = resume(phone).json()
    assert body["gate"]["paused"] is False and "proposal" not in body


def test_resuming_waits_for_the_key_and_the_pause_is_lifted_only_when_it_is_approved(server):
    phone = pair(server, "iPhone", Phone())
    pause(phone, why="away")
    body = resume(phone).json()
    assert body["gate"]["paused"] is True  # still paused: nothing has been approved
    proposal = body["proposal"]
    seen = phone.proposal(proposal["id"])
    assert seen["status"] == "waiting" and seen["title"] == "Let June act again"
    assert (seen["intent"]["kind"], seen["intent"]["target"], seen["intent"]["tier"]) == ("policy.change", "gate", "auth")
    assert {item["label"]: item["value"] for item in seen["details"]}["Paused by"] == "iPhone"  # who paused and why are on the card
    assert {item["label"]: item["value"] for item in seen["details"]}["Why"] == "away"
    assert gate(phone)["paused"] is True
    assert phone.approve(proposal["id"]).status_code == 200
    assert finished(phone, proposal["id"])["status"] == "done"
    assert gate(phone)["paused"] is False and "since" not in gate(phone)
    [line] = admin_lines(server, "resume")
    assert line["by"] == "iPhone" and line["device"] == phone.id  # the device that approved is in the log


def test_a_tap_a_token_and_a_signature_for_another_request_do_not_resume(server):
    phone = pair(server, "iPhone", Phone())  # signs, so signed only is on
    token = pair(server, "Old phone")
    pause(phone, why="away")
    asked = resume(phone).json()["proposal"]
    fails(token.approve_unsigned(asked["id"]), 403, "signature_required")  # a token alone can't say yes
    assert phone.approve(asked["id"], key="tap").status_code == 403  # nor can the small key
    fails(phone.approve(asked["id"], sign_as=phone.proposal("prop_latte")["intent"]), 403, "bad_signature")  # made for another request
    assert gate(phone)["paused"] is True
    assert phone.approve(asked["id"]).status_code == 200  # the key, for this request, can
    assert finished(phone, asked["id"])["status"] == "done" and gate(phone)["paused"] is False


def test_a_second_resume_gets_the_same_request(server):
    phone = pair(server, "iPhone", Phone())
    pause(phone)
    first = resume(phone).json()["proposal"]
    assert resume(phone).json()["proposal"]["id"] == first["id"]


def test_a_gate_that_stopped_herself_cannot_be_resumed_and_has_nothing_to_approve(server):
    phone = pair(server, "iPhone", Phone())
    break_the_policy_file(server)
    refused = fails(resume(phone), 409, "conflict")
    assert "can't act again yet" in refused["error"]["message"] and "sentinel.json" in refused["error"]["message"]
    assert str(data_dir(server)) not in refused["error"]["message"]  # words about the file, not where it is
    assert [item for item in phone.get("/v1/proposals").json() if item["title"] == "Let June act again"] == []  # nothing to approve


def test_a_problem_that_appears_after_the_question_keeps_the_pause_and_says_why(server):
    phone = pair(server, "iPhone", Phone())
    pause(phone, why="away")
    asked = resume(phone).json()["proposal"]
    break_the_policy_file(server)  # after she was asked, before the owner answered
    phone.approve(asked["id"])
    done = finished(phone, asked["id"])
    assert done["status"] == "failed" and "still paused" in done["result"] and "sentinel.json" in done["result"]
    assert gate(phone)["paused"] is True and admin_lines(server, "resume") == []
    mend_the_policy_file(server)
    again = resume(phone).json()["proposal"]  # fixed: she can be asked again, and the answer lifts it
    assert phone.approve(again["id"]).status_code == 200
    assert finished(phone, again["id"])["status"] == "done" and gate(phone)["paused"] is False


def test_an_approval_made_for_one_pause_does_not_lift_a_later_one(server):
    phone = pair(server, "iPhone", Phone())
    sentinel = server.app.state.sentinel
    pause(phone, why="first")
    asked = resume(phone).json()["proposal"]
    sentinel.resume(by="terminal")  # lifted at the terminal, and then paused again
    sentinel.pause("a second time", by="terminal")
    second_since = gate(phone)["since"]
    phone.approve(asked["id"])  # the owner answers the old question
    assert gate(phone)["paused"] is True and gate(phone)["since"] == second_since and gate(phone)["why"] == "a second time"
    assert admin_lines(server, "resume")[-1]["by"] == "terminal"  # the only resume in the log is the terminal's
    fresh = resume(phone).json()["proposal"]
    assert fresh["id"] != asked["id"]  # a new question for the new pause


def test_saying_no_leaves_the_pause_and_a_new_question_can_be_asked(server):
    phone = pair(server, "iPhone", Phone())
    pause(phone)
    asked = resume(phone).json()["proposal"]
    assert phone.post(f"/v1/proposals/{asked['id']}", {"decision": "deny", "revision": asked["revision"]}).status_code == 200
    assert gate(phone)["paused"] is True
    assert resume(phone).json()["proposal"]["id"] != asked["id"]


def test_a_pause_and_a_device_change_at_the_same_moment_both_finish(server):
    """The gate tells its watchers after it lets go of its own lock: telling asks the devices for their list, and a device
    change holds the devices' lock and then writes its line in the gate's log. Held together, the two waited on each other for good."""
    phone = pair(server, "iPhone", Phone())
    devices, service = server.app.state.devices, server.app.state.gate_service
    inside = threading.Event()
    record = {"id": phone.id, "device_name": "iPhone", "scope": "app"}

    def device_change():
        with devices._changing():  # the devices' lock, as a removal holds it
            inside.set()
            time.sleep(0.4)  # long enough for the pause to be inside the gate's lock
            devices._noted("device_removed", record, "terminal")  # and then a line in the gate's log

    def the_pause():
        inside.wait(5)
        service.pause("away", "iPhone", phone.id)

    threads = [threading.Thread(target=device_change, daemon=True), threading.Thread(target=the_pause, daemon=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(8)
    assert not any(thread.is_alive() for thread in threads), "the pause and the device change waited on each other"
    assert gate(phone)["paused"] is True and admin_lines(server, "device_removed")


# --- the gate event on /today/stream -------------------------------------------------------------------------------


def gate_events(opened) -> list[dict]:
    """The ``gate`` events a stream delivered, as the gate each one carries."""
    found, lines = [], opened.got
    for before, line in zip(lines, lines[1:]):
        if before == "event: gate" and line.startswith("data: "):
            found.append(json.loads(line[len("data: "):]))
    return found


@pytest.fixture
def quick_looks(monkeypatch):
    monkeypatch.setattr(today, "POLL_SECONDS", 0.1)
    monkeypatch.setattr(today, "GATE_LOOK_SECONDS", 0.3)


def test_a_pause_and_an_approved_resume_are_told_to_an_open_stream(server, quick_looks):
    phone = pair(server, "iPhone", Phone())
    opened = read_stream(server, "GET", "/v1/today/stream", phone.token)
    until(lambda: any(line == "event: ready" for line in opened.got))
    pause(phone, why="away")
    until(lambda: [event["paused"] for event in gate_events(opened)][:1] == [True])
    assert gate_events(opened)[0]["by"] == "iPhone" and gate_events(opened)[0]["why"] == "away"  # the gate as GET /gate has it
    asked = resume(phone).json()["proposal"]
    assert [event["paused"] for event in gate_events(opened)] == [True]  # asking to resume changes nothing yet
    phone.approve(asked["id"])
    until(lambda: [event["paused"] for event in gate_events(opened)][:2] == [True, False])
    assert gate_events(opened)[1].get("since") is None


def test_a_pause_and_a_resume_made_at_the_terminal_reach_an_open_stream_within_a_look(server, quick_looks):
    phone = pair(server, "iPhone", Phone())
    opened = read_stream(server, "GET", "/v1/today/stream", phone.token)
    until(lambda: any(line == "event: ready" for line in opened.got))
    terminal = Sentinel(data_dir(server), repair=False)  # another process: the server doesn't hear of it
    terminal.pause("checking a bill", by="terminal")
    until(lambda: [event["paused"] for event in gate_events(opened)][:1] == [True])
    assert gate_events(opened)[0]["by"] == "server" and gate_events(opened)[0]["why"] == "checking a bill"
    terminal.resume(by="terminal")
    until(lambda: [event["paused"] for event in gate_events(opened)][:2] == [True, False])


def test_the_gate_stopping_herself_and_a_change_of_the_caps_reach_an_open_stream(server, quick_looks):
    phone = pair(server, "iPhone", Phone())
    opened = read_stream(server, "GET", "/v1/today/stream", phone.token)
    until(lambda: any(line == "event: ready" for line in opened.got))
    break_the_policy_file(server)  # she stops herself: by June, with the problem
    until(lambda: any(event.get("by") == "June" and event.get("problem") for event in gate_events(opened)))
    mend_the_policy_file(server)
    until(lambda: gate_events(opened)[-1]["paused"] is False)
    patched = phone.client.patch("/v1/settings/autonomy", json={"money": {"per_day": {"amount": "100", "currency": "USD"}}}, headers=phone._auth())
    assert patched.status_code == 200, patched.text
    until(lambda: gate_events(opened)[-1].get("caps", {}).get("per_day", {}).get("amount") == "100")


def test_a_stream_hears_nothing_more_about_a_gate_that_did_not_change(server, quick_looks):
    phone = pair(server, "iPhone", Phone())
    opened = read_stream(server, "GET", "/v1/today/stream", phone.token)
    until(lambda: any(line == "event: ready" for line in opened.got))
    server.app.state.sentinel.check_now("command.run", "ls")  # the log grows, the day's spending may move: not a change of the gate
    time.sleep(1.0)  # several looks
    assert gate_events(opened) == []

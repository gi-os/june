"""Issue 467: when June stops herself (a damaged policy file, a log she can't write), nothing tells the owner why.

The gate stops June for a reason of her own: it can't read its rules, or it can't write its log. Both stop her, as they
should. But a Desk task that hits it ends with "June is paused, so this stopped" (nobody paused her) or with no word at all,
and nothing on Today or in the status says anything. When June stops for a reason of her own the owner should see it plainly,
on the task's step and as a card or a status line, until it is fixed.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from .harness.flows import known_defect
from .harness.model import call


def run_a_task(phone, model, *, write: str) -> str:
    """A Desk task that tries to write a file. Returns everything the task said, as one string."""
    model.script(call("write_file", path=write, content="x"), "That is done.")
    task = phone.post("/tasks", {"title": "Write a file", "agent_id": "local", "prompt": f"write the file {write}"})
    assert task.status_code == 200, task.text
    events = list(phone.events("GET", f"/tasks/{task.json()['id']}/events", seconds=90))
    return json.dumps([data for name, data in events if name in ("step", "message", "status")])


def owner_sees(phone, words: str) -> bool:
    """Whether the phone shows anything about ``words``: a card on Today or a line in the server's status."""
    shown = json.dumps(phone.get("/today").json()["cards"]) + json.dumps(phone.get("/status").json())
    return re.search(rf"\b{words}\b", shown.lower()) is not None


@known_defect(467, "a damaged policy file stops June and nothing says that it did, or why")
def test_a_damaged_policy_file_is_said_on_the_task_and_shown_to_the_owner(make_server, model):
    server = make_server()
    phone = server.pair("iPhone")
    (server.data / "sentinel.json").write_text(json.dumps({"verdicts": {"mail.send": "Allow"}}))  # a verdict the gate can't read
    said = run_a_task(phone, model, write="not-made.txt")
    assert not (server.data / "workspace" / "not-made.txt").exists()  # she stopped, as she should
    assert "policy" in said.lower(), f"the task does not say why it stopped: {said[-300:]}"
    assert owner_sees(phone, "policy"), "nothing on Today or in the status says that June stopped, or why"


@known_defect(467, "a log June can't write stops her and nothing says that it did, or why")
@pytest.mark.skipif(os.geteuid() == 0, reason="a file mode does not stop root from writing")
def test_a_log_that_cannot_be_written_is_said_on_the_task_and_shown_to_the_owner(make_server, model):
    server = make_server()
    phone = server.pair("iPhone")
    model.script(call("run_command", command="touch first.txt", why="Make a file"), "The card is up.")
    assert phone.chat("make a file").proposals  # while the log can be written she asks, as usual
    log = server.data / "audit.jsonl"
    os.chmod(log, 0o400)
    try:
        model.reset()
        said = run_a_task(phone, model, write="not-written.txt")
        assert not (server.data / "workspace" / "not-written.txt").exists()
        assert re.search(r"\blog\b", said.lower()), f"the task does not say why it stopped: {said[-300:]}"
        assert owner_sees(phone, "log"), "nothing on Today or in the status says that June stopped, or why"
    finally:
        os.chmod(log, 0o600)

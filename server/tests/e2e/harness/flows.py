"""Small things the flow tests share: a card for a command, and what the gate wrote down about it."""

from __future__ import annotations

import json

import pytest

from .model import call


def known_defect(issue: int, what: str, strict: bool = True):
    """Marks a test that fails today because of an open issue. It is expected to fail (so the run stays green), and when
    the fix lands it passes and ``strict`` makes that fail the run, so the marker gets taken out: delete this line in the
    fix's own pull request. ``strict=False`` is for a defect that does not show every time."""
    return pytest.mark.xfail(strict=strict, reason=f"issue {issue}: {what}")


def command_card(phone, model, command: str = "touch made.txt", why: str = "Make a file") -> dict:
    """Ask June (the model is scripted to ask for the command) and return the card that waits for the owner.

    After the owner answers the card, June picks the turn up again and asks the model what to say about it: the
    scripted model answers that by itself (``model.wake``), so it never takes a reply meant for a later turn."""
    model.script(call("run_command", command=command, why=why), "The card is up.")
    reply = phone.chat("do that for me")
    assert [p["intent"]["kind"] for p in reply.proposals] == ["command.run"], (reply.names, reply.text)
    return reply.proposals[0]


def audit(server, last: int = 300) -> list[dict]:
    """The end of the gate's log, as the owner reads it from a terminal (``python -m june_server.sentinel tail``)."""
    out = server.sentinel("tail", "-n", str(last)).stdout
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


def started(server, proposal_id: str) -> int:
    """How many times the gate recorded that this proposal's action began."""
    return sum(1 for line in audit(server) if line.get("ev") == "start" and line.get("approval") == proposal_id)


def workspace(server):
    return server.data / "workspace"

"""The owner's settings and the pause switch stop June, and what stopped her says so to the model."""

from __future__ import annotations

from helpers import fails

from .harness.flows import audit, command_card, started, workspace
from .harness.model import call


def verdicts(server, kind: str) -> list[str]:
    return [line["verdict"] for line in audit(server) if line.get("ev") == "check" and line.get("kind") == kind]


def test_a_kind_set_to_never_is_refused_and_loosening_it_takes_a_signed_ok(make_server, model):
    server = make_server()
    phone = server.pair("iPhone")

    tighter = phone.patch("/settings/autonomy", {"groups": [{"id": "commands", "choice": "deny"}]})
    assert tighter.status_code == 200 and tighter.json().get("proposal") is None  # doing less applies at once

    model.script(call("run_command", command="touch refused.txt", why="Make a file"), "I could not.")
    reply = phone.chat("make a file")
    assert reply.proposals == [] and reply.text == "I could not."  # no card: the owner said never
    told = [m["content"] for m in model.last["messages"] if m["role"] == "tool"]
    assert told and "Your settings say so" in told[0]  # and the model was told why, so it can say so
    assert not (workspace(server) / "refused.txt").exists()
    assert verdicts(server, "command.run")[-1] == "deny"

    looser = phone.patch("/settings/autonomy", {"groups": [{"id": "commands", "choice": "ask"}]}).json()
    card = looser["proposal"]  # doing more waits for the owner, with Face ID
    assert (card["intent"]["kind"], card["tier"]) == ("policy.change", "auth")
    fails(phone.approve(card["id"], signed=False), 403, "signature_required")
    group = lambda: next(g for g in phone.get("/settings/autonomy").json()["groups"] if g["id"] == "commands")
    assert group()["choice"] == "deny"  # still never
    assert phone.approve(card["id"]).status_code == 200
    assert group()["choice"] == "ask"

    model.reset()
    assert command_card(phone, model, "touch allowed-again.txt")["status"] == "waiting"  # now it asks, as it did at the start


def test_a_paused_june_acts_on_nothing_and_still_answers_and_a_pause_outlasts_a_restart(make_server, model):
    server = make_server()
    phone = server.pair("iPhone")
    card = command_card(phone, model, "touch waits-for-the-pause.txt")  # a card that was waiting when the pause came

    paused = server.sentinel("pause", "testing the pause")
    assert paused.returncode == 0 and "paused" in paused.stdout
    model.reset()
    model.script(call("run_command", command="touch paused.txt", why="Make a file"), "I am paused.")
    reply = phone.chat("make a file")
    assert reply.proposals == [] and reply.text == "I am paused."  # she answers, she acts on nothing
    told = [m["content"] for m in model.last["messages"] if m["role"] == "tool"]
    assert told and "June is paused" in told[0]
    fails(phone.approve(card["id"]), 409, "paused")  # and a card that waited cannot be approved into the pause
    assert phone.get("/today").status_code == 200  # reading goes on

    server.restart()
    assert '"paused": true' in server.sentinel("status").stdout  # a restart does not lift it
    model.reset()
    model.script(call("run_command", command="touch paused-again.txt", why="Make a file"), "Still paused.")
    assert phone.chat("try again").proposals == []

    assert server.sentinel("resume").returncode == 0
    model.reset()
    after = command_card(phone, model, "touch back-at-work.txt")  # (the card that waited was ended by the restart)
    assert phone.approve(after["id"]).status_code == 200
    assert phone.finished(after["id"])["status"] == "done"
    assert (workspace(server) / "back-at-work.txt").exists() and started(server, after["id"]) == 1
    assert not (workspace(server) / "paused.txt").exists() and not (workspace(server) / "paused-again.txt").exists()

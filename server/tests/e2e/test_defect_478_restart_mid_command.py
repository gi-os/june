"""Issue 478: after a restart in the middle of an approved command, nobody is told.

On restart the server marks a card that was waiting `expired` and one that was approved but not finished `failed`, with
honest words, and only `GET /v1/proposals/{id}` shows them: no line from June in the chat the card came from, no card on
Today, nothing in What June Did. The owner approved something, June restarted, and the owner never learns what happened.

On main now June says in the chat that the command did not finish and the card stays on Today; What June Did still has no
entry, so that test is still marked.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from .harness.client import until
from .harness.flows import command_card, known_defect, workspace
from .harness.server import JuneServer

LONG = "echo started > run1.txt; sleep 40; echo finished >> run1.txt"


@pytest.fixture(scope="module")
def restarted(model, tmp_path_factory):
    """A command approved and running, a second card still waiting, and the server killed and started again."""
    server = JuneServer(tmp_path_factory.mktemp("june"), model_url=model.url).start()
    phone = server.pair("iPhone")
    running = command_card(phone, model, LONG, "A long one")
    waiting = command_card(phone, model, "touch never-decided.txt")
    assert phone.approve(running["id"]).status_code == 200
    until(lambda: (workspace(server) / "run1.txt").exists(), seconds=60, what="the command to start")
    before = len(phone.messages())
    server.kill()  # a power cut, an update, a crash
    server.start()
    yield SimpleNamespace(server=server, phone=phone, running=running, waiting=waiting, before=before)
    server.stop()


def test_what_the_server_wrote_on_the_cards_is_there_and_nothing_ran_again(restarted):
    phone = restarted.phone
    failed, expired = phone.proposal(restarted.running["id"]), phone.proposal(restarted.waiting["id"])
    assert failed["status"] == "failed" and "restarted" in failed["result"].lower()
    assert expired["status"] == "expired"
    assert "finished" not in (workspace(restarted.server) / "run1.txt").read_text()  # it was not run again


def test_june_says_in_the_chat_that_a_command_did_not_finish(restarted):
    new = restarted.phone.messages()[restarted.before:]
    assert any(m["role"] == "june" and "restart" in m["text"].lower() for m in new), [m["text"] for m in new]


def test_the_card_that_did_not_finish_stays_on_today(restarted):
    cards = restarted.phone.get("/today").json()["cards"]
    assert any(c.get("proposal_id") == restarted.running["id"] or "restart" in (c["title"] + c.get("body", "")).lower() for c in cards), cards


@known_defect(478, "What June Did has no entry for a command a restart cut short")
def test_what_june_did_has_an_entry_for_it(restarted):
    items = restarted.phone.get("/activity").json()["items"]
    assert any("restart" in item["title"].lower() for item in items), [i["title"] for i in items]

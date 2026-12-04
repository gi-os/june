"""A card in a chat message shows what is true now (issue 479).

A message keeps the card as it was when June wrote it ("waiting"). What ``GET /chat/messages`` sends is looked up again, so the
status, the result and who approved it are the ones ``GET /proposals/{id}`` gives, also after a restart, when a card nobody
answered has run out.
"""

import pytest

import contract
from helpers import ok, until
from june_server import clock
from june_server.models import Message, Proposal, ProposalDetail
from test_real_server import frozen, real, real_settings, start  # noqa: F401 (fixtures)


def a_card(state, number: int = 1, outcome=(True, "Ran it.")) -> Proposal:
    card = Proposal(
        id=f"prop_card_{number}", kind="other", title="Run a command", summary="A command",
        details=[ProposalDetail(id="command", label="Command", value="echo a > a.txt", editable=False)],
        revision=1, can_undo=False, status="waiting",
    )  # fmt: skip

    async def run():
        return outcome

    state.proposals.add(card, action=run)
    return card


def said(state, card: Proposal, number: int = 1) -> None:
    """June's message that carries the card as it was when she wrote it."""
    state.keep(
        Message(
            id=f"msg_card_{number}", role="june", text="That needs your OK first.", created_at=clock.now(),
            proposals=[card.model_copy(deep=True)], memory=[], tools=[], skills=[], model="test-model",
        )
    )


def in_chat(client, number: int = 1) -> dict:
    message = next(m for m in client.get("/v1/chat/messages").json() if m["id"] == f"msg_card_{number}")
    return message["proposals"][0]


def decide(client, card: Proposal, decision: str):
    return ok(client.post(f"/v1/proposals/{card.id}", json={"decision": decision, "revision": card.revision}), contract.PROPOSAL)


def test_a_card_that_was_approved_and_ran_shows_done_in_the_chat(real):
    state = real.app.state.june
    card = a_card(state)
    said(state, card)
    assert in_chat(real)["status"] == "waiting"
    decide(real, card, "approve")
    until(lambda: real.get(f"/v1/proposals/{card.id}").json()["status"] == "done")
    now = real.get(f"/v1/proposals/{card.id}").json()
    assert now["result"] == "Ran it." and "approved_by" in now
    assert in_chat(real) == now  # the same status, result and approval as the card itself


def test_every_way_a_card_ends_shows_in_the_chat_as_the_card_says(real):
    state = real.app.state.june
    cards = {
        "done": a_card(state, 1),
        "denied": a_card(state, 2),
        "failed": a_card(state, 3, outcome=(False, "That did not work.")),
        "expired": a_card(state, 4),
        "waiting": a_card(state, 5),
    }
    for number, card in enumerate(cards.values(), 1):
        said(state, card, number)
    decide(real, cards["done"], "approve")
    decide(real, cards["denied"], "deny")
    decide(real, cards["failed"], "approve")
    state.proposals.expire(cards["expired"].id)
    until(lambda: all(real.get(f"/v1/proposals/{cards[name].id}").json()["status"] == name for name in cards))
    for number, (name, card) in enumerate(cards.items(), 1):
        assert in_chat(real, number) == real.get(f"/v1/proposals/{card.id}").json()
        assert in_chat(real, number)["status"] == name


def test_after_a_restart_a_card_nobody_answered_is_expired_in_the_chat_as_everywhere(real_settings, frozen):
    first = start(real_settings)
    try:
        card = a_card(first.app.state.june)
        said(first.app.state.june, card)
        assert in_chat(first)["status"] == "waiting"
    finally:
        first.__exit__(None, None, None)
    second = start(real_settings)
    try:
        assert second.get(f"/v1/proposals/{card.id}").json()["status"] == "expired"
        assert in_chat(second)["status"] == "expired"
    finally:
        second.__exit__(None, None, None)


def test_a_card_that_is_not_kept_stays_as_it_was_written(real):
    state = real.app.state.june
    card = Proposal(id="prop_unknown", kind="other", title="Gone", summary="Not kept", details=[], revision=1, can_undo=False, status="waiting")
    said(state, card)
    assert in_chat(real)["status"] == "waiting" and in_chat(real)["id"] == "prop_unknown"


@pytest.mark.parametrize("path", ["/v1/chat/messages", "/v1/chat/messages?limit=1"])
def test_the_answer_keeps_its_shape(real, path):
    state = real.app.state.june
    card = a_card(state)
    said(state, card)
    decide(real, card, "approve")
    until(lambda: real.get(f"/v1/proposals/{card.id}").json()["status"] == "done")
    body = real.get(path).json()
    contract.check(body, [contract.MESSAGE])

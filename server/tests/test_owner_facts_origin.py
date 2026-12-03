"""A fact the owner tells June after she read outside text, approved on a card (issue 459).

It is theirs only when it is their own words, the card showed it exactly as kept, and they approved it with their
device's key. Anything the model reworded or added to, a card that showed it cut short, and an approval without a key
keep it outside. Real turns: a scripted model in chat, and in a Desk task on a real server a phone that signs with its
own key. Facts kept before stay as they are."""

import asyncio
import secrets

import pytest

from conftest import PAIR_CODE
from helpers import until
from june_server import state as state_module
from june_server.memory.pagefile import Source
from june_server.signing import Approval
from june_server.taint import fact_outside, in_owners_words
from phone import signed_approval
from test_desk_real import events, new_task, status
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_places_and_notes import real_with_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings  # noqa: F401 (fixtures)
from test_skills import call
from test_taint import chat, june  # noqa: F401 (fixture)

ASKED = "Remember that the spare key is under the blue flowerpot"
WORDS = "the spare key is under the blue flowerpot"


def on_home(june) -> list:
    page = june.mine.store.find("Home")
    return [] if page is None else page.facts


def told(june, fact):
    """A chat turn that reads a web page (so it is tainted), then notes ``fact`` on Home: the card it waits on."""
    before = on_home(june)
    june.brain.use("browser_open", url="https://shop.example/basket")
    june.brain.use("remember", about="Home", kind="place", fact=fact)
    reply, _ = chat(june, ASKED)
    card = reply.proposals[0]
    assert card.title == "Note on Home" and on_home(june) == before  # nothing is kept before the OK
    return card


def approve(june, card, key: str | None = "auth"):
    """Approve the card, with the phone's key (as the route records it once the signature checks) or, ``key=None``,
    unsigned from a device without keys, and wait until it has run."""

    async def go():
        vet = (lambda _: Approval("dev_phone", "Phone", key, nonce=secrets.token_hex(8))) if key else None
        june.proposals.decide(card.id, "approve", card.revision, vet=vet)
        while june.proposals._jobs:
            await asyncio.sleep(0.01)

    june.loop.run_until_complete(go())


def kept(june):
    return june.mine.store.find("Home").facts[-1]


def test_their_own_words_approved_with_their_key_are_theirs_and_no_longer_taint_a_recall(june):
    approve(june, told(june, WORDS))
    fact = kept(june)
    assert (fact.text, fact.origin) == (WORDS, "yours") and not fact_outside(fact)

    june.messages.clear()  # the reply that read the page leaves the history
    june.brain.use("search_memory", query="spare key")
    june.brain.use("remember", about="Home", kind="place", fact="the shed key hangs next to it")
    reply, _ = chat(june, "where is the spare key? note that the shed key hangs next to it")
    assert not reply.proposals  # the page it recalled is all theirs: nothing from outside, so no card
    assert [fact.origin for fact in june.mine.store.find("Home").facts] == ["yours", "yours"]


def test_a_capital_letter_and_a_full_stop_are_still_their_words(june):
    approve(june, told(june, "The spare key is under the blue flowerpot."))
    assert kept(june).origin == "yours"


@pytest.mark.parametrize(
    "fact",
    [
        "Spare key: under the blue pot",  # reworded
        "the spare key is under the blue flowerpot and the shed is unlocked",  # a clause they never wrote
    ],
)
def test_words_they_did_not_write_stay_outside_even_approved_with_their_key(june, fact):
    approve(june, told(june, fact))
    assert (kept(june).text, kept(june).origin) == (fact, "outside")


def test_a_card_that_showed_less_than_is_kept_stays_outside(june, monkeypatch):
    real = state_module.ProposalDetail

    def cut(**detail):  # a card that shows the fact cut short, as cards for long tool arguments do
        if detail.get("id") == "fact":
            detail["value"] = detail["value"][:22]
        return real(**detail)

    monkeypatch.setattr(state_module, "ProposalDetail", cut)
    card = told(june, WORDS)
    assert card.details[1].value == "the spare key is under"  # what they saw, and signed
    approve(june, card)
    assert (kept(june).text, kept(june).origin) == (WORDS, "outside")


def test_a_fact_kept_shorter_than_the_card_showed_stays_outside(june):
    long = "the spare key is under the blue flowerpot " + "by the door " * 30  # more than a fact may hold
    june.brain.use("browser_open", url="https://shop.example/basket")
    june.brain.use("remember", about="Home", kind="place", fact=long.strip())
    reply, _ = chat(june, "Remember that " + long)
    approve(june, reply.proposals[0])
    assert len(kept(june).text) < len(long.strip()) and kept(june).origin == "outside"


def test_their_own_words_approved_without_a_key_stay_outside(june):
    approve(june, told(june, WORDS), key=None)
    assert kept(june).origin == "outside"


def test_a_fact_kept_as_outside_before_stays_as_it_is(june):
    june.remember("Home", "place", "the back door sticks", "remember the back door sticks", origin="outside")  # as an older card kept it
    approve(june, told(june, WORDS))
    assert [(fact.text, fact.origin) for fact in june.mine.store.find("Home").facts] == [
        ("the back door sticks", "outside"),  # nothing goes back over what was kept before
        (WORDS, "yours"),
    ]


def test_their_words_allow_a_capital_and_a_full_stop_and_nothing_else():
    said = "remember that the spare key is under the blue flowerpot"
    assert in_owners_words("the spare key is under the blue flowerpot", said)
    assert in_owners_words("The spare key is under the blue flowerpot.", said)
    for other in ("The spare key is under the flowerpot", "the spare key is under the blue flowerpot, by the shed", "Spare key: blue flowerpot", "flowerpot..", ".", ""):
        assert not in_owners_words(other, said), other


def test_in_a_desk_task_their_words_approved_with_their_phone_are_theirs_and_a_later_task_does_not_ask(real_with_model, fake_model):
    """The audit's steps, on a real server: a Desk task recalls a fact from mail (so it is tainted), notes the owner's
    words on a card, and a phone that signs with its own key approves it. A later task that recalls the page no longer
    starts as if it had read outside text."""
    client, state = real_with_model, real_with_model.app.state.june
    store = state.mine.store
    gym = store.create("place", "Gym")
    store.add_fact(gym.id, "Locker twelve, top row", source=Source(kind="mail", id="src_gym", title="Gym"), origin="outside")
    state.mine.index.rebuild(store.pages(), store.head())

    fake_model.replies += [call("search_memory", query="locker"), call("remember", about="Home", kind="place", fact=WORDS), "Noted"]
    task = new_task(client, ASKED)
    until(lambda: status(client, task["id"]) == "needs_you")
    approval = next(data for name, data in events(client, task["id"]) if name == "approval")
    assert "Fact: " + WORDS in approval["command"]  # the card shows the words as they will be kept
    assert signed_approval(client, approval["proposal_id"], PAIR_CODE).status_code == 200
    until(lambda: status(client, task["id"]) == "done")
    assert [(fact.text, fact.origin) for fact in store.find("Home").facts] == [(WORDS, "yours")]

    fake_model.replies += [call("remember", about="Home", kind="place", fact="the shed key hangs next to it"), "Noted"]
    later = new_task(client, "Where is the spare key? Note that the shed key hangs next to it")
    until(lambda: status(client, later["id"]) == "done")
    assert not [data for name, data in events(client, later["id"]) if name == "approval"]  # saved without asking
    assert [fact.origin for fact in store.find("Home").facts] == ["yours", "yours"]

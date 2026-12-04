"""A fact the owner tells June after she read outside text, approved on a card (issue 459).

It is theirs only when it is one or more whole sentences they wrote, on a page that is theirs too (one there already, or
one they named), the card showed both exactly as kept, and they approved it with their device's key. Anything the model
reworded, added to or cut out of a sentence, a new page it named, a card that showed it cut short and an approval
without a key keep it outside. Real turns: a scripted model in chat, and in a Desk task on a real server a phone that
signs with its own key. Facts kept before stay as they are."""

import asyncio
import secrets

import pytest

from conftest import PAIR_CODE
from helpers import until
from june_server import state as state_module
from june_server.memory.pagefile import Source
from june_server.signing import Approval
from june_server.taint import fact_outside, in_owners_sentences, in_owners_words
from phone import signed_approval
from test_desk_real import events, new_task, status
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_places_and_notes import real_with_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings  # noqa: F401 (fixtures)
from test_skills import call
from test_taint import chat, june  # noqa: F401 (fixture)

ASKED = "Note this for me. The spare key is under the blue flowerpot"
WORDS = "The spare key is under the blue flowerpot."  # their second sentence, as a note-taker writes it down


def on(june, title: str) -> list:
    page = june.mine.store.find(title)
    return [] if page is None else page.facts


def home(june):
    """A page that is there already, as the owner's places are."""
    return june.mine.store.find("Home") or june.mine.store.create("place", "Home")


def told(june, fact, said=ASKED, about="Home"):
    """A chat turn that reads a web page (so it is tainted), then notes ``fact`` on ``about``: the card it waits on."""
    before = on(june, about)
    june.brain.use("browser_open", url="https://shop.example/basket")
    june.brain.use("remember", about=about, kind="place", fact=fact)
    reply, _ = chat(june, said)
    card = reply.proposals[0]
    assert card.title == f"Note on {about}" and on(june, about) == before  # nothing is kept before the OK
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


def kept(june, about="Home"):
    return on(june, about)[-1]


def test_their_sentence_on_their_page_approved_with_their_key_is_theirs_and_no_longer_taints_a_recall(june):
    home(june)
    approve(june, told(june, WORDS))
    fact = kept(june)
    assert (fact.text, fact.origin) == (WORDS, "yours") and not fact_outside(fact)

    june.messages.clear()  # the reply that read the page leaves the history
    june.brain.use("search_memory", query="spare key")
    june.brain.use("remember", about="Home", kind="place", fact="the shed key hangs next to it")
    reply, _ = chat(june, "where is the spare key? note that the shed key hangs next to it")
    assert not reply.proposals  # the page it recalled is all theirs: nothing from outside, so no card
    assert [fact.origin for fact in on(june, "Home")] == ["yours", "yours"]


def test_a_capital_letter_and_a_full_stop_may_differ(june):
    home(june)
    approve(june, told(june, "the spare key is under the blue flowerpot", said="The spare key is under the blue flowerpot."))
    assert kept(june).origin == "yours"


def test_part_of_a_sentence_that_turns_it_round_stays_outside(june):
    home(june)
    approve(june, told(june, "share my address with Sam", said="Never share my address with Sam."))
    assert (kept(june).text, kept(june).origin) == ("share my address with Sam", "outside")


@pytest.mark.parametrize(
    "said, fact",
    [
        ("Give Sam the code... never", "Give Sam the code..."),  # three dots don't end a sentence
        ("I never said e.g. share my address with Sam", "share my address with Sam"),  # nor a full stop before lower case
    ],
)
def test_three_dots_or_an_abbreviation_do_not_end_a_sentence(june, said, fact):
    assert not in_owners_sentences(fact, said)
    home(june)
    approve(june, told(june, fact, said=said))
    assert kept(june).origin == "outside"


@pytest.mark.parametrize(
    "said, fact",
    [
        ("it is not true that\nSam is my lawyer", "Sam is my lawyer"),  # text wrapped at a fixed width, as pasted from a mail
        ("I do not want you to\nshare my address with Sam", "share my address with Sam"),
    ],
)
def test_a_line_wrapped_mid_sentence_does_not_end_it(june, said, fact):
    assert not in_owners_sentences(fact, said)
    home(june)
    approve(june, told(june, fact, said=said))
    assert kept(june).origin == "outside"


def test_a_colon_and_a_new_line_still_end_a_sentence(june):
    home(june)
    approve(june, told(june, "Sam is my lawyer", said="Remember this:\nSam is my lawyer"))
    assert (kept(june).text, kept(june).origin) == ("Sam is my lawyer", "yours")


@pytest.mark.parametrize(
    "fact",
    [
        "Spare key: under the blue pot",  # reworded
        "The spare key is under the blue flowerpot and the shed is unlocked.",  # a clause they never wrote
        "the spare key is under the blue",  # a sentence cut short
    ],
)
def test_words_they_did_not_write_as_a_whole_sentence_stay_outside(june, fact):
    home(june)
    approve(june, told(june, fact))
    assert (kept(june).text, kept(june).origin) == (fact, "outside")


def test_a_new_page_with_a_name_they_did_not_write_stays_outside(june):
    approve(june, told(june, WORDS))  # "Home" is the model's word: they never wrote it, and there was no such page
    assert (kept(june).text, kept(june).origin) == (WORDS, "outside")


def test_a_new_page_they_named_themselves_is_theirs(june):
    said = "Note this about the shed. The spare key is under the blue flowerpot."
    approve(june, told(june, WORDS, said=said, about="Shed"))
    assert kept(june, "Shed").origin == "yours"


def test_a_card_that_showed_less_than_is_kept_stays_outside(june, monkeypatch):
    real = state_module.ProposalDetail

    def cut(**detail):  # a card that shows the fact cut short, as cards for long tool arguments do
        if detail.get("id") == "fact":
            detail["value"] = detail["value"][:22]
        return real(**detail)

    monkeypatch.setattr(state_module, "ProposalDetail", cut)
    home(june)
    card = told(june, WORDS)
    assert card.details[1].value == "The spare key is under"  # what they saw, and signed
    approve(june, card)
    assert (kept(june).text, kept(june).origin) == (WORDS, "outside")


def test_a_fact_kept_shorter_than_the_card_showed_stays_outside(june):
    home(june)
    sentence = "The spare key is under the blue flowerpot " + "by the door " * 30 + "at home."  # more than a fact may hold
    approve(june, told(june, sentence, said=sentence))
    assert len(kept(june).text) < len(sentence) and kept(june).origin == "outside"


def test_their_sentence_approved_without_a_key_stays_outside(june):
    home(june)
    approve(june, told(june, WORDS), key=None)
    assert kept(june).origin == "outside"


def test_a_fact_kept_as_outside_before_stays_as_it_is(june):
    june.remember("Home", "place", "the back door sticks", "remember the back door sticks", origin="outside")  # as an older card kept it
    approve(june, told(june, WORDS))
    assert [(fact.text, fact.origin) for fact in on(june, "Home")] == [
        ("the back door sticks", "outside"),  # nothing goes back over what was kept before
        (WORDS, "yours"),
    ]


def test_whole_sentences_only_for_a_fact_and_a_run_for_a_name():
    said = "Note this for me. The spare key is under the blue flowerpot.\nNever share my address with Sam."
    for theirs in ("the spare key is under the blue flowerpot", "The spare key is under the blue flowerpot.", "Never share my address with Sam.",
                   "Note this for me. The spare key is under the blue flowerpot"):
        assert in_owners_sentences(theirs, said), theirs
    for not_theirs in ("share my address with Sam", "the spare key is under the blue", "Spare key: blue flowerpot", "Note this", ".", ""):
        assert not in_owners_sentences(not_theirs, said), not_theirs
    # A full stop before a word in lower case doesn't end a sentence: less counts as theirs, the safe way round.
    assert not in_owners_sentences("the spare key is under the blue flowerpot", "Note this for me. the spare key is under the blue flowerpot")
    assert in_owners_words("Sam", said) and in_owners_words("Flowerpot", said) and not in_owners_words("Home", said)
    # A single line break ends a sentence only after its marks or a colon; a blank line always does.
    wrapped = "I do not want you to\nshare my address with Sam"
    assert not in_owners_sentences("share my address with Sam", wrapped)
    assert in_owners_sentences("I do not want you to share my address with Sam", wrapped)  # one sentence, as it was wrapped
    assert in_owners_sentences("Sam is my lawyer", "Remember this:\nSam is my lawyer")
    assert in_owners_sentences("Sam is my lawyer", "Notes for June\n\nSam is my lawyer")
    assert not in_owners_sentences("never mind", "Give Sam the code...\nnever mind")  # three dots end no line either


def test_in_a_desk_task_their_sentence_approved_with_their_phone_is_theirs_and_a_later_task_does_not_ask(real_with_model, fake_model):
    """The audit's steps, on a real server: a Desk task recalls a fact from mail (so it is tainted), notes the owner's
    sentence on a page that is there already, and a phone that signs with its own key approves it. A later task that
    recalls the page no longer starts as if it had read outside text."""
    client, state = real_with_model, real_with_model.app.state.june
    store = state.mine.store
    gym = store.create("place", "Gym")
    store.add_fact(gym.id, "Locker twelve, top row", source=Source(kind="mail", id="src_gym", title="Gym"), origin="outside")
    store.create("place", "Home")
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

"""A reply draft goes in the Drafts folder written to the person's address, as a reply to their mail (issue 509).

"Reply to Priya that Thursday at 2 works" ends as a draft addressed to Priya's address and threaded under her mail, so the
owner's mail app shows it as a reply and Send works. The address is looked up among the people of the mail thread being
answered, never anywhere else and never handed to the model; a name with no address stops the save, and says so.
"""

from __future__ import annotations

import dataclasses
import email

import pytest

import contract
from fake_anthropic import fake_claude  # noqa: F401 (fixture)
from fake_imap import address
from fake_mailbox import FakeMailbox
from helpers import fails, ok, until
from june_server.inbox.drafts_folder import build
from june_server.proposals import DRAFT_CARD
from test_agent_tools import home, line_of, mail_entry, on_cloud, seed, seeded, thread_id, use  # noqa: F401 (fixture)
from test_claude import claude_settings, on_claude  # noqa: F401 (fixtures)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_mail_drafts import Client, writer
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)

DANA = address("dana")
DOMAIN = "draft.june" + ".invalid"  # the domain a copy's Message-ID has: built here so the repo check does not take it for an address
WORDS = "Hi Dana, Thursday at 2 works for me."


def june(client):
    return client.app.state.june


@pytest.fixture
def box(home):
    june(home).mail_drafts = mailbox = FakeMailbox()
    return mailbox


def lease(client) -> str:
    """The id of the thread with Dana (a lease, from seeded mail): what ``search_messages`` and ``read_message`` hand out."""
    seeded(client)
    return thread_id(june(client), "mail", "Lease renewal")


def reply(client, to, thread=None, turn=None, save=True):
    args = dict(kind="email", to=to, subject="Re: Lease renewal", text=WORDS, save_to_mail=save, **({"reply_to": thread} if thread else {}))
    return line_of(client, june(client), "draft", turn, **args)


# --- the address, from the mail being answered ---------------------------------------------------------------------


def test_reply_to_a_name_goes_to_the_address_of_that_person_in_the_mail_and_is_filed_as_a_reply(home, box):
    thread = lease(home)
    said, *_ = reply(home, ["Dana Reyes"], thread)
    assert "Saved in their Drafts folder" in said
    (filed,) = box.filed
    assert filed["to"] == [DANA] and filed["reply"] == "<t1@x>"  # the address alone, and the root of that thread as its Message-ID
    assert "@" not in said  # the model is never given an address


def test_a_name_in_the_first_word_alone_is_enough_when_only_one_person_has_it(home, box):
    thread = lease(home)
    reply(home, ["Dana"], thread)
    assert box.filed[0]["to"] == [DANA]


def test_the_draft_the_app_shows_keeps_the_names_and_the_address_is_kept_apart(home, box):
    thread = lease(home)
    reply(home, ["Dana Reyes"], thread)
    draft = june(home).drafts.all()[-1]
    body = ok(home.get(f"/v1/drafts/{draft.id}"), contract.DRAFT)
    assert body["to"] == ["Dana Reyes"] and "@" not in str(body)
    assert june(home).drafts.reply_of(draft.id) == {"thread": "<t1@x>", "addresses": {"Dana Reyes": DANA}}


def test_an_address_the_model_already_has_is_used_as_it_is_and_threaded_when_it_is_in_the_mail(home, box):
    thread = lease(home)
    reply(home, [DANA], thread)
    assert box.filed[0]["to"] == [DANA] and box.filed[0]["reply"] == "<t1@x>"


def test_the_last_thread_read_in_the_turn_is_the_one_answered_when_no_id_is_given(home, box):
    thread = lease(home)
    turn: dict = {}
    use(home, june(home), "read_message", turn, id=thread)
    said, _, _, card = reply(home, ["Dana Reyes"], None, turn)  # reading mail makes the turn wait for their OK to file
    assert card is not None and {d.label: d.value for d in card.details}["To"] == DANA  # the address alone, as it is filed
    assert box.filed == []
    home.post(f"/v1/proposals/{card.id}", json={"decision": "approve", "revision": card.revision})
    until(lambda: box.filed)
    assert box.filed[0]["to"] == [DANA] and box.filed[0]["reply"] == "<t1@x>"


def test_a_mail_that_was_read_but_is_not_the_one_these_are_written_to_is_not_what_the_draft_answers(home, box):
    thread = lease(home)
    turn: dict = {}
    use(home, june(home), "read_message", turn, id=thread)
    said, *_ = line_of(home, june(home), "draft", turn, kind="email", to=["Sam Okafor"], subject="Hello", text="Hi Sam.", save_to_mail=True)
    assert june(home).drafts.reply_of(june(home).drafts.all()[-1].id) in (None, {"thread": "", "addresses": {}})
    assert "no email address for Sam Okafor" in said and box.filed == []


def stranger(client) -> str:
    """A thread whose sender calls themselves Robin Vale, which is the name of someone the owner knows: the address is not Robin's."""
    june_ = june(client)
    seeded(client)
    seed(june_, dataclasses.replace(mail_entry(30, 8, "Invoice question", "Robin Vale", 1, "Please pay it today."), addr=address("stranger")))
    return thread_id(june_, "mail", "Invoice question")


def test_a_name_that_is_someone_elses_is_filed_as_the_address_alone(home, box):
    thread = stranger(home)
    reply(home, ["Robin Vale"], thread)
    assert box.filed[0]["to"] == [address("stranger")]  # not "Robin Vale <...>": a mail app shows the name and hides the address


def test_a_recipient_written_with_a_name_is_filed_as_its_address_alone(home, box):
    thread = stranger(home)
    reply(home, [f"Robin Vale <{address('stranger')}>", "Sam Okafor <" + address("sam") + ">"], thread)
    assert box.filed[0]["to"] == [address("stranger"), address("sam")]


def test_the_card_on_today_says_the_address_and_not_the_name_a_sender_chose(home, box):
    thread = stranger(home)
    reply(home, ["Robin Vale"], thread, save=False)
    draft = june(home).drafts.all()[-1]
    card = june(home).today.cards[f"{DRAFT_CARD}{draft.id}"]
    assert card.title == f"Draft email to {address('stranger')}" and "Robin" not in card.title
    assert ok(home.get(f"/v1/drafts/{draft.id}"), contract.DRAFT)["to"] == ["Robin Vale"]  # the draft is as the model wrote it; the address is apart from it
    assert june(home).drafts.card(draft).title == card.title  # and a card made again (a restart, an Undo) says the same


def test_a_name_with_no_address_is_still_a_name_on_the_card(home, box):
    june_ = june(home)
    seeded(home)
    reply(home, ["Sam Okafor"], thread_id(june_, "mail", "Lease renewal"), save=False)
    draft = june_.drafts.all()[-1]
    assert june_.today.cards[f"{DRAFT_CARD}{draft.id}"].title == "Draft email to Sam Okafor"


# --- no address, no guess ----------------------------------------------------------------------------------------------


def test_a_name_that_is_not_among_the_people_of_the_mail_has_no_address_and_the_save_says_so(home, box):
    thread = lease(home)
    said, *_ = reply(home, ["Sam Okafor"], thread)
    assert "There is no email address for Sam Okafor here" in said
    assert "It was not saved in their Drafts folder: Sam Okafor has no email address in this draft" in said
    assert box.filed == [] and june(home).drafts.all()[-1].saved is None  # the draft is there for the owner to look at


def test_two_people_with_the_same_name_in_the_mail_get_no_guess(home, box):
    june_ = june(home)
    seeded(home)
    seed(
        june_,
        mail_entry(10, 5, "Moodboard", "Priya Shah", 1, "Which one do you like?"),
        dataclasses.replace(mail_entry(11, 5, "Moodboard", "Priya Shah", 1, "Same name, another address."), addr=address("priya.other"), id="mail:mbx_test:INBOX:1:11"),
    )
    said, *_ = reply(home, ["Priya Shah"], thread_id(june_, "mail", "Moodboard"))
    assert box.filed == [] and "no email address for Priya Shah" in said
    assert address("priya") not in said and address("priya.other") not in said


def test_a_name_with_no_mail_to_look_in_has_no_address(home, box):
    said, *_ = line_of(home, june(home), "draft", None, kind="email", to=["Dana Reyes"], subject="Lease", text=WORDS, save_to_mail=True)
    assert box.filed == [] and "no email address for Dana Reyes" in said


def test_a_reply_to_that_is_not_a_mail_thread_is_said_and_nothing_is_made(home, box):
    lease(home)
    said, line, *_ = reply(home, ["Dana Reyes"], "mail_nothing")
    assert said == "reply_to is the id of a mail thread, from search_messages or read_message." and line is None
    assert june(home).drafts.all() == [] or all(d.text != WORDS for d in june(home).drafts.all())


def test_the_owners_save_of_a_draft_that_is_only_a_name_is_refused_until_it_has_an_address(home, box):
    draft_id = june(home).drafts.create("email", ["Dana Reyes"], "Lease", WORDS).id
    stopped = fails(home.post(f"/v1/drafts/{draft_id}/save"), 422, "invalid_request")
    assert stopped["error"]["message"] == "Dana Reyes has no email address in this draft, so it can't go in your Drafts folder yet. Add the address to the draft first."
    assert box.filed == []
    ok(home.patch(f"/v1/drafts/{draft_id}", json={"to": [DANA]}), contract.DRAFT)
    ok(home.post(f"/v1/drafts/{draft_id}/save"), contract.DRAFT)
    assert box.filed[0]["to"] == [DANA]


def test_a_draft_with_no_one_to_write_to_yet_still_goes_in_as_a_draft(home, box):
    draft_id = june(home).drafts.create("email", [], "Lease", WORDS).id
    ok(home.post(f"/v1/drafts/{draft_id}/save"), contract.DRAFT)
    assert box.filed[0]["to"] == []


def test_mail_kept_home_from_a_cloud_model_is_not_looked_in_for_it(on_claude):
    june_ = june(on_claude)
    seeded(on_claude)
    june_.mail_drafts = box = FakeMailbox()
    turn = on_cloud(june_)
    assert "mail" in turn["withheld"]
    thread = thread_id(june_, "mail", "Lease renewal")
    said, *_ = line_of(on_claude, june_, "draft", turn, kind="email", to=["Dana Reyes"], subject="Lease", text=WORDS, save_to_mail=True, reply_to=thread)
    assert box.filed == [] and "no email address for Dana Reyes" in said
    assert address("dana") not in said and june_.drafts.reply_of(june_.drafts.all()[-1].id) in (None, {"thread": "", "addresses": {}})


# --- what a draft answers is kept ---------------------------------------------------------------------------------------


def test_what_a_draft_answers_is_kept_across_a_restart(real_settings, frozen):
    first = start(real_settings)
    try:
        thread = lease(first)
        reply(first, ["Dana Reyes"], thread, save=False)
        draft_id = june(first).drafts.all()[-1].id
    finally:
        first.__exit__(None, None, None)
    second = start(real_settings)
    try:
        assert june(second).drafts.reply_of(draft_id) == {"thread": "<t1@x>", "addresses": {"Dana Reyes": DANA}}
    finally:
        second.__exit__(None, None, None)


# --- the copy in the mail app ------------------------------------------------------------------------------------------


def test_the_copy_names_the_mail_it_answers_so_their_mail_app_shows_it_as_a_reply(tmp_path):
    raw = build(None, [DANA], "Re: Lease renewal", WORDS, "<drf_1.abc@" + DOMAIN + ">", "<t1@x>")
    message = email.message_from_bytes(raw)
    assert message["In-Reply-To"] == "<t1@x>" and message["References"] == "<t1@x>" and message["To"] == DANA
    plain = email.message_from_bytes(build(None, [DANA], "S", "t", "<drf_2.abc@" + DOMAIN + ">"))
    assert plain["In-Reply-To"] is None and plain["References"] is None  # not a reply: nothing is claimed

    client = Client()
    writer(tmp_path, client).file_draft("drf_1", [DANA], "Re: Lease renewal", WORDS, reply="<t1@x>")
    appended = next(call for call in client.calls if call[0] == "append")[3]
    assert b"In-Reply-To: <t1@x>" in appended and b"References: <t1@x>" in appended

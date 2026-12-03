"""Facts from mail sent by someone the owner never wrote to wait for the owner before they reach the wiki."""

from __future__ import annotations

import pytest

from fake_imap import address as address_of
from fake_imap import make_mail
from inbox_rig import rig as shared_rig
from inbox_rig import when
from june_server.inbox.store import InboxStore
from june_server.inbox import learn
from june_server.memory import review
from june_server.memory.held import HeldFacts, held_path
from test_mail import add_account

_first_time = InboxStore.first_time


@pytest.fixture
def rig(shared_rig, monkeypatch):
    """The shared rig, with the real check of who the owner has written to put back."""
    monkeypatch.setattr(InboxStore, "first_time", _first_time)
    return shared_rig


FACTS = [
    {"about": "Robin Vale", "kind": "person", "fact": "Robin Vale is a friend from the old neighborhood."},
    {"about": "Robin Vale", "kind": "person", "fact": "Robin Vale booked Corner Cafe for Saturday."},
    {"about": "Corner Cafe", "kind": "place", "fact": "Corner Cafe is a small place near the park."},
    {"about": "Saturday dinner", "kind": "project", "fact": "Dinner on Saturday at 19:30."},
]


def dinner(rig, box, sender="robin", mid="d1"):
    box.add("INBOX", when(days=2), make_mail(sender, "owner", "Saturday dinner?", "Free Saturday? I booked Corner Cafe.", when(days=2), mid, name="Robin Vale"))
    rig.brain.when("Saturday dinner", facts=FACTS)


def held(rig) -> HeldFacts:
    return HeldFacts(held_path(rig.state.settings.server.data_dir / "mine"))


def pages(rig):
    return [page for page in rig.state.mine.store.pages() if page.facts]


def decide(rig, ident, action):
    waiting = review.waiting(rig.state.mine.store.pages(), held(rig).all())
    item = next(item for item in waiting if item.fact.id == ident)
    review._decide(rig.state.mine.store, item, action, held(rig))
    return item


def test_a_stranger_writes_no_fact_into_the_wiki_and_waits_on_the_review_list(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    assert pages(rig) == []  # nothing on any page
    waiting = review.waiting(rig.state.mine.store.pages(), held(rig).all())
    assert len(waiting) == learn.MOST_FIRST_TIME_FACTS < learn.MOST_FACTS  # a smaller cap than a known sender
    assert {item.fact.text for item in waiting} == {FACTS[0]["fact"], FACTS[1]["fact"]}  # the first two the model gave
    assert all(item.pending and item.fact.origin == "outside" for item in waiting)


def test_the_same_mail_from_someone_the_owner_wrote_to_files_as_before(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    box.add("Sent Messages", when(days=5), make_mail("owner", "robin", "Hello", "Nice to meet you.", when(days=5), "s0"))
    add_account(rig)
    rig.cycle()
    assert len(rig.facts("Robin Vale")) == 2 and rig.facts("Corner Cafe")  # up to MOST_FACTS, none held
    assert held(rig).all() == []
    assert review.waiting(rig.state.mine.store.pages(), []) == []


def test_keeping_a_held_fact_files_it_as_outside_and_kept(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    first = held(rig).all()[0]
    decide(rig, first["id"], "keep")
    page = rig.state.mine.store.find(first["page"])
    fact = next(fact for fact in page.facts if fact.text == first["text"])
    assert fact.origin == "outside" and fact.kept and fact.source.kind == "mail"
    assert first["id"] not in {item["id"] for item in held(rig).all()}
    assert len(held(rig).all()) == learn.MOST_FIRST_TIME_FACTS - 1
    assert review.waiting(rig.state.mine.store.pages(), held(rig).all())[0].fact.id != first["id"]


def test_removing_a_held_fact_leaves_nothing(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    for item in held(rig).all():
        decide(rig, item["id"], "remove")
    assert held(rig).all() == [] and pages(rig) == []
    assert review.waiting(rig.state.mine.store.pages(), held(rig).all()) == []


def test_the_review_command_lists_and_keeps_a_held_fact(rig, capsys):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    first = held(rig).all()[0]
    data = rig.state.settings.server.data_dir
    say = []
    assert review.run(["--data-dir", str(data), "review"], ask=lambda _: "s", say=say.append) == 0
    assert any("first-time sender" in line and first["id"] in line for line in say)
    assert review.run(["--data-dir", str(data), "keep", first["id"]], say=say.append) == 0
    assert first["text"] in rig.facts(first["page"])


def test_a_reply_from_the_owner_files_the_thread_as_a_known_one(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    assert len(held(rig).all()) == 2
    box.add("Sent Messages", when(hours=3), make_mail("owner", "robin", "Re: Saturday dinner?", "Yes, see you there.", when(hours=3), "d2", reply_to="d1"))
    rig.cycle()
    assert held(rig).all() == [] and len(rig.facts("Robin Vale")) == 2


def test_a_held_fact_is_still_cleaned_of_secrets(rig):
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=1), make_mail("robin", "owner", "Door", "The door code is below.", when(days=1), "k1", name="Robin Vale"))
    rig.brain.when("Door", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Robin Vale lives at the red door, card 4111 1111 1111 1111."},
                                  {"about": "Robin Vale", "kind": "person", "fact": "Robin Vale lives near the park."}])
    add_account(rig)
    rig.cycle()
    assert [item["text"] for item in held(rig).all()] == ["Robin Vale lives near the park."]


def test_forgetting_the_mail_source_clears_the_waiting_facts(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    assert held(rig).all()
    rig.client.delete("/v1/sources/mail", params={"forget": "true"})
    assert held(rig).all() == []


def test_a_removed_fact_does_not_come_back_when_the_owner_replies(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    removed = held(rig).all()[0]
    decide(rig, removed["id"], "remove")
    rig.brain.carry = True  # the model starts from its notes, which still hold the removed fact
    box.add("Sent Messages", when(hours=3), make_mail("owner", "robin", "Re: Saturday dinner?", "Yes.", when(hours=3), "d2", reply_to="d1"))
    rig.cycle()
    assert removed["text"] not in rig.facts(removed["page"])
    assert removed["text"] not in [item["text"] for item in held(rig).all()]


def test_a_fact_already_handled_is_not_filed_from_an_old_list(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    first = held(rig).all()[0]
    waiting = review.waiting(rig.state.mine.store.pages(), held(rig).all())
    item = next(item for item in waiting if item.fact.id == first["id"])
    rig.client.delete("/v1/sources/mail", params={"forget": "true"})  # forgotten while the list was open
    review._decide(rig.state.mine.store, item, "keep", held(rig))
    assert pages(rig) == []


def test_a_sender_name_with_brackets_can_still_be_kept(rig):
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=1), make_mail("robin", "owner", "Hello", "Hi there.", when(days=1), "b1", name="Robin [Vale]"))
    rig.brain.when("Hello", facts=[{"about": "Robin [Vale]", "kind": "person", "fact": "Robin writes from the old neighborhood."}])
    add_account(rig)
    rig.cycle()
    first = held(rig).all()[0]
    decide(rig, first["id"], "keep")
    assert held(rig).all() == [] and any(page.facts for page in rig.state.mine.store.pages())


def test_older_sent_mail_does_not_file_what_waits(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    waiting = held(rig).all()
    rig.inbox.store.note_wrote_to([address_of("robin")])
    rig.cycle()
    assert held(rig).all() == waiting and pages(rig) == []  # only the owner's decision files it


def test_mail_that_only_says_it_is_from_the_owner_does_not_make_a_sender_known(rig):
    login = address_of("owner")
    box = rig.box = rig.mailbox(login)
    dinner(rig, box)
    add_account(rig, box_user=login)
    # An inbox message that claims to come from the owner, to the stranger, is not proof of having written to them.
    box.add("INBOX", when(days=1), make_mail("owner", "robin", "Re: Saturday dinner?", "Sure.", when(days=1), "d9", reply_to="d1"))
    rig.cycle()
    assert rig.inbox.store.thread(held(rig).all()[0]["key"]) is not None
    assert address_of("robin") not in {a for (a,) in rig.inbox.store._db.execute("SELECT addr FROM wrote_to")}
    assert pages(rig) == [] and held(rig).all()


def test_the_held_file_is_private(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box)
    add_account(rig)
    rig.cycle()
    assert held_path(rig.state.settings.server.data_dir / "mine").stat().st_mode & 0o077 == 0


def test_a_sender_address_is_not_split_at_commas(rig):
    box = rig.box = rig.mailbox()
    dinner(rig, box, sender='"x,%s,y"' % address_of("robin"))
    box.add("Sent Messages", when(days=5), make_mail("owner", "robin", "Hello", "Hi.", when(days=5), "s0"))
    add_account(rig)
    rig.cycle()
    assert held(rig).all() and pages(rig) == []


def _at(text):
    """Test addresses are written with a ~ where the @ goes, and made here: the repo check refuses any address written out in a file
    (even a made-up one on a reserved name), as ``fake_imap.address`` does for the others."""
    return text.replace(b"~", b"@") if isinstance(text, bytes) else text.replace("~", "@")


# --- the From header on every Python the server runs on -------------------------------------------------------
# Every case has the same answer on 3.12, 3.13 and 3.14: the sender is read from the header as it was sent.


@pytest.mark.parametrize(
    ("header", "name", "address"),
    [
        (_at("Robin [Vale] <robin~example.org>"), "Robin [Vale]", _at("robin~example.org")),  # brackets, unquoted
        (_at('"Robin [Vale]" <robin~example.org>'), "Robin [Vale]", _at("robin~example.org")),
        (_at('"Vale, Robin" <robin~example.org>'), "Vale, Robin", _at("robin~example.org")),  # a comma in a quoted name
        (_at("Robin (Vale) <robin~example.org>"), "Robin", _at("robin~example.org")),  # a comment is not part of the name
        (_at("Robin <robin~example.org>"), "Robin", _at("robin~example.org")),
        (_at("robin~example.org"), "", _at("robin~example.org")),
        (_at("<robin~example.org>"), "", _at("robin~example.org")),
        (_at('"Ops <West>" <robin~example.org>'), "Ops <West>", _at("robin~example.org")),  # brackets inside a quoted name are not a mailbox
        (_at("robin~example.org (Team, West)"), "Team, West", _at("robin~example.org")),  # a comma in a comment is not a list
        (_at("Robin (Team, West) <robin~example.org>"), "Robin", _at("robin~example.org")),
        (_at("Robin <robin~example.org (work)>"), "Robin", _at("robin~example.org")),  # a comment inside the brackets
        (_at("robin ~ example.org (work)"), "work", _at("robin~example.org")),  # spaces around a comment next to the @ are folding
        (_at("robin(a)~example.org"), "a", _at("robin~example.org")),
        (_at("Robin <ro(note).bin~example.org>"), "Robin", _at("ro.bin~example.org")),  # a comment next to a dot is folding
        (_at('"a  b"~example.org'), "", _at('"a  b"~example.org')),  # the spaces in a quoted local part are kept: not the same mailbox as "a b"
        (_at('"a b"~example.org'), "", _at('"a b"~example.org')),
        (_at('Robin <"a,b~example.com"~example.net>'), "Robin", _at('"a,b~example.com"~example.net')),  # a quoted local part may hold a comma and an @
        (_at("known~example.org <mallory~example.net>"), "", _at("mallory~example.net")),  # a name that is an address is not the address
    ],
)
def test_the_from_header_is_read_whatever_the_name_holds(header, name, address):
    from june_server.inbox.mailparse import sender_of

    assert sender_of(header) == (name, address)


@pytest.mark.parametrize(
    "header",
    [
        "",
        "Robin [Vale]",
        "=?utf-8?q?Robin?=",  # an encoded word alone: no address in it
        "Robin <>",
        _at("Robin <ro(note)bin ~ example.org>"),  # a comment inside a word is not glued: two fragments are not one local part
        _at("Robin <ro(note)bin~example.org>"),
        _at("<~example.org>"),
        _at("mallory~example.net, Known <known~example.org>"),  # two mailboxes, the known one last
        _at("Known <known~example.org>, mallory~example.net"),  # and the other way round
        _at("Known <known~example.org>; mallory~example.net"),
        _at("Known: mallory~example.net, <known~example.org>;"),
        _at("Robin <a~example.org> <c~example.com>"),
        _at("Robin <a~example.org>, <c~example.com>"),
        _at("Robin <ro bin~example.org>"),
        _at('Robin <"a" b~example.org>'),
        _at("Robin <a~example.org"),
    ],
)
def test_a_header_that_does_not_name_exactly_one_mailbox_has_no_sender(header):
    from june_server.inbox.mailparse import sender_of

    assert sender_of(header)[1] == ""


def test_an_encoded_name_never_adds_an_address_to_the_header():
    from june_server.inbox.mailparse import decoded, sender_of

    for header in (
        _at("=?utf-8?q?Known_=3Cknown=40example.org=3E?= <mallory~example.net>"),  # decodes to a name with an address in brackets
        _at("=?utf-8?q?known=40example.org=2C?= <mallory~example.net>"),  # decodes to an address and a comma
    ):
        name, address = sender_of(header)
        assert address == _at("mallory~example.net")  # the mailbox is what the header says, not what an encoded word decodes to
        assert _at("known~example.org") in decoded(name)  # it is only the name's text


def test_mail_from_such_headers_is_filed_under_the_mailbox_in_it_or_not_at_all():
    from fake_imap import address, make_mail
    from june_server.inbox.mailparse import parse

    def read(from_header: str):
        raw = make_mail("robin", "owner", "Hello", "Hi there.", when(days=1), "m1").replace(b"From: " + address("robin").encode(), b"From: " + from_header.encode(), 1)
        return parse(raw)

    mail = read(_at("Robin [Vale] <robin~example.org>"))
    assert mail is not None and (mail.from_name, mail.from_addr) == ("Robin [Vale]", _at("robin~example.org"))
    mail = read(_at("known~example.org <mallory~example.net>"))
    assert mail is not None and mail.from_addr == _at("mallory~example.net")
    assert read(_at("mallory~example.net, Known <known~example.org>")) is None
    mail = read(_at("=?utf-8?q?Known_=3Cknown=40example.org=3E?= <mallory~example.net>"))
    assert mail is not None and mail.from_addr == _at("mallory~example.net") and mail.from_name == _at("Known <known~example.org>")


def test_two_quoted_mailboxes_that_differ_only_in_spaces_are_two_mailboxes():
    from june_server.inbox.mailparse import sender_of

    assert sender_of(_at('"a  b"~example.org'))[1] != sender_of(_at('"a b"~example.org'))[1]


def test_a_literal_utf8_name_and_commented_recipients_are_read_and_safe_to_store():
    from fake_imap import address, make_mail
    from june_server.inbox.mailparse import parse

    raw = make_mail("robin", "owner", "Hello", "Hi there.", when(days=1), "m9")
    raw = raw.replace(b"From: " + address("robin").encode(), _at("From: Rôbin Valé <robin~example.org>").encode(), 1)
    raw = raw.replace(b"To: " + address("owner").encode(), _at(b"To: owner~example.org (Team, West), Sam <sam~example.org>"), 1)
    mail = parse(raw)
    assert mail is not None and (mail.from_name, mail.from_addr) == ("Rôbin Valé", _at("robin~example.org"))
    mail.from_name.encode("utf-8")  # no surrogate characters: a database takes it
    assert mail.to == [_at("owner~example.org"), _at("sam~example.org")] and mail.to_names == ["Team, West", "Sam"]


def test_a_comment_after_the_last_recipient_is_not_another_recipient():
    from june_server.inbox.mailparse import _addressed_to_one, recipients_of

    assert recipients_of(_at("a~example.org, b~example.org (the team)")) == [("", _at("a~example.org")), ("the team", _at("b~example.org"))]
    assert _addressed_to_one({"To": _at("Team: a~example.org, b~example.org; (note)")})  # two people and a comment: still addressed to two, not three
    assert not _addressed_to_one({"To": _at("a~example.org, b~example.org, c~example.org")})


def test_a_long_run_of_spaces_in_a_header_is_not_slow():
    import time

    from june_server.inbox.mailparse import sender_of

    for header in ("a" + " " * 200_000 + "(c)" + " " * 200_000 + _at("~example.org"), "Robin <" + "a ." * 60_000 + _at("b~example.org>"), " " * 400_000 + "x"):
        started = time.perf_counter()
        sender_of(header)
        assert time.perf_counter() - started < 5  # linear: a few milliseconds; the old rescan took minutes on this much


def test_a_folded_address_is_read_however_long_the_folding_is_but_a_long_address_is_not():
    from june_server.inbox.mailparse import sender_of

    folded = _at("robin" + " " * 1500 + "~" + " " * 1500 + "example.org")  # spaces from folding, then a short address
    assert sender_of(_at("Robin <(c)" + folded + ">"))[1] == _at("robin~example.org")
    assert sender_of(_at("Robin <" + "a" * 400 + "~example.org>"))[1] == ""  # no mailbox is that long


def test_only_a_space_and_a_tab_are_folding_any_other_blank_is_never_rewritten_away():
    from june_server.inbox.mailparse import sender_of

    nbsp = "\u00a0"
    # A no-break space beside a dot in the local part is not folding: the address is refused, never made into another mailbox.
    for blank in (nbsp, "\u2003", "\u3000"):
        assert sender_of(_at("Robin <ro(note)" + blank + ".bin ~ example.org>"))[1] == ""
        assert sender_of(_at("Robin <ro" + blank + ".bin~example.org>"))[1] == ""
        assert sender_of(_at("Robin <robin" + blank + "~example.org (work)>"))[1] == ""
    # A tab does fold.
    assert sender_of(_at("Robin <ro(note)\t.\tbin\t~\texample.org>"))[1] == _at("ro.bin~example.org")

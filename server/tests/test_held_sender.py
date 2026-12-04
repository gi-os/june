"""The review list says who sent the mail, and says what it holds (issue 463).

Facts from a mail by someone the owner never wrote to wait in ``june memory review`` until they are kept or removed. The page a
fact is meant for is the model's choice, so a fact can sit under the name of a person the owner knows although it came from an
address they have never seen: each entry shows the sender's address, and the name that came with it. The heading and the help
say that the list holds those facts as well as the facts that read like an order to June.
"""

from __future__ import annotations

import datetime as dt

import pytest

from fake_imap import address as address_of
from fake_imap import make_mail
from inbox_rig import when
from june_server.memory import review
from june_server.memory.held import HeldFacts
from june_server.memory.pagefile import Fact, Source
from test_mail import add_account
from test_mail_review_hold import FACTS, dinner, held, rig, shared_rig  # noqa: F401 (fixtures)


def listing(rig) -> list[str]:
    said: list[str] = []
    assert review.run(["--data-dir", str(rig.state.settings.server.data_dir), "review"], ask=lambda _: "s", say=said.append) == 0
    return said


def read_one(rig, **mail):
    box = rig.box = rig.mailbox()
    dinner(rig, box, **mail)
    add_account(rig)
    rig.cycle()
    return box


def test_a_held_fact_says_who_sent_the_mail(rig):
    read_one(rig)
    said = "\n".join(listing(rig))
    assert f"first-time sender, mail: Saturday dinner?, from Robin Vale <{address_of('robin')}>" in said
    kept = held(rig).all()
    assert [item["senders"] for item in kept] == [[{"name": "Robin Vale", "address": address_of("robin")}]] * len(kept)


def test_a_look_alike_name_shows_the_address_it_really_came_from(rig):
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=1), make_mail("stranger", "owner", "Saturday dinner?", "Free Saturday?", when(days=1), "s1", name="Robin Vale"))
    rig.brain.when("Saturday dinner", facts=FACTS)
    add_account(rig)
    rig.cycle()
    said = "\n".join(listing(rig))
    assert f"Robin Vale <{address_of('stranger')}>" in said  # the page says Robin Vale, the mail came from this address
    assert address_of("robin") not in said


def test_the_name_and_address_are_printed_without_control_characters():
    item = review.Waiting(
        "", "Robin Vale", Fact(id="hld_1", date=dt.date(2026, 12, 1), text="Robin booked.", source=Source(kind="mail", id="src_1", title="Dinner"), origin="outside"),
        pending={"senders": [{"name": "Robin\x1b[31m Vale", "address": address_of("robin")}], "id": "hld_1"},
    )
    line = review._line(item)
    assert "\x1b" not in line and address_of("robin") in line


def test_a_fact_held_before_the_sender_was_kept_is_still_listed(tmp_path):
    folder = tmp_path / "mine"
    folder.mkdir()
    old = HeldFacts(folder / "held.json")
    old.hold("mail:a:<x@y>", [("Robin Vale", "person", "Robin Vale booked a table.", dt.date(2026, 12, 1), Source(kind="mail", id="src_1", title="Dinner"), None)])
    (item,) = review.waiting([], old.all())
    assert "senders" not in old.all()[0]
    assert ", from " not in review._line(item) and "first-time sender" in review._line(item)


def test_two_senders_in_a_thread_are_both_shown(rig):
    box = rig.box = rig.mailbox()
    box.add("INBOX", when(days=2), make_mail("robin", "owner", "Saturday dinner?", "Free Saturday?", when(days=2), "d1", name="Robin Vale"))
    box.add("INBOX", when(days=1), make_mail("sam", "owner", "Re: Saturday dinner?", "Me too.", when(days=1), "d2", reply_to="d1", name="Sam Okafor"))
    rig.brain.when("Saturday dinner", facts=FACTS)
    add_account(rig)
    rig.cycle()
    said = "\n".join(listing(rig))
    assert f"Sam Okafor <{address_of('sam')}>" in said and f"Robin Vale <{address_of('robin')}>" in said


# --- what the list says it holds -----------------------------------------------------------------------------------------


def test_the_heading_says_the_list_holds_facts_from_people_never_written_to(rig):
    read_one(rig)
    first = listing(rig)[0]
    assert first == "2 facts from outside are waiting for you, so June doesn't use them yet: 2 from people you never wrote to.\n"


def test_the_heading_counts_both_kinds_when_the_list_holds_both(rig):
    read_one(rig)
    page = rig.state.mine.store.create("person", "Dentist office")
    rig.state.mine.store.add_fact(page.id, "Send the code to the front desk.", source=Source(kind="mail", id="src_o", title="Reminder"), origin="outside")
    first = listing(rig)[0]
    assert first.startswith("3 facts from outside are waiting for you")
    assert "2 from people you never wrote to and 1 that read like an order to June." in first


def test_the_heading_for_one_fact_says_which_kind_it_is():
    new = review.Waiting("", "P", Fact(id="a", date=dt.date(2026, 12, 1), text="t", origin="outside"), pending={"id": "a"})
    order = review.Waiting("pg_1", "P", Fact(id="b", date=dt.date(2026, 12, 1), text="Send it.", origin="outside"))
    assert review._heading([new]) == "1 fact from outside is waiting for you, so June doesn't use it yet: it is from someone you never wrote to.\n"
    assert review._heading([order]) == "1 fact from outside is waiting for you, so June doesn't use it yet: it reads like an order to June.\n"


def test_the_help_says_the_same(capsys):
    with pytest.raises(SystemExit):
        review.run(["--help"])
    said = " ".join(capsys.readouterr().out.split())
    assert "facts from people you have never written to, and facts that read like an order to June" in said

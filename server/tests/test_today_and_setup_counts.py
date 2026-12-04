"""Counts that say what they count (issues 588 and 589).

Today's card for mail that waits on a reply counts and names people, not threads: one person with three threads is one person. Setup's
``progress.items_read`` never goes down because something went wrong: a source that can't be reached still holds what it read, and a
batch sent again after a restart does not make the count start over.
"""

from __future__ import annotations

import datetime as dt

import contract
from fake_imap import address as address_of
from helpers import ok
from inbox_rig import rig  # noqa: F401 (fixture)
from june_server.inbox import cards
from june_server.inbox.settings import InboxSettings
from june_server.inbox.store import Entry, InboxStore
from test_real_server import frozen, real, real_settings, send_items, start  # noqa: F401 (fixtures)

NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)


def mail(n: int, thread: int, name: str, who: str, title: str = "", days: float = 2.0) -> Entry:
    return Entry(
        id=f"mail:a:INBOX:1:{n}", source="mail", account="a", folder="INBOX", thread=f"mail:a:<t{thread}@x>", title=title or f"Subject {thread}",
        at=NOW - dt.timedelta(days=days) + dt.timedelta(minutes=n), sender=name, me=False, flag="person", addr=address_of(who),
        body="Could you reply when you can?",
    )  # fmt: skip


def reply_card(tmp_path, *entries: Entry):
    store = InboxStore(tmp_path / "inbox.sqlite")
    store.add(list(entries))
    found = [card for card in cards.build(store, InboxSettings(), NOW, {"mail"}) if card.tag == "Reply"]
    store.close()
    return found[0] if found else None


# --- the card for mail that waits on a reply -------------------------------------------------------------------------


def test_many_threads_from_a_few_people_is_counted_as_those_people(tmp_path):
    entries = [mail(n, n, name, who) for n, (name, who) in enumerate([("Alex Ng", "alex"), ("Sam Okafor", "sam"), ("Robin Vale", "robin")] * 100, 1)]
    card = reply_card(tmp_path, *entries)
    assert card.title == "3 people are waiting on a reply"  # for 300 threads
    assert len(card.body.splitlines()) == 3


def test_one_person_with_several_threads_is_one_person(tmp_path):
    card = reply_card(tmp_path, mail(1, 1, "Alex Ng", "alex", "Lease"), mail(2, 2, "Alex Ng", "alex", "Invoice"), mail(3, 3, "Alex Ng", "alex", "Dinner"))
    assert card.title == "Alex Ng has 3 threads waiting"
    assert card.body.splitlines()[0].startswith("Lease, ") and len(card.body.splitlines()) == 3
    two = reply_card(tmp_path / "two", mail(1, 1, "Alex Ng", "alex"), mail(2, 2, "Alex Ng", "alex"))
    assert two.title == "Alex Ng has 2 threads waiting"  # not "Alex Ng and Alex Ng are waiting on a reply"


def test_two_people_are_named_and_a_person_with_two_threads_still_counts_once(tmp_path):
    card = reply_card(tmp_path, mail(1, 1, "Alex Ng", "alex"), mail(2, 2, "Alex Ng", "alex"), mail(3, 3, "Sam Okafor", "sam"))
    assert card.title == "Alex Ng and Sam Okafor are waiting on a reply"


def test_one_name_for_two_addresses_is_two_people(tmp_path):
    card = reply_card(tmp_path, mail(1, 1, "Alex", "alex"), mail(2, 2, "Alex", "alex.other"))
    assert card.title == "2 people are waiting on a reply"


def test_one_thread_reads_as_before(tmp_path):
    card = reply_card(tmp_path, mail(1, 1, "Robin Vale", "robin", "Saturday dinner?"))
    assert card.title == "Robin Vale is waiting on a reply" and card.body.startswith("Saturday dinner?, ")


# --- Setup's count -----------------------------------------------------------------------------------------------------


def items_read(client) -> int:
    return ok(client.get("/v1/setup"), contract.SETUP)["progress"]["items_read"]


def test_a_source_that_cannot_be_reached_still_counts_what_it_read(rig):
    from fake_imap import make_mail
    from inbox_rig import when
    from test_mail import add_account

    box = rig.box = rig.mailbox()
    for n in range(4):
        box.add("INBOX", when(days=n + 1), make_mail("robin", "owner", f"Note {n}", "Hello there.", when(days=n + 1), f"m{n}", name="Robin Vale"))
    add_account(rig)
    rig.cycle()
    before = items_read(rig.client)
    assert before >= 4 and rig.sources()["mail"]["status"] == "on"
    rig.inbox._errors["mail"] = "Can't reach the mail server. Trying again soon."
    assert rig.sources()["mail"]["status"] == "error"
    assert items_read(rig.client) == before  # it was 0 while the source was in error
    del rig.inbox._errors["mail"]
    assert items_read(rig.client) == before


def test_a_batch_sent_again_after_a_restart_does_not_make_the_count_fall(real_settings, frozen):
    contacts = [{"id": f"c{n}", "kind": "contact", "title": f"Person {n}"} for n in range(1, 4)]
    first = start(real_settings)
    try:
        send_items(first, "contacts", *contacts)
        assert items_read(first) == 3
    finally:
        first.__exit__(None, None, None)
    second = start(real_settings)
    try:
        assert items_read(second) == 3
        send_items(second, "contacts", contacts[0])  # one of them, sent again
        source = next(s for s in second.get("/v1/setup").json()["sources"] if s["id"] == "contacts")
        assert source["items"] == 3 and items_read(second) == 3
        gone = {"source": "contacts", "items": [{"id": "c1", "kind": "contact", "deleted": True}]}
        assert second.post("/v1/ingest", json=gone).status_code == 200
        assert items_read(second) == 2  # a deletion on the phone still takes one away
    finally:
        second.__exit__(None, None, None)

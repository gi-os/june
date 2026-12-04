"""A mail whose From header is not one mailbox is not read, and says so: it is counted in Setup, logged without a word of it, and
not fetched again. A name with an unquoted comma is not a reason to lose a mail."""

from __future__ import annotations

import logging
from email.utils import format_datetime

from fake_imap import address
from inbox_rig import rig, when  # noqa: F401 (the fixture)
from june_server.inbox import mailparse
from test_mail import add_account

ROBIN, SAM, EVIL = address("robin"), address("sam"), address("mallory")


def raw(sender: str | None, subject: str, moment, mid: str) -> bytes:
    head = f"From: {sender}\r\n" if sender is not None else ""
    return (
        f"{head}To: {address('owner')}\r\nSubject: {subject}\r\nDate: {format_datetime(moment)}\r\nMessage-ID: <{'@'.join((mid, 'x.test'))}>\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n\r\nPlease send the signed forms to me today\r\n"
    ).encode()


UNREADABLE = {
    "two mailboxes": f"Robin Vale <{ROBIN}>, Sam Ortega <{SAM}>",
    "two, the known one last": f"{EVIL}, Robin Vale <{ROBIN}>",
    "a group": f"Friends: Robin Vale <{ROBIN}>, {EVIL};",
    "nobody": None,
}


def stored(rig) -> set[str]:
    return {t.title for t in rig.inbox.store.threads("mail")}


def test_a_mail_that_cannot_be_read_is_counted_logged_and_not_fetched_again(rig, caplog):
    box = rig.mailbox()
    when_ = when(days=2)
    box.add("INBOX", when_, raw(f"Robin Vale <{ROBIN}>", "Ordinary mail", when_, "ok"))
    for n, (what, header) in enumerate(UNREADABLE.items()):
        box.add("INBOX", when_, raw(header, f"Odd {n}", when_, f"odd{n}"))
    add_account(rig)
    with caplog.at_level(logging.INFO, logger="june.inbox"):
        rig.cycle()
    assert stored(rig) == {"Ordinary mail"}  # none of the four was kept
    line = rig.sources()["mail"]["detail"]
    assert line == f"Could not read {len(UNREADABLE)} messages"
    said = [r.getMessage() for r in caplog.records if "not read" in r.getMessage()]
    assert len(said) == len(UNREADABLE)  # one line for each, and none holds an address, a name or a word of the mail
    assert not any(ROBIN in m or EVIL in m or "forms" in m or "Odd" in m for m in said)
    # The next round finds the same four: it does not fetch them again, and does not count them twice.
    fetches = len([c for c in box.commands if "FETCH" in c.upper()])
    rig.cycle()
    assert rig.sources()["mail"]["detail"] == f"Could not read {len(UNREADABLE)} messages"
    assert len([c for c in box.commands if "FETCH" in c.upper()]) == fetches


def test_a_mail_deleted_on_the_server_is_no_longer_counted(rig):
    box = rig.mailbox()
    when_ = when(days=2)
    box.add("INBOX", when_, raw(f"Robin Vale <{ROBIN}>, Sam <{SAM}>", "Two", when_, "two"))
    box.add("INBOX", when_, raw(None, "None", when_, "none"))
    add_account(rig)
    rig.cycle()
    assert rig.sources()["mail"]["detail"] == "Could not read 2 messages"
    box.messages.pop(0)  # one is deleted
    rig.cycle()
    assert rig.sources()["mail"]["detail"] == "Could not read 1 message"


def test_a_name_with_an_unquoted_comma_is_read_with_its_one_address_and_no_name():
    assert mailparse.sender_of(f"Vale, Robin <{ROBIN}>") == ("", ROBIN)
    assert mailparse.sender_of(f"x, y, z <{ROBIN}>") == ("", ROBIN)
    assert mailparse.sender_of(f'"Vale, Robin" <{ROBIN}>') == ("Vale, Robin", ROBIN)  # quoted: the name is kept
    # Still no sender: two mailboxes, a mailbox in the name, a group, a second mailbox after the first.
    for header in (
        f"Robin <{ROBIN}>, Sam <{SAM}>", f"{EVIL}, Robin Vale <{ROBIN}>", f"Friends: Robin <{ROBIN}>, {EVIL};",
        f"Vale; Robin <{ROBIN}>", f"Robin <{ROBIN}>,", "",
    ):
        assert mailparse.sender_of(header) == ("", ""), header


def test_a_mail_with_that_name_is_stored_and_not_counted_as_unread(rig):
    box = rig.mailbox()
    when_ = when(days=2)
    box.add("INBOX", when_, raw(f"Vale, Robin <{ROBIN}>", "From a name with a comma", when_, "comma"))
    add_account(rig)
    rig.cycle()
    assert stored(rig) == {"From a name with a comma"}
    assert rig.sources()["mail"].get("detail") is None

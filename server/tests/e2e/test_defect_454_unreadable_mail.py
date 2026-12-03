"""Issue 454: a mail whose From header names two mailboxes, a group or nobody is dropped unread, and nothing says so.

A mail's sender is read as it was sent: one mailbox, or no sender, and a mail June can't read is skipped. The safety change is
right. The gap is that a skipped mail is not kept, counted or logged, so the owner never finds out it came. A mail that
vanishes is how a warning gets missed. At least a count in Setup's mail line or on Today, and one log line for each skipped
mail with no addresses or text; and a mail whose only fault is a comma in the display name should not disappear for that alone.

Where the count shows, and in what words, is for the fix to decide: the checks below look for any of the likely words.
"""

from __future__ import annotations

import datetime as dt
import json
import re

import pytest

from .harness.client import until
from .harness.flows import known_defect
from .harness.mail import MailStandIn, make_mail
from .harness.model import call
from .harness.server import JuneServer

NOTHING = json.dumps({"facts": [], "waiting_on_owner": False, "events": [], "deliveries": [], "promises": []})


def addr(local: str, host: str = "example.test") -> str:
    """A made-up address, put together here so the repository's check does not take it for a real one."""
    return f"{local}@{host}"


ROBIN, SAM = addr("robin.vale"), addr("sam.ortega")
UNREADABLE = {
    "two mailboxes": f"Robin Vale <{ROBIN}>, Sam Ortega <{SAM}>",
    "a group": f"Friends: Robin Vale <{ROBIN}>, {addr('mallory', 'evil.example.test')};",
    "nobody": None,
}
COMMA = f"Vale, Robin <{ROBIN}>"  # an unquoted comma in the name: one person, written carelessly


def with_from(raw: bytes, header: str | None) -> bytes:
    """The mail with its From header replaced (or taken out)."""
    line = b"From: " + header.encode() + b"\r\n" if header else b""
    return re.sub(rb"^From: .*\r?\n", lambda _: line, raw, count=1, flags=re.MULTILINE)


@pytest.fixture(scope="module")
def mail(tmp_path_factory, model):
    model.background("You read one conversation", NOTHING)
    with MailStandIn(tmp_path_factory.mktemp("mail")) as stand_in:
        when = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(hours=3)
        for number, (what, header) in enumerate(UNREADABLE.items()):
            raw = make_mail("someone", "owner", f"Forms ({what})", "Please send the signed forms to me today", when, message_id=f"u{number}")
            stand_in.box.add("INBOX", when, with_from(raw, header))
        stand_in.box.add("INBOX", when, with_from(make_mail("x", "owner", "Comma in the name", "Please send the signed forms to me today", when, message_id="c1"), COMMA))
        stand_in.box.add("INBOX", when, make_mail("ana", "owner", "Trip to the lake", "Shall we go on Saturday?", when, message_id="n1"))
        yield stand_in


@pytest.fixture(scope="module")
def june(model, mail, tmp_path_factory):
    server = JuneServer(tmp_path_factory.mktemp("june"), model_url=model.url, env=mail.env()).start()
    phone = server.pair("iPhone")
    fetched = mail.fetches()
    mail.connect(phone)
    until(lambda: mail.fetches() > fetched, what="June to read the mail")  # (not before: issue 469)
    until(lambda: {s["id"]: s for s in phone.get("/setup").json()["sources"]}["mail"].get("items"), what="the mail to be read")
    yield server
    server.stop()


@known_defect(454, "a mail June cannot read is not counted anywhere the owner looks")
def test_the_owner_is_told_how_many_mails_could_not_be_read(june, phone):
    setup = {s["id"]: s for s in phone.get("/setup").json()["sources"]}["mail"]
    shown = json.dumps(setup) + json.dumps(phone.get("/today").json()["cards"])
    assert re.search(r"(skipp|not (be )?read|n't (be )?read|unread)[^\"]{0,40}|\b3\b[^\"]{0,30}(skipp|read)", shown, re.I), shown[-600:]


@known_defect(454, "a skipped mail leaves no line in the server's log")
def test_each_skipped_mail_leaves_one_line_in_the_log_without_its_words(june):
    said = [line for line in june.log().splitlines() if re.search(r"skipp|could not be read|unreadable|not read", line, re.I)]
    assert len(said) >= len(UNREADABLE), said
    assert not any("example.test" in line or "signed forms" in line for line in said)  # no addresses, no text


@known_defect(454, "a mail with an unquoted comma in the sender's name is dropped for that alone")
def test_a_mail_whose_only_fault_is_a_comma_in_the_name_is_read(june, phone, model):
    model.script(call("search_messages", query="comma"), "Found it.")
    phone.chat("any mail about a comma?")
    found = "\n".join(str(m["content"]) for m in model.last["messages"] if m["role"] == "tool")
    assert "Comma in the name" in found, found

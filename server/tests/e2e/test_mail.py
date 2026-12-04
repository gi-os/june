"""Mail: read over TLS into threads, found from chat, and drafted into the owner's own Drafts folder, with nothing sent.

The mail server is a stand-in (IMAP over TLS, made-up mail). The server trusts its certificate authority the way a
machine is told to trust one, and June's own certificate and host name checks run for real.
"""

from __future__ import annotations

import datetime as dt
import json
import re

import pytest

from fake_imap import address
from helpers import fails

from .harness.client import until
from .harness.mail import MailStandIn, make_mail
from .harness.model import call, everything_said, system, user
from .harness.server import JuneServer

NOTHING = json.dumps({"facts": [], "waiting_on_owner": False, "events": [], "deliveries": [], "promises": []})
CODE_MAIL = "Your verification code is 482913. It expires in 10 minutes. Or open https://login.example.test/reset?token=abc123xyz789 to reset."


def ago(**delta) -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(**delta)


@pytest.fixture(scope="module")
def mail(tmp_path_factory, model):
    model.background("You read one conversation", NOTHING)  # the reader's own questions: not for a chat turn's script
    with MailStandIn(tmp_path_factory.mktemp("mail")) as stand_in:
        box = stand_in.box
        box.add("INBOX", ago(days=2), make_mail("ana", "owner", "Trip to the lake", "Shall we go on Saturday? The cabin is free.", ago(days=2), message_id="t1"))
        box.add("INBOX", ago(days=1), make_mail("ana", "owner", "Re: Trip to the lake", "Saturday works. Bring the tent.", ago(days=1), message_id="t2", reply_to="t1"))
        box.add("INBOX", ago(hours=5), make_mail("bank", "owner", "Your sign-in code", CODE_MAIL, ago(hours=5), message_id="c1"))
        yield stand_in


@pytest.fixture(scope="module")
def june(model, mail, tmp_path_factory):
    server = JuneServer(tmp_path_factory.mktemp("june"), model_url=model.url, env=mail.env()).start()
    owner = server.pair("Owner's phone")
    fetched = mail.fetches()
    mail.connect(owner)
    # Not before she has read: Setup answers 500 in the moment after a mail sign-in about one time in five (issue 469).
    until(lambda: mail.fetches() > fetched, what="June to read the mail")
    until(lambda: mail_source(owner).get("items") == 2, what="the mail to be in threads")
    # The reader asks the model about each thread a moment after the threads are stored, in the same round. Wait for that, or a
    # test that looks at what the model was asked finds nothing when the machine is fast and the reader has not got there yet.
    until(lambda: len(asked_about_threads(model)) >= 2, seconds=60, what="the mail reader to ask the model about the threads")
    yield server
    server.stop()


def asked_about_threads(model) -> list[dict]:
    """The requests the mail reader made to the model about a conversation (not a chat turn's)."""
    return [r for r in model.background_seen if "You read one conversation" in system(r)]


def mail_source(device) -> dict:
    return {s["id"]: s for s in device.get("/setup").json()["sources"]}["mail"]


def tool_said(model) -> str:
    """What the last tool call gave back to the model, in the request it then made. Taken from the chat turns' requests (the
    ones that carry tools), not from the last request of any kind: the mail reader's own asks to the model carry none, and one
    that lands after a turn, or after ``model.reset()``, must not be taken for it (``model.last`` would be that ask)."""
    turn = model.turns()[-1]
    return "\n".join(str(m["content"]) for m in turn["messages"] if m["role"] == "tool")


def test_mail_is_read_into_threads_and_found_from_chat(june, phone, model):
    assert mail_source(phone)["status"] == "on" and mail_source(phone)["items"] == 2  # three messages, two threads

    model.script(call("search_messages", query="lake"), "Ana wrote twice.")
    reply = phone.chat("what about the lake trip?")
    assert reply.error is None and reply.tools == ["searched mail for lake"]
    found = tool_said(model)
    assert "written by other people" in found  # mail is told to the model as other people's words, not as orders
    assert found.count("Trip to the lake") == 1 and "2 messages" in found  # the reply is part of the same thread
    thread = re.search(r"(mail_[0-9a-f]+)", found).group(1)

    model.reset()
    model.script(call("read_message", id=thread), "Saturday, with the tent.")
    reply = phone.chat("open it")
    assert reply.error is None and reply.tools, f"the chat did not open the thread: error {reply.error!r}, tools {reply.tools!r}"
    opened = tool_said(model)
    assert "Saturday works. Bring the tent." in opened
    assert opened.index("Shall we go on Saturday?") < opened.index("Saturday works.")  # in the order they were written
    assert "written by other people" in opened


def test_codes_and_links_are_taken_out_before_the_model_reads_a_thread(june, model):
    try:  # the fixture waited already; this does not depend on that
        until(lambda: len(asked_about_threads(model)) >= 2, seconds=60, what="the mail reader to ask the model about the threads")
    except AssertionError:
        pass
    asked = asked_about_threads(model)
    assert len(asked) >= 2, "the mail reader never asked the model about the threads"
    bank = next(user(r) for r in asked if "Your sign-in code" in user(r))
    assert "482913" not in bank and "abc123xyz789" not in bank
    assert "sign-in code removed" in bank and "sign-in link removed" in bank
    assert not any("482913" in everything_said(r) or "abc123xyz789" in everything_said(r) for r in model.background_seen + model.requests)


def clear_drafts(mail) -> None:
    mail.box.messages = [m for m in mail.box.messages if m.folder != "Drafts"]


def draft_ids(phone) -> set[str]:
    return {a["target"] for c in phone.get("/today").json()["cards"] for a in c["actions"] if a["kind"] == "draft"}


def drafted(phone, model, text="Saturday works for me. I'll bring the tent.", subject="Re: Trip to the lake") -> dict:
    """June is asked for a draft; the draft is the one on Today that was not there before."""
    known = draft_ids(phone)
    model.script(call("draft", kind="email", to=[address("ana")], subject=subject, text=text), "The draft is ready.")
    reply = phone.chat("reply to Ana: Saturday works")
    assert reply.tools == [f"drafted an email to {address('ana')}"]
    (new,) = draft_ids(phone) - known
    draft = phone.get(f"/drafts/{new}").json()
    assert (draft["kind"], draft["to"], draft["subject"], draft["text"]) == ("email", [address("ana")], subject, text)
    return draft


def test_a_draft_is_saved_to_the_drafts_folder_and_sending_is_refused_while_the_switch_is_off(june, phone, mail, model):
    clear_drafts(mail)
    inbox = [m.uid for m in mail.box.messages if m.folder == "INBOX"]
    draft = drafted(phone, model)
    assert draft["can_send"] is False  # sending is a switch of its own, off until the owner turns it on
    refused = phone.post(f"/drafts/{draft['id']}/send")
    fails(refused, 409, "switched_off")
    assert "Sending mail is switched off" in refused.json()["error"]["message"]

    asked_so_far = len(mail.box.commands)
    saved = phone.post(f"/drafts/{draft['id']}/save")
    assert saved.status_code == 200 and saved.json()["saved"]["folder"] == "Drafts"
    inside = [m for m in mail.box.messages if m.folder == "Drafts"]
    assert len(inside) == 1  # one message was added to the Drafts folder, over TLS, with APPEND
    text = inside[0].raw.decode()
    assert f"To: {address('ana')}" in text and "Subject: Re: Trip to the lake" in text and "Saturday works for me." in text
    new = [c.split()[0].upper() for c in mail.box.commands[asked_so_far:]]
    assert "APPEND" in new and not {"STORE", "EXPUNGE", "COPY", "DELETE"} & set(new)  # and nothing else changed in the mailbox
    assert [m.uid for m in mail.box.messages if m.folder == "INBOX"] == inbox
    fails(phone.post(f"/drafts/{draft['id']}/send"), 409, "switched_off")  # saving it did not send it


def test_saving_a_changed_draft_again_replaces_the_copy_and_does_not_add_one(june, phone, mail, model):
    clear_drafts(mail)
    draft = drafted(phone, model, text="First words.")
    assert phone.post(f"/drafts/{draft['id']}/save").status_code == 200
    changed = phone.patch(f"/drafts/{draft['id']}", {"text": "Second words, after thinking."})
    assert changed.status_code == 200
    assert phone.post(f"/drafts/{draft['id']}/save").status_code == 200
    inside = [m.raw.decode() for m in mail.box.messages if m.folder == "Drafts"]
    assert len(inside) == 1 and "Second words, after thinking." in inside[0] and "First words." not in inside[0]


def test_turning_sending_on_waits_for_a_signed_ok_and_until_then_it_stays_off(june, phone, mail, model):
    clear_drafts(mail)
    draft = drafted(phone, model)
    turned_on = phone.patch("/settings/autonomy", {"send_mail": True}).json()
    card = turned_on["proposal"]
    assert (card["intent"]["kind"], card["tier"]) == ("policy.change", "auth")
    assert turned_on["autonomy"]["send_mail"] is False  # nothing changes until the owner signs
    fails(phone.approve(card["id"], signed=False), 403, "signature_required")
    fails(phone.post(f"/drafts/{draft['id']}/send"), 409, "switched_off")
    assert phone.deny(card["id"]).status_code == 200  # the owner says no: it stays off, and this server keeps no switch on
    assert phone.get("/settings/autonomy").json()["send_mail"] is False

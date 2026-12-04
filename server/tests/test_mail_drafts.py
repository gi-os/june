"""Drafts in the owner's own Drafts folder, and sending as its own switch (contract 0.11).

The mailbox is a fake (``fake_mailbox.py``); ``ImapDrafts``, the real writer, is tested against a stand-in IMAP client.
"""

from __future__ import annotations

import imaplib
import json
import re

import pytest
from fastapi.testclient import TestClient

import contract
from fake_mailbox import FakeMailbox, address
from helpers import fails, ok
from phone import Phone
from june_server.app import create_app
from june_server.inbox.accounts import Account, MailAccounts
from june_server.inbox.drafts_folder import Copy, ImapDrafts, build, fingerprint
from june_server.inbox.imap import MailError
from june_server.models import DraftPatch
from fake_anthropic import fake_claude  # noqa: F401 (fixture)
from test_agent_tools import home, line_of, on_cloud, seeded, use  # noqa: F401 (fixture)
from test_claude import claude_settings, on_claude  # noqa: F401 (fixtures)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings  # noqa: F401 (fixtures)
from test_signed_approvals import Device, finished, pair

AUTONOMY = "/v1/settings/autonomy"
DANA = address("dana")
DOMAIN = "draft.june" + ".invalid"


def mid(name: str) -> str:
    return "<" + name + "@" + DOMAIN + ">"

ME = address("me")


@pytest.fixture
def server(settings):
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        client.app.state.june.mail_drafts = FakeMailbox()
        yield client


@pytest.fixture
def phone(server) -> Device:
    return pair(server, "iPhone", Phone())


def patch(device: Device, body: dict):
    return device.client.patch(AUTONOMY, json=body, headers=device._auth())


def state(server):
    return server.app.state.june


def an_email(server, text="Hi Dana, signed and attached.", to=(DANA,)):
    return state(server).drafts.create("email", list(to), "Lease", text).id


def sends(server) -> list:
    return [p for p in state(server).proposals.all() if p.id.startswith("prop_send_")]  # the sending of a draft (the samples have their own)


def mailbox(server) -> FakeMailbox:
    return state(server).mail_drafts


# --- into the Drafts folder -----------------------------------------------------------------------------------


def test_save_puts_an_email_in_the_drafts_folder_and_shows_it_on_the_draft(server, phone):
    draft_id = an_email(server)
    saved = ok(phone.post(f"/v1/drafts/{draft_id}/save"), contract.DRAFT)
    assert saved["saved"]["folder"] == "Drafts" and saved["saved"]["at"]
    assert mailbox(server).filed == [{"draft": draft_id, "to": [DANA], "subject": "Lease", "text": "Hi Dana, signed and attached.", "replaced": None}]
    assert ok(phone.get(f"/v1/drafts/{draft_id}"), contract.DRAFT)["saved"]["folder"] == "Drafts"
    assert sends(server) == []  # nothing waits to be sent: the owner sends it from their mail app


def test_saving_again_replaces_the_copy_and_undo_takes_it_out(server, phone):
    draft_id = an_email(server)
    phone.post(f"/v1/drafts/{draft_id}/save")
    first = next(iter(mailbox(server).inside))
    state(server).drafts.revise(draft_id, DraftPatch(text="Hi Dana, a new version."))
    phone.post(f"/v1/drafts/{draft_id}/save")
    assert mailbox(server).filed[-1]["replaced"] == first and list(mailbox(server).inside.values())[0]["text"] == "Hi Dana, a new version."
    assert len(mailbox(server).inside) == 1  # one copy, never two
    undone = ok(phone.delete(f"/v1/drafts/{draft_id}/save"), contract.DRAFT)
    assert "saved" not in undone and mailbox(server).inside == {}
    # And it is gone for good: undoing twice finds nothing to take out, and says so without failing.
    assert "saved" not in ok(phone.delete(f"/v1/drafts/{draft_id}/save"), contract.DRAFT)


def test_only_an_email_goes_in_the_drafts_folder(server, phone):
    message = state(server).drafts.create("message", ["Dana"], None, "On my way").id
    fails(phone.post(f"/v1/drafts/{message}/save"), 422, "invalid_request")
    fails(phone.post("/v1/drafts/drf_nothing/save"), 404, "not_found")
    assert mailbox(server).filed == []


def test_a_mailbox_that_cannot_be_reached_is_503_and_the_draft_is_not_marked_saved(server, phone):
    draft_id = an_email(server)
    mailbox(server).down = "Could not reach Fastmail."
    stopped = fails(phone.post(f"/v1/drafts/{draft_id}/save"), 503, "unavailable")
    assert stopped["error"]["message"] == "Could not reach Fastmail."
    assert "saved" not in phone.get(f"/v1/drafts/{draft_id}").json()


def test_the_owners_tap_is_enough_but_never_overrides_a_pause_or_a_never(server, phone):
    draft_id = an_email(server)
    patch(phone, {"groups": [{"id": "drafts", "choice": "ask"}]})  # June on her own would ask
    ok(phone.post(f"/v1/drafts/{draft_id}/save"), contract.DRAFT)  # the owner's own tap is the approval
    patch(phone, {"groups": [{"id": "drafts", "choice": "deny"}]})
    stopped = fails(phone.post(f"/v1/drafts/{draft_id}/save"), 409, "conflict")
    assert "Your settings say so" in stopped["error"]["message"] or "allowed" in stopped["error"]["message"]
    patch(phone, {"groups": [{"id": "drafts", "choice": "ask"}]})  # looser: waits for the phone, so it is still Never
    fails(phone.post(f"/v1/drafts/{draft_id}/save"), 409, "conflict")
    state(server).gate.sentinel.autonomy.set({"drafts": "allow"})
    state(server).gate.sentinel.pause("testing", by="test")
    fails(phone.post(f"/v1/drafts/{draft_id}/save"), 409, "paused")


def test_each_save_is_in_the_audit_log_as_mail_draft(server, phone):
    draft_id = an_email(server)
    phone.post(f"/v1/drafts/{draft_id}/save")
    lines = [line for line in state(server).gate.sentinel.tail(30) if line.get("kind") == "mail.draft"]
    assert [line["ev"] for line in lines][:2] == ["check", "result"] and lines[-1]["result"] == "ok"
    assert "Hi Dana" not in json.dumps(lines)  # the words of a draft never go in the log


# --- June's own saves, through the gate -----------------------------------------------------------------------


def draft_and_save(client, state_, turn=None, **more):
    return line_of(client, state_, "draft", turn, kind="email", to=["Dana Reyes"], subject="Lease", text="Hi Dana, signed and attached.", save_to_mail=True, **more)


def test_june_saves_her_draft_in_the_drafts_folder_when_the_group_is_just_do_it(home):
    june = home.app.state.june
    june.mail_drafts = box = FakeMailbox()
    said, *_ = draft_and_save(home, june)
    assert "Saved in their Drafts folder, not sent." in said and len(box.filed) == 1
    saved = june.drafts.all()[-1]
    assert saved.saved is not None and june.drafts.copy_of(saved.id)["message_id"] in box.inside
    assert [p for p in june.proposals.all() if p.id.startswith("prop_send_")] == []  # never a send


def test_after_outside_text_her_save_asks_and_nothing_is_filed(home):
    june = home.app.state.june
    june.mail_drafts = box = FakeMailbox()
    said, *_ = draft_and_save(home, june, turn={"tainted": "mail", "read": True, "sources": {"mail"}})
    assert "needs their OK first" in said or "read" in said.lower()
    assert box.filed == [] and june.drafts.all()[-1].saved is None  # the draft is still there, local, for the owner to look at


def test_a_group_set_to_never_or_ask_stops_her_save_and_the_draft_stays_local(home):
    june = home.app.state.june
    june.mail_drafts = box = FakeMailbox()
    june.gate.sentinel.autonomy.set({"drafts": "ask"})
    said, *_ = draft_and_save(home, june)
    assert "needs their OK" in said and box.filed == []
    june.gate.sentinel.autonomy.set({"drafts": "deny"})
    said, *_ = draft_and_save(home, june)
    assert "not saved in their drafts folder" in said.lower() and box.filed == []
    assert len(june.drafts.all()) >= 2  # both drafts exist, only for the owner


def test_a_draft_without_the_save_flag_stays_local(home):
    june = home.app.state.june
    june.mail_drafts = box = FakeMailbox()
    line_of(home, june, "draft", None, kind="email", to=["Dana Reyes"], subject="Lease", text="Hi Dana.")
    assert box.filed == []


def test_a_cloud_model_has_no_mail_to_quote_while_mail_stays_home_and_its_saved_draft_holds_only_its_own_words(on_claude):
    """Never-send holds for what a draft could quote: on a Claude server mail is kept home by default, so the model that
    writes the draft never saw the thread, and what goes in the Drafts folder is the draft's own words."""
    june = on_claude.app.state.june
    seeded(on_claude)
    june.mail_drafts = box = FakeMailbox()
    turn = on_cloud(june)
    assert "mail" in turn["withheld"]
    seen = use(on_claude, june, "search_messages", turn, query="lease")
    assert "Lease renewal" not in seen and "renews on January" not in seen
    said, *_ = line_of(on_claude, june, "draft", turn, kind="email", to=["Dana Reyes"], subject="Lease", text="Hi Dana, I'll reply properly tomorrow.", save_to_mail=True)
    assert "Saved in their Drafts folder" in said
    assert [f["text"] for f in box.filed] == ["Hi Dana, I'll reply properly tomorrow."]


# --- sending is its own switch ---------------------------------------------------------------------------------


def test_sending_mail_is_off_by_default_and_june_sends_no_mail_at_all(server, phone):
    assert phone.get(AUTONOMY).json()["send_mail"] is False
    draft_id = an_email(server)
    refused = fails(phone.post(f"/v1/drafts/{draft_id}/send"), 409, "switched_off")
    assert "switched off" in refused["error"]["message"]
    assert phone.get(f"/v1/drafts/{draft_id}").json()["can_send"] is False  # the app hides Send
    found = state(server).gate.sentinel.check_now("mail.send", DANA)
    assert (found.verdict, found.rule) == ("deny", "setting") and "switched off" in found.reason
    assert sends(server) == []


def test_a_message_keeps_its_own_rules_whatever_the_switch_says(server, phone):
    message = state(server).drafts.create("message", ["Dana"], None, "On my way").id
    assert phone.get(f"/v1/drafts/{message}").json()["can_send"] is True
    assert ok(phone.post(f"/v1/drafts/{message}/send"), contract.PROPOSAL)["status"] == "waiting"


def test_turning_it_on_is_a_signed_policy_change_and_turning_it_off_applies_at_once(server, phone):
    asked = patch(phone, {"send_mail": True}).json()
    assert asked["autonomy"]["send_mail"] is False and asked["proposal"]["tier"] == "auth"
    assert asked["proposal"]["intent"]["kind"] == "policy.change"
    assert [d["label"] for d in asked["proposal"]["details"]] == ["Sending mail"]
    fails(phone.approve_unsigned(asked["proposal"]["id"]), 403, "signature_required")
    assert phone.get(AUTONOMY).json()["send_mail"] is False
    phone.approve(asked["proposal"]["id"])
    finished(phone, asked["proposal"]["id"])
    assert phone.get(AUTONOMY).json()["send_mail"] is True
    off = patch(phone, {"send_mail": False}).json()
    assert off["autonomy"]["send_mail"] is False and "proposal" not in off


def test_with_it_on_each_email_still_asks_with_the_whole_message_and_only_once(server, phone):
    state(server).gate.sentinel.autonomy.set(send_mail=True)
    draft_id = an_email(server, text="Dear Dana, the long and exact words that go out.")
    assert phone.get(f"/v1/drafts/{draft_id}").json()["can_send"] is True
    sending = ok(phone.post(f"/v1/drafts/{draft_id}/send"), contract.PROPOSAL)
    assert sending["tier"] == "auth" and sending["intent"]["kind"] == "mail.send" and sending["grant_options"] == ["once"]
    assert "the long and exact words" in phone.get(f"/v1/proposals/{sending['id']}/content").text
    found = state(server).gate.sentinel.check_now("mail.send", DANA)
    assert found.verdict == "ask"  # and no autonomy setting makes it Just do it:
    fails(patch(phone, {"groups": [{"id": "sending", "choice": "allow"}]}), 422, "invalid_request")


def test_an_approved_send_stops_if_the_switch_went_off_while_the_card_waited(server, phone):
    state(server).gate.sentinel.autonomy.set(send_mail=True)
    draft_id = an_email(server)
    sending = ok(phone.post(f"/v1/drafts/{draft_id}/send"), contract.PROPOSAL)
    patch(phone, {"send_mail": False})  # stricter: at once
    phone.approve(sending["id"])
    result = finished(phone, sending["id"])
    assert result["status"] == "failed" and "switched off" in result["result"]


# --- ImapDrafts, the real writer, against a stand-in client ------------------------------------------------------


class Client:
    """Just enough of ``imaplib.IMAP4`` to record what ImapDrafts asks of a mailbox."""

    capabilities = ("IMAP4REV1", "UIDPLUS")

    def __init__(self, folders=None, found=(b"7",), append_status="OK", body: bytes | None = None, fail: str = "") -> None:
        self.calls: list[tuple] = []
        self.body, self.fail = body, fail  # what FETCH answers with; a command that is refused
        self.folders = folders if folders is not None else [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Drafts) "/" "My Drafts"']
        self.found, self.append_status = found, append_status

    def login(self, user, password):
        self.calls.append(("login", user))

    def logout(self):
        self.calls.append(("logout",))

    def list(self):
        return "OK", self.folders

    def append(self, folder, flags, date, raw):
        self.calls.append(("append", folder, flags, raw))
        return self.append_status, [b"done"]

    def select(self, folder, readonly=False):
        self.calls.append(("select", folder, readonly))
        return ("NO", [b"no"]) if self.fail == "select" else ("OK", [b"1"])

    def uid(self, command, *args):
        self.calls.append(("uid", command, *args))
        if self.fail == command:
            return "NO", [b"no"]
        if command == "SEARCH":
            return "OK", [b" ".join(self.found)]
        if command == "FETCH":
            return "OK", [(b"7 (BODY[] {1}", self.body or b"")]
        return "OK", [b"done"]


def writer(tmp_path, client):
    accounts = MailAccounts(tmp_path)
    accounts.add(Account("imap.example.test", 993, ME, "app-password-not-real", "Example"))
    return ImapDrafts(accounts, connect=lambda host, port: client)


def test_a_draft_is_appended_to_the_drafts_folder_flagged_draft_and_nothing_else_is_asked(tmp_path):
    client = Client()
    copy = writer(tmp_path, client).file_draft("drf_1", [DANA], "Lease", "Hi Dana.")
    kinds = [call[0] for call in client.calls]
    assert kinds == ["login", "append", "logout"]  # no select, no store, no expunge, no search: it only adds one message
    _, folder, flags, raw = client.calls[1]
    assert folder == '"My Drafts"' and flags == "(\\Draft \\Seen)" and copy.folder == "My Drafts"
    assert b"Subject: Lease" in raw and f"To: {DANA}".encode() in raw and b"X-June-Draft: yes" in raw and copy.message_id.encode() in raw
    assert b"Bcc" not in raw and copy.message_id.endswith("@" + DOMAIN + ">")


def test_a_folder_is_found_by_its_flag_or_its_usual_name_and_a_missing_one_is_said(tmp_path):
    named = Client(folders=[b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren) "/" "[Gmail]/Drafts"'])
    assert writer(tmp_path, named).file_draft("d", [], "S", "t").folder == "[Gmail]/Drafts"
    none = Client(folders=[b'(\\HasNoChildren) "/" "INBOX"'])
    with pytest.raises(MailError, match="no Drafts folder"):
        writer(tmp_path, none).file_draft("d", [], "S", "t")
    refused = Client(append_status="NO")
    with pytest.raises(MailError, match="did not take"):
        writer(tmp_path, refused).file_draft("d", [], "S", "t")


def test_a_copy_is_removed_by_its_message_id_and_only_that_message(tmp_path):
    client = Client(found=(b"7",))
    box = writer(tmp_path, client)
    gone = box.remove_copy(Copy(box.accounts()[0], "My Drafts", mid("drf_1.abc")))
    assert gone == "removed"
    kinds = [call[:3] for call in client.calls if call[0] == "uid"]
    assert ("uid", "SEARCH", None) in kinds and any(call[:3] == ("uid", "STORE", "7") for call in client.calls)
    assert any(call[:2] == ("uid", "EXPUNGE") and call[2] == "7" for call in client.calls)  # UID EXPUNGE: never the owner's own marked mail
    assert not any(call[0] == "expunge" for call in client.calls)
    assert writer(tmp_path, Client(found=())).remove_copy(Copy(box.accounts()[0], "My Drafts", mid("x"))) == "gone"  # already gone


def test_saving_again_removes_the_earlier_copy_first(tmp_path):
    client = Client(found=(b"3",))
    box = writer(tmp_path, client)
    first = Copy(box.accounts()[0], "My Drafts", mid("old"))
    box.file_draft("drf_1", [], "S", "new words", replace=first)
    order = [call[0] if call[0] != "uid" else call[1] for call in client.calls]
    assert order.index("append") < order.index("STORE")  # the new copy is in before the old one goes


def test_the_message_has_no_password_and_no_from_unless_the_user_name_is_an_address():
    account = Account("imap.example.test", 993, "plainuser", "app-password-not-real")
    raw = build(account, [DANA], "S", "body", mid("id"))
    assert b"From:" not in raw and b"app-password" not in raw
    assert f"From: {ME}".encode() in build(Account("h", 993, ME, "p"), [], "S", "b", mid("i"))


def test_a_refused_replacement_leaves_the_earlier_copy_where_it_was(tmp_path):
    client = Client(found=(b"3",), append_status="NO")
    box = writer(tmp_path, client)
    with pytest.raises(MailError, match="did not take"):
        box.file_draft("drf_1", [], "S", "new words", replace=Copy(box.accounts()[0], "My Drafts", mid("old")))
    assert not any(call[0] == "select" or (call[0] == "uid" and call[1] == "STORE") for call in client.calls)  # nothing was touched


def test_a_copy_the_owner_edited_in_their_mail_app_is_left_alone_even_with_the_same_message_id(tmp_path):
    ident = mid("drf_1.abc")
    mine = build(None, [DANA], "Lease", "Hi Dana, the words June wrote.", ident)
    edited = build(None, [DANA], "Lease", "Hi Dana, the words you rewrote.", ident)
    copy_of = lambda: Copy("", "My Drafts", ident, fingerprint("Hi Dana, the words June wrote."))  # noqa: E731
    box = writer(tmp_path, Client(body=edited))
    copy = Copy(box.accounts()[0], "My Drafts", ident, fingerprint("Hi Dana, the words June wrote."))
    client = Client(body=edited)
    assert writer(tmp_path, client).remove_copy(copy) == "changed"
    assert not any(call[0] == "uid" and call[1] == "STORE" for call in client.calls)
    same = Client(body=mine)  # still the words June put in (a mail app may re-wrap them): it goes
    assert writer(tmp_path, same).remove_copy(copy) == "removed"
    # Saving again leaves the owner's edit alone as well, and still adds the new copy.
    again = Client(body=edited)
    writer(tmp_path, again).file_draft("drf_1", [DANA], "Lease", "A new version.", replace=copy)
    assert any(call[0] == "append" for call in again.calls) and not any(call[0] == "uid" and call[1] == "STORE" for call in again.calls)


def test_a_server_that_refuses_a_step_never_reads_as_the_copy_being_gone(tmp_path):
    box = writer(tmp_path, Client())
    copy = Copy(box.accounts()[0], "My Drafts", mid("drf_1.abc"))
    for failing in ("select", "SEARCH", "STORE"):
        with pytest.raises(MailError):
            writer(tmp_path, Client(fail=failing)).remove_copy(copy)


def test_a_replacement_goes_to_the_account_that_holds_the_copy_even_after_the_accounts_were_reordered(tmp_path):
    accounts = MailAccounts(tmp_path)
    first = Account("imap.example.test", 993, ME, "app-password-not-real", "One")
    second = Account("imap.other.example", 993, address("other"), "app-password-not-real", "Two")
    accounts.add(first)
    accounts.add(second)
    seen: list[str] = []

    def connect(host, port):
        seen.append(host)
        return Client()

    box = ImapDrafts(accounts, connect=connect)
    copy = Copy(first.id, "My Drafts", mid("old"))
    accounts.add(first)  # reconnecting moves it last: the second account is now first in the list
    assert accounts.all()[0].id == second.id
    new = box.file_draft("drf_1", [], "S", "t", account=copy.account, replace=copy)
    assert new.account == first.id and seen == ["imap.example.test"]


def test_a_draft_with_a_copy_in_the_mailbox_is_never_put_away_to_make_room(server, phone):
    june = state(server)
    first = june.drafts.create("email", [DANA], "One", "First").id
    june.drafts.saved(first, {"account": "mbx_test", "folder": "Drafts", "message_id": mid("one")})
    for number in range(80):
        june.drafts.create("email", [DANA], f"Later {number}", "x")
    assert june.drafts.get(first).saved is not None  # still there, so its undo still works
    assert ok(phone.delete(f"/v1/drafts/{first}/save"), contract.DRAFT).get("saved") is None


def test_a_failed_draft_call_never_files_an_earlier_draft(home):
    june = home.app.state.june
    june.mail_drafts = box = FakeMailbox()
    line_of(home, june, "draft", None, kind="email", to=["Dana Reyes"], subject="Lease", text="Hi Dana.")  # made, not asked to be filed
    said, *_ = line_of(home, june, "draft", None, kind="email", subject="No one", text="Hi.", save_to_mail=True)  # fails: an email needs who it's to
    assert "needs who it's to" in said and box.filed == []


def test_undo_of_a_copy_the_owner_edited_says_so_and_lets_go_of_it(server, phone):
    draft_id = an_email(server)
    phone.post(f"/v1/drafts/{draft_id}/save")
    mailbox(server).edited.update(mailbox(server).inside)
    said = fails(phone.delete(f"/v1/drafts/{draft_id}/save"), 409, "conflict")  # an answer that reads as done would have them think it was removed
    assert "You changed it in your mail app, so June left it there" in said["error"]["message"]
    assert "saved" not in phone.get(f"/v1/drafts/{draft_id}").json() and len(mailbox(server).inside) == 1  # June left their version where it is

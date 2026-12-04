"""The mail sign-in page says what June may do to the mailbox, and a server that says nothing fails in seconds (issue 464)."""

import socket
import time

from fastapi.testclient import TestClient

import june_server.inbox as inbox_module
from inbox_rig import PASSWORD, rig  # noqa: F401 (fixture)
from june_server.inbox.imap import tls_connection


def test_the_page_says_june_may_save_and_remove_her_own_drafts_and_nothing_else(rig):
    public = TestClient(rig.client.app, client=("127.0.0.1", 50001))
    text = " ".join(public.get("/connect/mail").text.split())
    assert "never changes anything" not in text
    assert "She can save a draft in your Drafts folder and delete her own drafts, and nothing else in your mailbox. Your app password has to allow that." in text


def test_a_server_that_says_nothing_fails_in_seconds_with_a_plain_answer(rig, monkeypatch):
    rig.mailbox()
    token = rig.client.post("/v1/sources/mail/connect", json={}).json()["url"].split("#t=")[1]
    public = TestClient(rig.client.app, client=("127.0.0.1", 50001))
    with socket.socket() as quiet:  # takes the connection and never says a word, as a mistyped server name does
        quiet.bind(("127.0.0.1", 0))
        quiet.listen()
        rig.inbox.connect_mail = tls_connection  # the real connection, not the rig's stand-in mailbox
        monkeypatch.setattr(inbox_module, "CHECK_SOCKET", 0.5, raising=False)  # the wait is a few seconds; here half a second
        body = {"host": "127.0.0.1", "port": quiet.getsockname()[1], "user": "owner-login", "password": PASSWORD}
        started = time.monotonic()
        answer = public.post("/connect/mail", json=body, headers={"X-Connect-Token": token})
        took = time.monotonic() - started
    assert answer.status_code == 422 and answer.json()["error"]["message"].startswith("Could not reach ")
    assert took < 5, f"the page waited {took:.0f} seconds"
    assert not rig.inbox.accounts.all()


def test_the_wait_for_a_server_that_says_nothing_is_a_few_seconds():
    assert 0 < inbox_module.CHECK_SOCKET <= 15

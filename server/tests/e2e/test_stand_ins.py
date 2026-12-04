"""The stand-ins for the machines around the server: a mail server over TLS, and a service June signs in to."""

from __future__ import annotations

import datetime as dt

import pytest

from fake_oauth_mcp import Running
from helpers import fails

from .harness import connector
from .harness.client import until
from .harness.mail import MailStandIn, make_mail


@pytest.fixture(scope="module")
def mail(tmp_path_factory):
    with MailStandIn(tmp_path_factory.mktemp("mail")) as stand_in:
        yield stand_in


def test_mail_connects_over_tls_where_the_machine_trusts_the_authority(mail, make_server):
    when = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(days=1)
    mail.box.add("INBOX", when, make_mail("ana", "owner", "Trip to the lake", "Shall we go on Saturday?", when, message_id="t1"))
    server = make_server(env=mail.env())
    phone = server.pair("iPhone")

    fetched = mail.fetches()
    assert mail.connect(phone)["ok"] is True
    assert mail.box.logins >= 1  # June signed in over a connection whose certificate and host name she checked
    # Not before she has read: Setup answers 500 in the moment after a mail sign-in about one time in five
    # (issue 469, the inbox store made by two threads at once), and this test is about the stand-in, not that.
    until(lambda: mail.fetches() > fetched, what="June to read the mail")

    def reading():
        found = {s["id"]: s for s in phone.get("/setup").json()["sources"]}.get("mail")
        return found if found and found.get("items") else None

    assert until(reading, what="the mail to be read")["status"] == "on"


def test_mail_over_tls_is_refused_where_the_authority_is_not_trusted(mail, make_server):
    server = make_server()  # no SSL_CERT_FILE: this machine has never heard of the stand-in's authority
    phone = server.pair("iPhone")
    token = phone.post("/sources/mail/connect").json()["url"].split("#t=", 1)[1]
    answer = phone.request(
        "POST", "/connect/mail", root=True, headers={"X-Connect-Token": token},
        json={"host": "127.0.0.1", "port": mail.port, "user": mail.user, "password": mail.password},
    )
    fails(answer, 422, "invalid_request")
    assert not (server.data / "secrets" / "mail.json").exists()  # nothing was kept


def test_a_wrong_app_password_is_said_plainly_and_kept_nowhere(mail, make_server):
    server = make_server(env=mail.env())
    phone = server.pair("iPhone")
    token = phone.post("/sources/mail/connect").json()["url"].split("#t=", 1)[1]
    answer = phone.request(
        "POST", "/connect/mail", root=True, headers={"X-Connect-Token": token},
        json={"host": "127.0.0.1", "port": mail.port, "user": mail.user, "password": "not-the-password"},
    )
    fails(answer, 422, "invalid_request")
    assert "password" in answer.json()["error"]["message"].lower()
    assert not (server.data / "secrets" / "mail.json").exists()


def test_a_service_signs_in_and_waits_for_the_owners_ok(make_server):
    with Running() as acme:
        server = make_server(config={"connectors": {"add": [connector.entry(acme)]}})
        phone = server.pair("iPhone")
        waiting = connector.sign_in(phone, acme, approve=False)
        assert waiting["status"] == "connecting" and waiting["detail"] == "Waiting for your OK"
        assert acme.calls == []  # nothing was asked of the service before the owner agreed

        card = next(p for p in phone.waiting() if p["title"].startswith("Connect "))
        assert card["intent"]["kind"] == "mcp.connect" and card["tier"] == "auth"
        assert phone.approve(card["id"]).status_code == 200
        assert until(lambda: connector.source(phone)["status"] == "on", what="the connector to turn on")

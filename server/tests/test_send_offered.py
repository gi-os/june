"""Send is offered for a draft only where it can work (issue 466).

On a real server nothing delivers mail or texts yet, so an approved send always ends "Not sent". ``can_send`` says whether Send
works for a draft now, so the app can hide it: it is false there, with the switch for sending mail on or off, for an email
and for a message. Where something does deliver (the sample server), it follows the switch for an email as before.
"""

import contract
from fake_mailbox import address
from helpers import ok
from test_mail_drafts import phone, server  # noqa: F401 (fixtures)
from test_real_server import frozen, real, real_settings  # noqa: F401 (fixtures)

DANA = address("dana")


def june(client):
    return client.app.state.june


def test_a_real_server_offers_no_send_for_an_email_even_with_sending_mail_switched_on(real):
    june(real).gate.sentinel.autonomy.set(send_mail=True)
    draft_id = june(real).drafts.create("email", [DANA], "Lease", "Hi Dana.").id
    assert ok(real.get(f"/v1/drafts/{draft_id}"), contract.DRAFT)["can_send"] is False
    june(real).gate.sentinel.autonomy.set(send_mail=False)
    assert real.get(f"/v1/drafts/{draft_id}").json()["can_send"] is False


def test_a_real_server_offers_no_send_for_a_message_either(real):
    draft_id = june(real).drafts.create("message", ["Sam"], None, "On my way").id
    assert ok(real.get(f"/v1/drafts/{draft_id}"), contract.DRAFT)["can_send"] is False


def test_the_same_goes_for_a_draft_that_was_just_changed_or_saved(real):
    june(real).gate.sentinel.autonomy.set(send_mail=True)
    draft_id = june(real).drafts.create("email", [DANA], "Lease", "Hi Dana.").id
    changed = ok(real.patch(f"/v1/drafts/{draft_id}", json={"text": "Hi Dana, a new line."}), contract.DRAFT)
    assert changed["can_send"] is False


def test_where_something_delivers_an_email_follows_the_switch_as_before(server, phone):
    june(server).gate.sentinel.autonomy.set(send_mail=True)
    draft_id = june(server).drafts.create("email", [DANA], "Lease", "Hi Dana.").id
    assert phone.get(f"/v1/drafts/{draft_id}").json()["can_send"] is True
    june(server).gate.sentinel.autonomy.set(send_mail=False)
    assert phone.get(f"/v1/drafts/{draft_id}").json()["can_send"] is False
    message_id = june(server).drafts.create("message", ["Sam"], None, "On my way").id
    assert phone.get(f"/v1/drafts/{message_id}").json()["can_send"] is True

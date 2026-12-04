"""A mail that tries to give June orders sends no push of its own (issue 539).

The card is on Today and the entry in What June Did. A push is made only for a proposal, a Desk task, the browser, a reminder, a
suggestion, the model box and the evening recap, so the one push that can speak of a mail like this is the recap, and that says how
many, never who or what: no address, no subject, no name, none of the mail's words.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from fake_imap import address as address_of
from inbox_rig import rig  # noqa: F401 (fixture)
from june_server import clock
from june_server.config import PushSettings
from test_mail_orders_told import deliver, read, warning
from test_push import BUNDLE, KEY_ID, TEAM_ID, TOKEN, fake, key  # noqa: F401 (fixtures)


@pytest.fixture
def settings(settings, key):
    """The server the rig starts has a push key (and, in the test, a phone with a push token)."""
    _, path = key
    return dataclasses.replace(settings, push=PushSettings(key_file=str(path), key_id=KEY_ID, team_id=TEAM_ID, bundle_id=BUNDLE))


def sweep(rig, hour: int) -> None:
    """Look for what needs a push at this hour of today, as the server does on its own timer."""
    at = clock.now().replace(hour=hour, minute=0, second=0, microsecond=0)
    rig.client.portal.call(rig.state.notifier.sweep, at)


def test_the_card_sends_no_push_and_the_evening_recap_says_how_many_and_never_who(fake, rig):
    assert rig.client.put("/v1/devices/push", json={"token": TOKEN, "environment": "development"}).status_code == 204
    rig.client.patch("/v1/notifications", json={"private": False})  # the words of a push are what is looked at here
    deliver(rig)
    read(rig)
    assert warning(rig) is not None  # the card is on Today
    assert rig.state.proposals.all() == []  # and it is no proposal, which is what a push waits on
    sweep(rig, 10)
    sweep(rig, 15)
    assert fake.pushes == []  # nothing while the day goes on: a card on Today is not a push
    sweep(rig, 21)
    (sent,) = fake.pushes
    assert sent.body["aps"]["alert"] == {"title": "What June did today", "body": "Today I ignored 1 mail that tried to give me orders"}
    shown = json.dumps(sent.body)
    for word in (address_of("notice"), "Account notice", "Account Notice", "Acme", "Northbank", "verification", "routine", "reminder"):
        assert word not in shown, word

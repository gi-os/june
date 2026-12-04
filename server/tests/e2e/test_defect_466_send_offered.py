"""Issue 466: with Sending mail on, Send is offered for an email and every approval ends "Not sent".

The contract says `can_send` is whether Send works for this draft now, so the app can hide it. A real server delivers no mail
yet (it saves a draft into the owner's own Drafts folder and that is all), so `can_send` has to be false, also with the
switch on: the app must not ask the owner for an approval of something that cannot be delivered. Fixed in #587; this test
failed on the code before it (17473f3). When mail delivery lands, this test changes with it.
"""

from __future__ import annotations

from .harness.client import until
from .test_mail import clear_drafts, drafted, june, mail  # noqa: F401 (fixtures)


def test_with_sending_mail_on_a_server_that_delivers_nothing_does_not_offer_send(june, phone, mail, model):  # noqa: F811
    clear_drafts(mail)
    card = phone.patch("/settings/autonomy", {"send_mail": True}).json()["proposal"]
    assert (card["intent"]["kind"], card["tier"]) == ("policy.change", "auth")
    assert phone.approve(card["id"]).status_code == 200  # the owner signs: Sending mail is on
    until(lambda: phone.get("/settings/autonomy").json()["send_mail"] is True, what="the switch to turn on")

    draft = drafted(phone, model)
    assert draft["can_send"] is False  # nothing delivers it, so Send is not offered
    assert phone.patch(f"/drafts/{draft['id']}", {"text": "Saturday works. I'll bring the tent and the stove."}).status_code == 200
    assert phone.get(f"/drafts/{draft['id']}").json()["can_send"] is False  # and a change to the draft does not bring it back

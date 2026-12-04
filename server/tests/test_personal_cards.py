"""Cards, titles and notifications for what stays personal (#457, part 3, the owner's choice): a mail or Messages card for a
thread with something in it that stays personal says who wrote and when, and none of its words, not even the subject; a
side thread's title made from such a message is a plain one; and a push never carries such words. The examples are
mild, clinical and made up."""

import datetime as dt

from fake_imap import make_mail
from inbox_rig import rig, when  # noqa: F401 (fixture)
from june_server import clock
from june_server.push import GENERIC_TITLE, Note, plain_payload
from june_server.threads import PLAIN_TITLE, _title
from test_mail import add_account


def a_mail(rig, subject: str, body: str = "How are you? Can we talk?"):
    box = rig.mailbox()
    add_account(rig)
    box.add("INBOX", when(days=2), make_mail("robin", "owner", subject, body, when(days=2), "m1", name="Robin Vale"))


def reply_card(rig) -> dict:
    return next(card for card in rig.cards() if card["title"] == "Robin Vale is waiting on a reply")


def test_a_thread_with_something_personal_in_it_gets_a_card_with_none_of_its_words(rig):
    a_mail(rig, "Catching up")
    rig.brain.when("Catching up", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Robin was diagnosed with asthma"}],
                   waiting_on_owner=True)  # fmt: skip
    rig.cycle()
    card = reply_card(rig)
    assert card["body"].startswith("By email,") and "Catching up" not in str(card)  # who wrote and when, no subject
    assert [source["title"] for source in card["sources"]] == ["Mail"]


def test_an_ordinary_thread_keeps_its_subject(rig):
    a_mail(rig, "Saturday dinner")
    rig.brain.when("Saturday dinner", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Dinner with Robin on Friday"}],
                   waiting_on_owner=True)  # fmt: skip
    rig.cycle()
    card = reply_card(rig)
    assert card["body"].startswith("Saturday dinner, ") and [source["title"] for source in card["sources"]] == ["Saturday dinner"]


def test_a_subject_of_this_kind_stays_off_the_card_before_june_has_read_the_thread(rig):
    rig.brain.down = True  # the model at home is off: nothing has been read yet
    a_mail(rig, "Your lab results")
    rig.cycle()
    card = reply_card(rig)
    assert card["body"].startswith("By email,") and "lab results" not in str(card).lower()


def test_a_side_thread_made_from_such_a_message_gets_a_plain_title():
    assert _title("Robin was diagnosed with asthma") == PLAIN_TITLE
    assert _title("Dinner with Robin on Friday") == "About: Dinner with Robin on Friday"


def test_a_push_never_carries_words_that_stay_personal(rig):
    notifier = rig.state.notifier
    assert notifier.is_private(text="Ask Robin about the biopsy")
    assert not notifier.is_private(text="Dinner with Robin on Friday")
    note = Note(kind="reminders", key="card_r1", title="Ask Robin about the biopsy", body="Reminder",
                private=notifier.is_private(text="Ask Robin about the biopsy"))  # fmt: skip
    sent = plain_payload(note)
    assert sent["aps"]["alert"]["title"] == GENERIC_TITLE and "biopsy" not in str(sent)


# --- a quiet thread's other things (the reviewer's read of 762) ------------------------------------------------------


def test_a_quiet_thread_s_events_are_each_an_appointment_the_ordinary_one_too(rig):
    a_mail(rig, "Next week")
    tomorrow = clock.today() + dt.timedelta(days=1)
    rig.brain.when("Next week", events=[{"what": "Lunch with Robin", "when": f"{tomorrow}T12:30"},
                                        {"what": "Therapy with Dr Lee", "when": f"{tomorrow}T15:00"}])  # fmt: skip
    rig.cycle()
    coming = [card for card in rig.cards() if card["tag"] == "Coming up"]
    assert len(coming) == 2 and all(card["title"].startswith("Appointment tomorrow") for card in coming)  # the day stays
    assert "Lunch" not in str(coming) and "Therapy" not in str(coming) and "Next week" not in str(coming)


def test_a_quiet_thread_s_delivery_and_promise_are_named_plainly(rig):
    a_mail(rig, "Catching up")
    tomorrow = clock.today() + dt.timedelta(days=1)
    rig.brain.when("Catching up", facts=[{"about": "Robin Vale", "kind": "person", "fact": "Robin was diagnosed with asthma"}],
                   deliveries=[{"what": "Standing desk", "when": tomorrow.isoformat()}],
                   promises=[{"what": "send Robin the photos", "to": "Robin Vale", "by": tomorrow.isoformat()}])  # fmt: skip
    rig.cycle()
    shown = rig.cards()
    titles = [card["title"] for card in shown]
    assert "You said you'd do something" in titles and "A delivery arrives tomorrow" in titles
    assert "Standing desk" not in str(shown) and "photos" not in str(shown)

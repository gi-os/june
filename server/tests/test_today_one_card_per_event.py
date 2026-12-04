"""One event is one card on Today (issue 510).

A meeting on the phone's calendar, the same meeting in a mail June read, and a check-in about it came out as three or four
cards. The calendar makes "Coming up" and the day's list, the mail makes its own "Coming up", the check-in is a card of the
stream. Now a mail's event that is on today's calendar makes none, the day's list of one event that has a card makes none, and
a check-in about an event stands for the "Coming up" card of the same event.
"""

import datetime as dt

import pytest

from fake_imap import make_mail
from helpers import RUN_DAY
from inbox_rig import rig, when as ago  # noqa: F401 (fixture)
from june_server import clock
from june_server.inbox.cards import on_calendar
from june_server.stream import evidence
from test_mail import add_account
from test_real_server import send_items

TITLE = "Q1 brand refresh kickoff"


def at(hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime.combine(RUN_DAY, dt.time(hour, minute)).astimezone()


def calendar(client, *events):
    """Calendar items for today: (id, title, hour, minute)."""
    send_items(client, "calendar", *[{"id": id, "kind": "event", "at": at(h, m).isoformat(), "title": title} for id, title, h, m in events])


def mail_tells_of(rig, *events):
    """A mail June reads, from which she learns these events: (what, hour, minute)."""
    box = rig.mailbox()
    add_account(rig)
    box.add("INBOX", ago(days=2), make_mail("priya", "owner", "Q1 kickoff plans", "See you there.", ago(days=2), "m1", name="Priya Shah"))
    rig.brain.when("Q1 kickoff plans", events=[{"what": what, "when": at(h, m).strftime("%Y-%m-%dT%H:%M")} for what, h, m in events])
    rig.cycle()


def coming_and_day(rig) -> list[tuple[str, str]]:
    return [(card["tag"], card["title"]) for card in rig.cards() if card["tag"] in ("Coming up", "Today", "From June")]


# --- the same event from the calendar and from mail ---


def test_an_event_the_calendar_and_a_mail_both_have_is_one_card(pinned_day, rig):
    calendar(rig.client, ("e1", f"{TITLE} with Priya Shah", 14, 0))
    mail_tells_of(rig, (TITLE, 14, 0))
    assert coming_and_day(rig) == [("Coming up", f"{TITLE} with Priya Shah at 14:00")]  # not also "One more thing today" and the mail's


def test_a_mail_that_tells_of_an_event_the_calendar_does_not_have_still_makes_its_card(pinned_day, rig):
    mail_tells_of(rig, (TITLE, 14, 0))
    assert coming_and_day(rig) == [("Coming up", f"{TITLE} today at 14:00")]


def test_another_event_at_another_time_is_another_card(pinned_day, rig):
    calendar(rig.client, ("e1", "Standup", 13, 30))
    mail_tells_of(rig, (TITLE, 14, 0))
    assert sorted(coming_and_day(rig)) == [("Coming up", f"{TITLE} today at 14:00"), ("Coming up", "Standup at 13:30")]  # and no list of the one


def test_an_event_on_a_later_day_is_not_taken_for_one_of_today(pinned_day, rig):
    tomorrow = at(14) + dt.timedelta(days=1)
    calendar(rig.client, ("e1", TITLE, 14, 0))
    box = rig.mailbox()
    add_account(rig)
    box.add("INBOX", ago(days=2), make_mail("priya", "owner", "Q1 kickoff plans", "See you there.", ago(days=2), "m1", name="Priya Shah"))
    rig.brain.when("Q1 kickoff plans", events=[{"what": TITLE, "when": tomorrow.strftime("%Y-%m-%dT%H:%M")}])
    rig.cycle()
    assert ("Coming up", f"{TITLE} tomorrow at 14:00") in coming_and_day(rig)  # tomorrow's has no card from the calendar


@pytest.mark.parametrize(
    ("what", "time", "title", "all_day", "same"),
    [
        (TITLE, dt.time(14, 0), f"{TITLE} with Priya Shah", False, True),
        ("Kickoff with Priya", dt.time(14, 0), TITLE, False, True),  # one word that says something is enough at the same time
        ("Kickoff with Priya", dt.time(15, 0), TITLE, False, False),  # not at the same time
        ("Lunch with Priya", dt.time(14, 0), TITLE, False, False),  # nothing in common but a name
        ("Team meeting", dt.time(14, 0), "Design meeting", False, False),  # "meeting" tells nothing
        ("Dentist visit", None, "Dentist at the Corner Clinic", False, False),  # no time to compare: one word of two is not enough...
        ("Dentist visit", None, "Dentist visit at the Corner Clinic", False, True),  # ...two are
        ("Dentist", None, "Dentist at the Corner Clinic", False, True),  # a title of one word has only that one to go by
        ("Kickoff plans", dt.time(14, 0), "Kickoff plans", True, True),  # an all-day event has no time to compare: the words
        ("Kickoff party", dt.time(14, 0), "Kickoff plans", True, False),
        ("A", dt.time(14, 0), "A", False, False),  # nothing to tell it by
    ],
)
def test_which_events_are_the_same_one(what, time, title, all_day, same):
    start = at(14, 0)
    assert on_calendar(what, RUN_DAY, time, [(start, title, all_day)]) is same
    assert on_calendar(what, RUN_DAY + dt.timedelta(days=1), time, [(start, title, all_day)]) is False


# --- the day's list and the check-in ---


def test_the_days_list_of_one_event_that_has_a_card_is_not_one_more(pinned_day, rig):
    calendar(rig.client, ("e1", "Dentist", 14, 0))
    assert coming_and_day(rig) == [("Coming up", "Dentist at 14:00")]


def test_the_days_list_stays_when_it_holds_more_than_the_one_event(pinned_day, rig):
    calendar(rig.client, ("e1", "Dentist", 14, 0), ("e2", "Pick up the kids", 17, 0))
    assert coming_and_day(rig) == [("Coming up", "Dentist at 14:00"), ("Today", "2 more things today")]


def test_the_days_list_of_one_event_with_no_card_of_its_own_stays(pinned_day, rig):
    calendar(rig.client, ("e1", "Dentist", 17, 30))  # more than three hours away: no "Coming up" for it
    assert coming_and_day(rig) == [("Today", "One more thing today")]


def check_in(rig, event_id: str, title: str, hour: int, minute: int = 0, **more):
    """What a check-in about this calendar event makes: a card of the stream that names the event it rests on."""
    start = at(hour, minute)
    things = [evidence("calendar", event_id, title, f"{hour:02d}:{minute:02d} {title} {start:%B} {start.day} {start:%Y-%m-%d}", start)]
    return rig.state.stream.offer(from_="check_in", title=f"{title} is at {hour:02d}:{minute:02d}", evidence=things, subject=event_id,
                                  kind_key="check_in:calendar", id="card_checkin_1", now=clock.now(), **more)


def test_a_check_in_about_an_event_stands_for_the_cards_that_say_the_same(pinned_day, rig):
    calendar(rig.client, ("e1", f"{TITLE} with Priya Shah", 14, 0))
    mail_tells_of(rig, (TITLE, 14, 0))
    assert check_in(rig, "e1", f"{TITLE} with Priya Shah", 14).shown
    assert coming_and_day(rig) == [("From June", f"{TITLE} with Priya Shah is at 14:00")]  # one card, not four


def test_a_check_in_about_one_event_leaves_the_card_of_another(pinned_day, rig):
    calendar(rig.client, ("e1", "Dentist", 13, 30), ("e2", "Pick up the kids", 14, 0))
    assert check_in(rig, "e2", "Pick up the kids", 14).shown
    cards = coming_and_day(rig)
    assert ("Coming up", "Dentist at 13:30") in cards and ("From June", "Pick up the kids is at 14:00") in cards
    assert ("Today", "2 more things today") in cards

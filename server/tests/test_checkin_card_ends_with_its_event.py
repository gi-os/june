"""A check-in card goes when the event it is about is over (issue 510).

It used to stay until midnight: at 13:30 Today still said "Kickoff is at 10:00". The card now goes when the last calendar
event it rests on has ended (the end the phone sent, or the start when it sent none). One you kept stays, as Keep says.
"""

import datetime as dt

from test_checkins import at, cards, june, look, make, saved, when  # noqa: F401 (fixtures)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import local, real_settings, send_items  # noqa: F401 (fixtures)

SAID = "kickoff with priya is at 10:00. you said you would bring the moodboards"


def event(client, *, ends=None, all_day=False, id="e1"):
    data = {"all_day": all_day, **({"ends": at(*ends).isoformat()} if ends else {})}
    send_items(client, "calendar", {"id": id, "kind": "event", "at": local(10), "title": "Kickoff with Priya Shah", "data": data})


def posted(make, fake_model, when, **event_fields):
    client = make()
    event(client, **event_fields)
    when(8, 8)
    fake_model.replies.append(SAID)
    assert look(client) == "posted"
    assert len(cards(client)) == 1
    return client


def test_a_check_in_goes_when_its_event_ends(make, fake_model, when):
    client = posted(make, fake_model, when, ends=(10, 30))
    when(10, 15)  # the meeting is on
    assert len(cards(client)) == 1
    when(10, 31)
    assert cards(client) == []
    assert len(saved(client)) == 1  # what was said stays in the log, and in the chat
    when(13, 30)
    assert cards(client) == []


def test_a_check_in_about_an_event_with_no_end_goes_when_it_starts(make, fake_model, when):
    client = posted(make, fake_model, when)
    when(9, 59)
    assert len(cards(client)) == 1
    when(10, 0)
    assert cards(client) == []


def test_a_check_in_you_kept_stays_after_its_event(make, fake_model, when):
    client = posted(make, fake_model, when, ends=(10, 30))
    (card,) = cards(client)
    assert client.post(f"/v1/cards/{card['id']}/actions/act_keep").status_code == 200
    when(13, 30)
    (card,) = cards(client)
    assert card["stream"]["kept"] is True


def test_a_check_in_about_an_all_day_event_stays_for_the_day(make, fake_model, when):
    client = make()
    send_items(client, "calendar", {"id": "e1", "kind": "event", "at": local(0), "title": "Kickoff with Priya Shah at 10:00", "data": {"all_day": True}})
    when(8, 8)
    fake_model.replies.append(SAID)
    assert look(client) == "posted"
    when(18, 0)
    assert len(cards(client)) == 1
    when(0, 0, day=2)
    assert cards(client) == []  # the end of its day, as before


def test_what_the_card_is_about_decides_when_it_ends(make, fake_model, when):
    client = posted(make, fake_model, when, ends=(10, 30))
    item = next(iter(june(client).stream.items.values()))
    assert dt.datetime.fromisoformat(item["stale_at"]) == at(10, 30)  # what the stream looks at, and keeps over a restart

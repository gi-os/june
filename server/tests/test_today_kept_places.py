"""A card you kept holds a place among the few cards Today shows (issue 519).

Kept cards sort after what needs you now, so they can't push a due reminder or what is coming up off the first screen.
But with eight other cards they were cut off by the limit and the app had no way to reach them. Up to three of the eight
places now go to kept cards (the ones kept last), and places new cards leave empty go to more of them.
"""

from june_server.life import CARD_LIMIT, KEPT_PLACES
from june_server.models import Card
from test_real_server import local, send_items
from test_stream import at, client, june, offer, press, real_settings, source, stream, when  # noqa: F401 (fixtures)


def note() -> list:
    """What a check-in rests on here: a note, not a calendar event, so no card for the calendar stands in for it."""
    return [source(kind="note", key="n1")]


def shown(client) -> list[Card]:
    return june(client).life.today().cards


def ids(cards) -> list[str]:
    return [card.id for card in cards]


def plain(number: int) -> Card:
    """A card of the live kind that is not the stream's: June needs you somewhere (never kept)."""
    return Card(id=f"card_plain_{number}", kind="other", tag="June needs you", pebble="clay", title=f"Needs you {number}", actions=[], sources=[], created_at=at(10))


def keep(client, when, minute: int, number: int) -> str:
    """Offer one check-in, keep it at 10:<minute>, and say which card it is."""
    when(10, minute)
    made = offer(client, title=f"Dentist at 15:00 n{number}", sources=note(), subject=f"s{number}", kind_key=f"app:k{number}", now=at(10, minute))
    assert made.shown, made
    assert press(client, made.card.id, "act_keep").status_code == 200
    return made.card.id


def test_a_card_you_kept_is_on_the_first_screen_when_eight_others_fill_it(client, when):
    send_items(client, "calendar",
               {"id": "e1", "kind": "event", "at": local(11, 30), "title": "Standup"},
               {"id": "e2", "kind": "event", "at": local(15), "title": "Dentist"})  # fmt: skip
    send_items(client, "reminders",
               {"id": "r1", "kind": "reminder", "at": local(9), "title": "Pay rent", "data": {"due": True}},
               {"id": "r2", "kind": "reminder", "at": local(9, 30), "title": "Call the vet", "data": {"due": True}})  # fmt: skip
    send_items(client, "contacts", {"id": "c1", "kind": "contact", "title": "Robin Vale", "data": {"birthday": "12-03"}})
    first = offer(client, title="Dentist at 15:00 one", sources=note(), subject="one", kind_key="app:one")
    for number in ("two", "three", "four"):
        offer(client, title=f"Dentist at 15:00 {number}", sources=note(), subject=number, kind_key=f"app:{number}")
    assert press(client, first.card.id, "act_keep").status_code == 200
    client.get("/v1/today")  # the fourth was waiting for a seat; it takes the one the kept card left

    cards = shown(client)
    assert len(cards) == CARD_LIMIT
    assert first.card.id in ids(cards)  # the kept one used to be ninth, cut off
    tags = [card.tag for card in cards if not (card.stream and card.stream.kept)]
    assert {"Coming up", "Today", "Reminder"} <= set(tags)  # and what needs you now is still there: the last new card made room
    assert "Birthday" not in tags and len(tags) == CARD_LIMIT - 1
    assert [card.title for card in cards if card.tag == "Reminder"] == ["Pay rent", "Call the vet"]
    assert ids(cards)[-1] == first.card.id  # kept cards still come last


def test_not_now_on_a_new_card_leaves_the_kept_one_where_it_is(client, when):
    kept = keep(client, when, 0, 0)
    new = [offer(client, title=f"Dentist at 15:00 n{n}", sources=note(), subject=f"s{n}", kind_key=f"app:k{n}") for n in range(1, 4)]
    for number in range(9):
        june(client).today.put(plain(number))
    assert kept in ids(shown(client))
    press(client, new[0].card.id, "act_not_now")
    assert kept in ids(shown(client))


def test_more_kept_cards_than_places_keep_the_ones_you_kept_last(client, when):
    kept = [keep(client, when, minute, minute) for minute in range(6)]
    for number in range(9):
        june(client).today.put(plain(number))
    cards = shown(client)
    assert len(cards) == CARD_LIMIT
    assert ids(cards)[: CARD_LIMIT - KEPT_PLACES] == [f"card_plain_{n}" for n in range(CARD_LIMIT - KEPT_PLACES)]  # new ones first, in order
    assert ids(cards)[CARD_LIMIT - KEPT_PLACES :] == kept[-KEPT_PLACES:]  # the last three kept, in the order they were already in


def test_places_new_cards_leave_empty_go_to_more_kept_cards(client, when):
    kept = [keep(client, when, minute, minute) for minute in range(10)]
    for number in range(2):
        june(client).today.put(plain(number))
    cards = shown(client)
    assert len(cards) == CARD_LIMIT
    assert ids(cards)[:2] == ["card_plain_0", "card_plain_1"]
    assert len([card for card in cards if card.stream and card.stream.kept]) == CARD_LIMIT - 2
    assert set(ids(cards)[2:]) == set(kept[-(CARD_LIMIT - 2) :])


def test_a_kept_card_the_limit_does_not_reach_is_not_lost(client, when):
    kept = [keep(client, when, minute, minute) for minute in range(5)]
    for number in range(9):
        june(client).today.put(plain(number))
    assert kept[0] not in ids(shown(client))  # out of view, as it was
    assert kept[0] in ids(june(client).life.all_cards())  # but Today still has it, and Not now still works on it
    assert press(client, kept[0], "act_not_now").status_code == 200


def test_when_a_card_was_kept_is_written_down_and_survives_a_restart(client, when):
    card_id = keep(client, when, 7, 1)
    assert stream(client).kept_since(card_id) == at(10, 7)
    saved = (june(client).settings.server.data_dir / "stream.json").read_text()
    assert at(10, 7).isoformat() in saved
    assert stream(client).kept_since("card_not_there") is None

"""Live cards: views, the Today stream, and actions the server does."""

import contract
from helpers import empty, fails, live, ok, until


def cards(client):
    return {card["id"]: card for card in ok(client.get("/v1/today"), contract.TODAY)["cards"]}


def press(client, card_id, action_id):
    return client.post(f"/v1/cards/{card_id}/actions/{action_id}")


def test_today_shows_every_kind_of_view(client):
    today = cards(client)
    views = {card["view"]["type"] for card in today.values() if "view" in card}
    # The order view appears once the latte is approved (below).
    assert views == {"photos", "media", "ticket", "money", "docs", "place"}
    assert {"view" in card for card in today.values()} == {True, False}
    assert {"proposal_id" in card for card in today.values()} == {True, False}
    for card in today.values():
        if "proposal_id" in card:
            assert card["proposal_id"] in {action["target"] for action in card["actions"] if action["kind"] == "approve"}


def test_the_stream_starts_with_every_card_then_sends_changes(client):
    before = cards(client)
    seen = []
    with client.stream("GET", "/v1/today/stream") as response:
        for name, data in live(response, contract.TODAY_EVENTS):
            seen.append((name, data))
            if len(seen) == len(before):
                assert [data["id"] for _, data in seen] == list(before)
                assert {name for name, _ in seen} == {"card"}
                ok(press(client, "card_now_playing", "act_play_pause"), contract.CARD)
            if len(seen) > len(before):
                break
    name, changed = seen[-1]
    assert (name, changed["id"], changed["view"]["playing"]) == ("card", "card_now_playing", False)


def test_media_buttons(client):
    paused = ok(press(client, "card_now_playing", "act_play_pause"), contract.CARD)
    assert paused["view"]["playing"] is False and paused["actions"][0]["label"] == "Play"
    playing = ok(press(client, "card_now_playing", "act_play_pause"), contract.CARD)
    assert playing["view"]["playing"] is True and playing["actions"][0]["label"] == "Pause"
    after = ok(press(client, "card_now_playing", "act_next"), contract.CARD)
    assert after["view"]["title"] != playing["view"]["title"] and after["view"]["position_s"] == 0
    assert cards(client)["card_now_playing"] == after


def test_a_choice_can_lead_to_something_you_approve(client):
    first = cards(client)["card_dinner"]
    other = ok(press(client, "card_dinner", "act_something_else"), contract.CARD)
    assert other["view"]["name"] != first["view"]["name"]

    asked = ok(press(client, "card_dinner", "act_sounds_good"), contract.CARD)
    assert asked["proposal_id"] == "prop_table"
    assert [(action["kind"], action["target"]) for action in asked["actions"]] == [("approve", "prop_table")]

    client.post("/v1/proposals/prop_table", json={"decision": "approve"})
    booked = until(lambda: not cards(client)["card_dinner"]["actions"] and cards(client)["card_dinner"])
    assert booked["body"] == "Table booked, confirmation GT-0042"


def test_an_approved_order_moves_through_its_steps_on_the_stream(client):
    steps = []
    with client.stream("GET", "/v1/today/stream") as response:
        events = live(response, contract.TODAY_EVENTS)
        for _ in cards(client):
            next(events)  # the cards as they are now
        client.post("/v1/proposals/prop_latte", json={"decision": "approve"})
        for name, data in events:
            assert (name, data["id"]) == ("card", "card_latte")
            steps.append(data["view"]["step"])
            if data["view"]["step"] == len(data["view"]["steps"]) - 1:
                assert data["title"] == "Your latte is ready" and "eta" not in data["view"]
                break
    assert steps == [0, 1, 2]
    assert cards(client)["card_latte"]["actions"] == []


def test_a_denied_proposal_takes_its_card_away(client):
    with client.stream("GET", "/v1/today/stream") as response:
        events = live(response, contract.TODAY_EVENTS)
        for _ in cards(client):
            next(events)
        client.post("/v1/proposals/prop_latte", json={"decision": "deny"})
        assert next(events) == ("remove", {"id": "card_latte"})
    assert "card_latte" not in cards(client)


def test_only_server_actions_are_done_by_the_server(client):
    before = cards(client)
    fails(press(client, "card_latte", "act_approve_latte"), 422, "invalid_request")
    fails(press(client, "card_now_playing", "act_nope"), 404, "not_found")
    fails(press(client, "card_nope", "act_next"), 404, "not_found")
    assert cards(client) == before


def test_live_cards_take_thumbs_too(client):
    empty(client.post("/v1/feedback", json={"target_type": "card", "target_id": "card_now_playing", "rating": "up"}))


def test_nights_count_what_you_taught(client):
    nights = ok(client.get("/v1/learned/nights", params={"limit": 60}), [contract.NIGHT])
    assert {"signals" in night for night in nights} == {True, False}

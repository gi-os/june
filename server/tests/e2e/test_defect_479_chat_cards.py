"""Issue 479: GET /v1/chat/messages sends each card with the status it had when written.

A card June raised in the chat is stored with her message when she writes it. While the server runs, the chat shows what
became of the card; after a restart it shows `waiting` for every card, whatever happened to it, because the status that was
stored is the one it was written with (the proposals route still says `done`, `denied`, `expired`). An app that draws a card
from the message then shows an Approve button that answers 409.
"""

from __future__ import annotations

from .harness.client import until
from .harness.flows import command_card, known_defect


def cards_in_the_chat(phone) -> dict[str, dict]:
    shown: dict[str, dict] = {}
    for message in phone.messages():
        for card in message.get("proposals") or []:
            shown[card["id"]] = card
    return shown


def says_what_is_true(phone, cards) -> list[str]:
    """The cards whose status in the chat is not the status the proposals route gives."""
    shown = cards_in_the_chat(phone)
    return [card["id"] for card in cards if shown[card["id"]]["status"] != phone.proposal(card["id"])["status"]]


@known_defect(479, "after a restart a card in the chat says waiting, whatever became of it")
def test_a_card_in_the_chat_shows_what_became_of_it_also_after_a_restart(make_server, model):
    server = make_server()
    phone = server.pair("iPhone")
    model.wake = "It ran."
    done = command_card(phone, model, "touch chat-done.txt")
    assert phone.approve(done["id"]).status_code == 200
    assert phone.finished(done["id"], seconds=30)["status"] == "done"
    until(lambda: phone.messages()[-1]["text"].startswith("It ran"), seconds=30, what="June to say it ran")  # her follow-up is over
    known = len(phone.messages())
    denied = command_card(phone, model, "touch chat-denied.txt")
    assert phone.deny(denied["id"]).status_code == 200
    until(lambda: len(phone.messages()) > known + 2 and phone.messages()[-1]["role"] == "june", seconds=30, what="June to answer the no")
    assert says_what_is_true(phone, [done, denied]) == []  # while the server runs, the chat is right

    server.restart()
    assert [phone.proposal(card["id"])["status"] for card in (done, denied)] == ["done", "denied"]  # the proposals still are
    assert says_what_is_true(phone, [done, denied]) == [], "the chat says waiting for cards that were answered"

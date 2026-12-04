"""What the phone watches while it waits: the Today stream, and a message that waits its turn in chat."""

from __future__ import annotations

import threading

from helpers import fails

from .harness.client import until
from .harness.flows import command_card, workspace
from .harness.model import user


def test_what_happens_after_an_approval_arrives_on_the_today_stream_and_june_says_how_it_went(june, phone, model):
    watching = phone.watch("/today/stream")
    assert watching.wait_for(lambda name, data: name == "ready", what="the stream to open")  # the phone's Today screen is open

    model.wake = "It is made, and it ran."  # what she says when she picks the turn up again
    card = command_card(phone, model, "touch streamed.txt")
    assert phone.approve(card["id"]).status_code == 200
    event = watching.wait_for(lambda name, data: name == "proposal" and data["id"] == card["id"] and data["status"] == "done", what="the outcome")
    assert event[1]["result"]
    assert (workspace(june) / "streamed.txt").exists()

    # Nobody asked her anything: after the card was answered she picked the turn up again and said what happened.
    until(lambda: phone.messages()[-1]["text"].startswith("It is made, and it ran"), what="June's follow-up in the chat")
    assert user(model.background_seen[-1]).startswith("(They approved it, and it ran")  # and what she was told to go on from


def test_a_message_sent_while_june_is_answering_waits_and_can_be_taken_back(june, phone, model):
    model.script({"content": "Let me think about that for a bit, one word after another.", "slow": 0.25})
    answering = {}
    first = threading.Thread(target=lambda: answering.setdefault("reply", phone.chat("first message")))
    first.start()
    until(lambda: phone.get("/chat/queue").json()["working"], what="June to start answering")

    second = phone.watch("/chat/messages", method="POST", body={"text": "second message", "agent": "local"})
    queued = second.wait_for(lambda name, data: name == "queued", what="the second message to be queued")[1]
    assert queued["position"] == 1  # next in line, behind the answer June is writing
    line = phone.get("/chat/queue").json()
    assert line["working"] is True and [item["text"] for item in line["items"]][-1] == "second message"

    assert phone.delete(f"/chat/queue/{queued['id']}").status_code == 204  # taken back before its turn
    first.join(60)
    assert answering["reply"].done is not None
    assert second.ended.wait(30) and second.error is None and "done" not in second.names()  # its stream just ends

    assert "second message" not in [m["text"] for m in phone.messages()]  # not kept
    assert "second message" not in [user(r) for r in model.requests]  # and never sent to the model
    until(lambda: phone.get("/chat/queue").json() == {"thread": "main", "working": False, "items": []}, seconds=30, what="the queue to be empty")
    fails(phone.delete(f"/chat/queue/{queued['id']}"), 404, "not_found")

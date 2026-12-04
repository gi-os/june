"""The small texts chat reads (#537): the hour, what to do after a card for something else, and a day on an old message.

What the model does differently is in each test: it is told the hour (so "what is left of today" has an answer), it is told
that part of a request may be done already when a card for a note or a file goes through (so it doesn't do it twice), and it
reads its look-ahead chat lines with the day on the old ones (so "yesterday evening" is not mistaken for tonight).
"""

from __future__ import annotations

import datetime as dt

from june_server import clock
from june_server.hustle import asks_for_facts
from june_server.models import Message
from helpers import until
from test_chat import send
from test_checkins import at, when  # noqa: F401 (fixture)
from test_local_model import LOOKED_UP, fake_model, model_chat  # noqa: F401 (fixtures)
from test_worker import june, lm  # noqa: F401 (fixtures)

HOUR = "## What time it is"


def system_of(request: dict) -> str:
    return request["messages"][0]["content"]


# --- the hour ---------------------------------------------------------------------------------------------------


def test_the_chat_prompt_ends_with_the_hour_where_they_are(model_chat, fake_model, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: at(14, 5))
    question = "how much of today is left?"
    assert asks_for_facts(question)  # it looks first, so the hour is read on each round of the turn
    fake_model.replies += [LOOKED_UP, "about nine hours, until bed"]
    assert send(model_chat, text=question, agent="local")[-1][0] == "done"
    rounds = [system_of(call) for call in fake_model.calls if call.get("max_tokens") != 1]
    assert len(rounds) == 2
    for system in rounds:
        assert system.endswith("It is 14:05 where they are. Use it for anything about today: what is left of it, whether it is too late to call, how long until something.")
        assert system.index(HOUR) > system.index("Today is")  # after the date and everything else


def test_the_start_of_the_prompt_is_the_same_from_minute_to_minute(model_chat, fake_model, monkeypatch):
    """The model server keeps what it read of the prompt before: the hour is at the end so a new minute costs one line."""
    heads = []
    for minute in (5, 6):
        monkeypatch.setattr(clock, "now", lambda minute=minute: at(14, minute))
        fake_model.replies += [LOOKED_UP, "fine"]
        send(model_chat, text="how much of today is left?", agent="local")
        heads.append(system_of([call for call in fake_model.calls if call.get("max_tokens") != 1][-1]))
    assert heads[0] != heads[1] and "14:05" in heads[0] and "14:06" in heads[1]
    assert heads[0].split(HOUR)[0] == heads[1].split(HOUR)[0]


# --- after a card ------------------------------------------------------------------------------------------------


def carry_on(client, fake_model, **how) -> str:
    """What June is handed after a card they approved: the note she carries on from."""
    june = client.app.state.june
    fake_model.replies.append("ok")
    client.portal.call(lambda: june._carry_on("make the note and then file it", **how))
    until(lambda: not june._carrying)
    return fake_model.calls[-1]["messages"][-1]["content"]


def test_after_a_card_for_something_else_part_of_it_may_be_done_already(model_chat, fake_model):
    handed = carry_on(model_chat, fake_model)
    assert handed.startswith("(They approved the step you asked about, and it went through. What they asked for: make the note and then file it")
    assert "Some of that may already be done: look at what you did, and carry on only with what is left." in handed
    assert "Read the page again" not in handed  # there is no page


def test_after_a_step_in_the_browser_she_still_reads_the_page_again(model_chat, fake_model):
    handed = carry_on(model_chat, fake_model, page=True)
    assert "Read the page again if you need it, and carry on with what they asked." in handed
    assert "may already be done" not in handed


# --- the look-ahead ----------------------------------------------------------------------------------------------


def said(role: str, text: str, when_: dt.datetime) -> Message:
    return Message(id=f"msg_{abs(hash((role, text)))}", role=role, text=text, created_at=when_, where="local", memory=[], tools=[], skills=[], model="")


def test_the_look_ahead_reads_its_chat_lines_with_a_day_on_the_old_ones(june, lm, when):
    when(14, 0)
    june.messages += [
        said("you", "remind me about the dentist", dt.datetime(2026, 11, 29, 21, 15).astimezone()),  # a Sunday evening
        said("june", "I will", dt.datetime(2026, 11, 29, 21, 16).astimezone()),
        said("you", "and the rent", at(8, 30)),  # this morning
        said("june", "noted", at(8, 31)),
    ]
    body, _ = june.worker._ahead_context(clock.now())
    lines = body.split("The last of your chat, newest last:\n", 1)[1].splitlines()
    assert lines == [
        "- them (Sun 21:15): remind me about the dentist",
        "- you (Sun 21:16): I will",
        "- them (08:30): and the rent",
        "- you (08:31): noted",
    ]

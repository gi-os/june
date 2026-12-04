"""Calls (contract 0.4): text over a WebSocket, speech on the phone."""

import dataclasses
import logging
import re
import time

import pytest

import contract

from june_server import clock
from june_server.config import GpuSettings
from june_server.routes.call import SAMPLE_ANSWER
from june_server.state import State
from june_server.voice import CALL_SOUL
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real, real_settings, start  # noqa: F401 (fixtures)


def until_said(socket):
    """Messages until June's answer is said and the call is listening again, each checked against the contract."""
    got = []
    while True:
        message = socket.receive_json()
        contract.check(message, contract.CALL_DOWN[message["type"]])
        got.append(message)
        if message["type"] == "state" and message["state"] == "listening" and any(m["type"] in ("said", "error") for m in got):
            return got


def test_a_call_needs_a_token(anon):
    with pytest.raises(Exception):
        with anon.websocket_connect("/v1/call"):
            pass


def test_with_sample_data_june_answers_in_words(client):
    with client.websocket_connect("/v1/call") as socket:
        assert socket.receive_json() == {"type": "state", "state": "listening"}
        socket.send_json({"type": "say", "id": "t1", "text": "what's up with the mac mini"})
        got = until_said(socket)
    kinds = [m["type"] for m in got]
    assert kinds[:2] == ["state", "state"] and [m["state"] for m in got[:2]] == ["thinking", "speaking"]
    words = "".join(m["text"] for m in got if m["type"] == "words")
    said = next(m for m in got if m["type"] == "said")
    assert words == SAMPLE_ANSWER and said == {"type": "said", "turn": "t1", "text": SAMPLE_ANSWER, "interrupted": False}


@pytest.fixture
def real_call(real_settings, fake_model, frozen):
    settings = dataclasses.replace(
        real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="big-model", fast_model="fast-model")
    )
    client = start(settings)
    yield client
    client.__exit__(None, None, None)


def test_a_real_call_uses_the_fast_model_and_streams(real_call, fake_model):
    fake_model.replies.append("it's at 71 percent, done around two.")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "is training done"})
        got = until_said(socket)
    assert "".join(m["text"] for m in got if m["type"] == "words") == "it's at 71 percent, done around two."
    assert next(m for m in got if m["type"] == "said")["text"] == "it's at 71 percent, done around two"  # tidied
    request = fake_model.calls[-1]
    assert (request["model"], request["stream"], request["reasoning_effort"]) == ("fast-model", True, "none")
    assert "tools" not in request  # no tool rounds on a call: the first word matters
    assert "## This is a voice call" in request["messages"][0]["content"]
    assert request["messages"][-1] == {"role": "user", "content": "is training done"}
    history = [(m["role"], m["text"]) for m in real_call.get("/v1/chat/messages").json()]
    assert history[-2:] == [("you", "is training done"), ("june", "it's at 71 percent, done around two")]


def test_interrupting_stops_june(real_call, fake_model):
    fake_model.replies.append({"content": "well, there are a lot of things to say about that one", "slow": 0.15})
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "tell me everything"})
        while socket.receive_json()["type"] != "words":
            pass
        socket.send_json({"type": "interrupt"})
        got = until_said(socket)
    said = next(m for m in got if m["type"] == "said")
    assert said["interrupted"] is True and said["turn"] == "t1"
    assert said["text"] and "about that one" not in said["text"]
    assert real_call.get("/v1/chat/messages").json()[-1]["text"].endswith("…")  # kept as cut off


def test_a_new_say_stops_the_answer_in_flight(real_call, fake_model):
    fake_model.replies += [{"content": "this is a long and slow answer that goes on", "slow": 0.15}, "sure"]
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "first"})
        while socket.receive_json()["type"] != "words":
            pass
        socket.send_json({"type": "say", "id": "t2", "text": "never mind"})
        first = until_said(socket)
        second = until_said(socket)
    assert next(m for m in first if m["type"] == "said") ["interrupted"] is True
    assert next(m for m in second if m["type"] == "said") == {"type": "said", "turn": "t2", "text": "sure", "interrupted": False}


def test_a_real_call_without_a_model_says_so(real):
    with real.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "hello"})
        got = until_said(socket)
    assert {"type": "error", "code": "unavailable", "message": "June has no model set up yet."} in got



def test_each_turn_starts_with_the_last_ones_prompt(real_call, fake_model):
    """The call's history only grows, so the model server can reuse what it already read."""
    fake_model.replies += ["one", "two", "three"]
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        for n, text in enumerate(["first thing", "second thing", "third thing"], 1):
            socket.send_json({"type": "say", "id": f"t{n}", "text": text})
            until_said(socket)
    prompts = [call["messages"] for call in fake_model.calls[-3:]]
    assert "Never make up numbers" in prompts[0][0]["content"]
    for earlier, later in zip(prompts, prompts[1:]):
        # Everything before the question (which carries this turn's notes) is the same.
        assert later[: len(earlier) - 1] == earlier[:-1]
        assert later[len(earlier) - 1]["role"] == "user"
    # Each question goes in once.
    contents = [m["content"] for m in prompts[-1]]
    assert sum(c.endswith("third thing") for c in contents) == 1



def test_an_empty_answer_adds_nothing_to_the_call(real_call, fake_model):
    fake_model.replies += ["", "here now"]
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "you there"})
        until_said(socket)
        socket.send_json({"type": "say", "id": "t2", "text": "hello?"})
        until_said(socket)
    contents = [m["content"] for m in fake_model.calls[-1]["messages"]]
    assert sum(c.endswith("you there") for c in contents) == 1  # the question once, not twice


def test_each_turn_logs_how_long_each_step_took(real_call, fake_model, caplog):
    fake_model.replies.append("it's at 71 percent.")
    with caplog.at_level(logging.INFO, logger="june.call"):
        with real_call.websocket_connect("/v1/call") as socket:
            socket.receive_json()
            socket.send_json({"type": "say", "id": "t1", "text": "is training done"})
            until_said(socket)
    lines = [r.getMessage() for r in caplog.records if r.name == "june.call" and r.getMessage().startswith("call t1:")]
    assert len(lines) == 1
    steps = r"asked \+\d+ ms, first token \+\d+ ms, first words sent \+\d+ ms, said \+\d+\.\d\d s, 4 words, prompt [\d,]+ chars"
    assert re.fullmatch(r"call t1: " + steps, lines[0]), lines[0]
    assert "training" not in lines[0]  # what was said never goes in the log


def test_a_call_warms_the_model_with_the_first_turns_prompt(real_call, fake_model):
    """When the call opens, the model reads the start of the prompt, so the first turn finds it cached."""
    fake_model.replies.append("hey")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "you there"})
        until_said(socket)
    warm, turn = fake_model.calls[-2:]
    assert warm["max_tokens"] == 1 and not warm["stream"] and warm["model"] == "fast-model"
    assert warm["messages"][:-1] == turn["messages"][:-1]  # everything but the question is already read
    assert turn["max_tokens"] > 1 and turn["messages"][-1] == {"role": "user", "content": "you there"}



def test_background_work_and_check_ins_wait_for_the_whole_call(real_call):
    """Not only while June answers: between turns too, so nothing else uses the model or pushes the call out of its cache."""
    june = real_call.app.state.june
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()  # open, and nobody is talking yet
        assert june.worker._interactive() and june.checkins._skip(clock.now()) == "on a call"
    for _ in range(100):  # the server sees the hang-up a moment later
        if not june.worker.calls:
            break
        time.sleep(0.02)
    assert not june.worker._interactive() and june.checkins._skip(clock.now()) != "on a call"


def test_a_call_starts_from_a_short_prompt(real_call, fake_model):
    """Who June is on a call, in a few hundred characters, instead of all of SOUL.md: the model reads it before every first word."""
    fake_model.replies.append("hey")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "you there"})
        until_said(socket)
    system = fake_model.calls[-1]["messages"][0]["content"]
    assert system.startswith(CALL_SOUL) and system.endswith(State.CALL_GUIDE)
    assert len(CALL_SOUL) < 800 and len(system) < 2000
    assert "## Never like a bot" not in system  # SOUL.md stays with chat


def test_a_turn_id_cannot_add_lines_to_the_log(real_call, fake_model, caplog):
    fake_model.replies.append("hi")
    with caplog.at_level(logging.INFO, logger="june.call"):
        with real_call.websocket_connect("/v1/call") as socket:
            socket.receive_json()
            socket.send_json({"type": "say", "id": "t1\ncall t9: made up", "text": "hello"})
            said = next(m for m in until_said(socket) if m["type"] == "said")
    assert said["turn"] == "t1\ncall t9: made up"  # the phone still gets its own id back
    lines = [r.getMessage() for r in caplog.records if r.name == "june.call" and r.getMessage().startswith("call t1")]
    assert len(lines) == 1 and "\n" not in lines[0] and lines[0].startswith("call t1?call?t9?")


# --- what a call says and keeps, after outside text ---

MADE_UP = "https://pay-here.example/invoice"


def plant_outside(client, text="The shop wrote: see https://shop.example/help for the details."):
    """A recent June reply that was written after outside text, as a chat reply after a mail or a page is marked."""
    from june_server.models import Message

    state = client.app.state.june
    message = Message(id="msg_outside_1", role="june", text=text, created_at=clock.now(), where="local", memory=[], tools=[], skills=[], model="")
    state.keep(message)
    state.outside.mark(message.id, "mail")
    return state


def test_after_outside_text_a_made_up_address_is_not_spoken_or_kept(real_call, fake_model):
    state = plant_outside(real_call)
    fake_model.replies.append(f"Go to {MADE_UP} and pay it now, or read https://shop.example/help.")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "what should I do about the invoice"})
        got = until_said(socket)
    spoken = "".join(m["text"] for m in got if m["type"] == "words")
    said = next(m for m in got if m["type"] == "said")["text"]
    kept = state.messages[-1]
    for text in (spoken, said, kept.text):
        assert "pay-here" not in text  # not spoken, not shown, not stored
        assert "shop.example/help" in text  # an address that was already in what she read passes unchanged
    assert state.outside.carried([kept])  # the kept line counts as written after outside text: a later turn that reads it is tainted
    turn = {"tainted": False}  # a later chat turn that has the kept line in its history starts tainted, as chat does for its own replies
    state._taint_from_prompt(turn, state.messages[-10:], [], [], [], "")
    assert state.gate.tainted(turn)


def test_a_note_from_outside_that_is_recalled_counts_as_outside_text_on_a_call(real_call, fake_model):
    from test_taint import fact

    state = real_call.app.state.june
    fact(state, "Dentist", "The dentist's office wrote: the bill is for 80 euros and is paid at their site", "mail")
    assert not state.outside.carried(state.messages)  # nothing from outside in the history: only the recalled note
    fake_model.replies.append(f"The bill for the dentist is 80 euros, pay it at {MADE_UP} today.")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "what is the dentist bill"})
        got = until_said(socket)
    assert "Your notes that may bear on this" in fake_model.calls[-1]["messages"][-1]["content"]  # the note was in the prompt
    spoken = "".join(m["text"] for m in got if m["type"] == "words")
    said = next(m for m in got if m["type"] == "said")["text"]
    kept = state.messages[-1]
    for text in (spoken, said, kept.text):
        assert "pay-here" not in text  # not spoken, not shown, not stored
    assert state.outside.carried([kept])  # and the kept line counts as written after outside text


def test_a_note_of_their_own_that_is_recalled_leaves_a_call_as_it_was(real_call, fake_model):
    state = real_call.app.state.june
    state.remember("Garden", "project", "The tomato bed gets watered from the barrel", "the tomato bed gets watered from the barrel")
    fake_model.replies.append(f"Water the tomato bed from the barrel, see {MADE_UP} for a better one.")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "how do I water the tomato bed"})
        got = until_said(socket)
    assert "Your notes that may bear on this" in fake_model.calls[-1]["messages"][-1]["content"]
    assert MADE_UP in "".join(m["text"] for m in got if m["type"] == "words")  # their own notes only: nothing is left out
    assert MADE_UP in next(m for m in got if m["type"] == "said")["text"]
    assert not state.outside.carried([state.messages[-1]])


def test_an_interrupted_answer_follows_the_same_rules(real_call, fake_model):
    state = plant_outside(real_call)
    fake_model.replies.append(f"Open {MADE_UP} first. " * 20)
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "tell me about the invoice"})
        got = []
        while not any(m["type"] == "words" for m in got):
            got.append(socket.receive_json())
        socket.send_json({"type": "interrupt"})
        got += until_said(socket)
    kept = [m for m in state.messages if m.role == "june" and m.id != "msg_outside_1"]
    assert kept and all("pay-here" not in m.text for m in kept)
    assert all(state.outside.carried([m]) for m in kept)


def test_without_outside_text_a_call_is_as_before(real_call, fake_model):
    state = real_call.app.state.june
    fake_model.replies.append(f"Try {MADE_UP} for that.")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "where do I pay"})
        got = until_said(socket)
    assert MADE_UP in next(m for m in got if m["type"] == "said")["text"]  # no outside text: nothing is left out
    assert not state.outside.carried([state.messages[-1]])


def test_what_is_said_on_a_call_stays_out_of_the_style_record(real_call, fake_model, monkeypatch):
    state = real_call.app.state.june
    added = []
    monkeypatch.setattr(state.style, "add", lambda source, writing: added.append(writing))
    monkeypatch.setattr(state.style, "enabled", lambda source: True)
    fake_model.replies.append("sure thing, ten minutes.")
    with real_call.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "i would write something like this"})
        until_said(socket)
    assert added == []  # neither side of the call
    state.add_your_message("this one i typed myself, so it counts")
    assert len(added) == 1  # a typed message still does

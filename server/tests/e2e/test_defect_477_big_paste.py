"""Issue 477: one big paste makes the next 20 messages fail, and every model failure is worded "Could not reach the model".

Chat takes a message of any size and sends the last 20 messages whole with every turn. After one big message that the model
refuses (llama-server answers HTTP 400, "the request exceeds the available context size"), every later turn carries it and
is refused too, until it leaves the window. And for a refusal, an HTTP 500 and an answer that stops midway alike, June says
she could not reach the model, when the box did answer. Fixed in #547; these tests failed on the code before it.
"""

from __future__ import annotations

import httpx2 as httpx
import pytest

from .harness.model import ScriptedModel

BIG = "Please summarise this: " + "a very long document, " * 9000  # about 200 kB


@pytest.fixture(scope="module")
def model():
    with ScriptedModel(faults=True) as scripted:  # an address that can answer the way a model server does when it is in trouble
        yield scripted


def test_the_model_stand_in_refuses_what_is_too_big_and_answers_the_rest(model):
    """The stand-in itself, asked directly: what these tests rely on (not June)."""
    model.refuse_over(1000)
    ask = lambda text: httpx.post(f"{model.url}/chat/completions", json={"messages": [{"role": "user", "content": text}]}, timeout=30)
    assert ask("hello").status_code == 200
    refused = ask("x" * 5000)
    assert refused.status_code == 400 and "exceeds the available context size" in refused.text


def test_a_message_too_big_for_the_model_does_not_lock_the_chat(june, phone, model):
    model.refuse_over(100_000)
    assert phone.chat("hello").error is None
    phone.chat(BIG)  # turned down, however it is worded
    for number in range(1, 4):
        reply = phone.chat(f"are you there? ({number})")
        if reply.error is None:
            return  # answered: the big message no longer stands in the way
    pytest.fail("three messages after the big one are all refused: it travels with every turn")


@pytest.mark.parametrize("status, text", [(400, "the request exceeds the available context size"), (500, "the model crashed")])
def test_a_model_that_answers_with_an_error_is_not_called_unreachable(june, phone, model, status, text):
    model.fail_with(status, text)
    reply = phone.chat("hello")
    assert reply.error is not None
    assert "Could not reach" not in reply.error["message"], reply.error  # the box did answer


def test_an_answer_that_stops_midway_is_not_called_unreachable(june, phone, model):
    model.script("A long answer that has hardly begun when the connection to the model box is cut. " * 10)
    model.stop_midway(after_bytes=500)
    reply = phone.chat("tell me a lot")
    assert reply.error is not None
    assert "Could not reach" not in reply.error["message"], reply.error

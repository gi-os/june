"""A request for help in the browser that June made from chat ends when nobody comes (issue 595).

She asked for them in the browser and waited a day for them to hand it back. Then she stopped waiting and went quiet, but the
browser stayed ``needs_you`` for good: every browser tool of hers failed "busy" and the card on Today stayed, until somebody
handed it back through the live view. Now the end of the wait frees the browser, and June says so in the chat.
"""

from __future__ import annotations

import pytest

from helpers import until
from june_server import browser as browser_module
from june_server import state as state_module
from test_browser import real_browsing, tool  # noqa: F401 (real_browsing is a fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)

pytestmark = pytest.mark.timeout(30)

WORDS = "I stopped waiting for you in the browser, so it is free again. Tell me if you want me to try again."


def june_said(client) -> list[str]:
    return [message["text"] for message in client.get("/v1/chat/messages").json() if message["role"] == "june"]


def test_a_request_for_help_made_from_chat_ends_when_nobody_comes(real_browsing, monkeypatch):
    client, june, fake, _ = real_browsing
    monkeypatch.setattr(state_module, "HELP_WAIT", 0.3)  # a day on the server, a moment here
    monkeypatch.setattr(browser_module, "WAIT_STEP", 0.02)
    tool(client, june, "browser_ask_for_help", note="Enter the code")  # as a chat turn asks for them
    assert june.browser.state == "needs_you" and [c["id"] for c in client.get("/v1/today").json()["cards"]] == ["card_browser"]
    until(lambda: june.browser.state == "idle", seconds=10)  # nobody came: the browser is free again (it stayed needs_you before)
    assert "card_browser" not in [c["id"] for c in client.get("/v1/today").json()["cards"]]
    assert june_said(client).count(WORDS) == 1  # and they are told, once
    result, *_ = tool(client, june, "browser_open", url="https://shop.example/")
    assert "Page: Shop" in result  # June's browser tools work again


def test_help_that_is_given_in_time_goes_on_as_before(real_browsing, monkeypatch):
    client, june, fake, model = real_browsing
    monkeypatch.setattr(state_module, "HELP_WAIT", 30.0)
    monkeypatch.setattr(browser_module, "WAIT_STEP", 0.02)
    model.replies.append("went on after the code")
    tool(client, june, "browser_ask_for_help", note="Enter the code")
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    until(lambda: "went on after the code" in june_said(client), seconds=10)
    assert WORDS not in june_said(client)  # they came, so nothing is said about nobody coming

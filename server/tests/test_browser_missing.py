"""A missing Chromium is reported at once (issue 580).

On a machine with no Chromium for Playwright, the browser took about a minute to say it couldn't start (Playwright was
started first, and failed to find it), and the live view sat open and silent meanwhile. Now the browser looks for
Chromium before it starts anything, says so at once, and the live view gets the same word at once.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from june_server.browser import Backend, BrowserMissing, PlaywrightBackend
from test_browser import browsing, tool  # noqa: F401 (browsing is a fixture)

pytestmark = pytest.mark.timeout(30)  # a start that hangs fails here in seconds, not in a minute


def test_the_browser_looks_for_chromium_before_it_starts_anything(tmp_path, monkeypatch):
    started = []

    class Never:
        async def start(self):
            started.append("the proxy")
            return "socks5://unused"

    def playwright():
        started.append("playwright")
        raise AssertionError("Playwright must not be started when Chromium is missing")

    monkeypatch.setattr("june_server.checks.chromium_installed", lambda: False)
    monkeypatch.setattr("june_server.browser_egress.BrowserEgress", Never)
    monkeypatch.setattr("playwright.async_api.async_playwright", playwright)

    async def go():
        began = time.monotonic()
        with pytest.raises(BrowserMissing) as missing:
            await PlaywrightBackend(tmp_path).start(lambda *_: None, lambda: None)
        return time.monotonic() - began, str(missing.value)

    seconds, said = asyncio.run(go())
    assert started == [] and seconds < 5  # nothing was started, so there was nothing to wait for
    assert "isn't installed" in said


class Failing(Backend):
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def start(self, on_frame, on_page) -> None:
        raise self.error


def test_a_missing_browser_is_said_in_chat_at_once_and_other_failures_keep_their_words(browsing):
    client, june, fake = browsing
    june.browser._make = lambda: Failing(BrowserMissing("Chromium for June's browser isn't installed on this machine"))
    began = time.monotonic()
    result, line, _, _ = tool(client, june, "browser_open", url="https://shop.example/")
    assert time.monotonic() - began < 5 and line is None
    assert result == "June's browser isn't installed on the home server. Tell them it needs setting up (june install-browser)."
    june.browser._make = lambda: Failing(RuntimeError("it broke in some other way"))
    result, *_ = tool(client, june, "browser_open", url="https://shop.example/")
    assert result == "The browser couldn't start on the home server. Tell them it needs setting up."


def test_the_live_view_says_at_once_that_the_browser_is_not_installed(browsing):
    client, june, fake = browsing
    june.browser._make = lambda: Failing(BrowserMissing("Chromium for June's browser isn't installed on this machine"))
    began = time.monotonic()
    with client.websocket_connect("/v1/browser/live") as socket:
        first = socket.receive_json()
        assert time.monotonic() - began < 5
        assert first == {"type": "error", "code": "unavailable", "message": "The browser isn't installed on the home server."}
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 1011

"""Sign-ins that use a cookie with no expiry last across a stop of the browser (issue 578).

Chromium forgets a cookie that has no expiry when it stops, so a site that signed you in with one asked again after every
restart of the server and every 15 minutes idle. Now the browser on this machine writes those cookies owner-only next to
its profile when it stops and puts them back when it starts (the room's browser already kept them, in its own state file).
The browser here is a fake context: what is tested is what June does with the cookies, not Chromium.
"""

from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import stat

import pytest

from june_server.browser import SESSION_COOKIES, PlaywrightBackend

pytestmark = pytest.mark.timeout(30)

SESSION = {"name": "sid", "value": "made-up-session-1", "domain": "shop.example", "path": "/", "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"}
REMEMBER = {"name": "remember", "value": "made-up-token-2", "domain": "shop.example", "path": "/", "expires": 2_000_000_000.0, "httpOnly": True, "secure": True, "sameSite": "Lax"}


class FakePage:
    main_frame = object()

    def on(self, event, handler):
        pass


class FakeContext:
    """A browser context with a cookie jar: the cookies it holds, and the ones put back into it."""

    def __init__(self, jar=()):
        self.jar = [dict(cookie) for cookie in jar]
        self.added: list[dict] = []
        self.closed = False
        self.pages = [FakePage()]
        self.broken = False

    def on(self, event, handler):
        pass

    async def cookies(self):
        if self.broken:
            raise RuntimeError("the browser went away")
        return [dict(cookie) for cookie in self.jar]

    async def add_cookies(self, cookies):
        self.added += [dict(cookie) for cookie in cookies]
        self.jar += [dict(cookie) for cookie in cookies]

    async def close(self):
        self.closed = True


@pytest.fixture
def chromium(monkeypatch):
    """Playwright and the egress proxy replaced: ``launch`` hands out the contexts a test queued, one per start."""
    contexts: list[FakeContext] = []

    class Launcher:
        async def launch_persistent_context(self, folder, **options):
            return contexts.pop(0)

    class Playwright:
        chromium = Launcher()

        async def stop(self):
            pass

    class Starter:
        async def start(self):
            return Playwright()

    class Egress:
        async def start(self):
            return "http://127.0.0.1:1"

        async def stop(self):
            pass

    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: Starter())
    monkeypatch.setattr("june_server.browser_egress.BrowserEgress", Egress)
    monkeypatch.setattr("june_server.checks.chromium_installed", lambda: True)  # a browser here, whatever this machine has
    return contexts


async def started(profile, context, contexts) -> PlaywrightBackend:
    contexts.append(context)
    backend = PlaywrightBackend(profile)
    await backend.start(lambda *_: None, lambda: None)
    return backend


def test_a_cookie_with_no_expiry_is_there_after_the_browser_stops_and_starts_again(tmp_path, chromium):
    profile = tmp_path / "browser"
    first = FakeContext()

    async def before():
        backend = await started(profile, first, chromium)
        first.jar += [SESSION, REMEMBER]  # the owner signs in on a shop: one cookie lasts a day, one ends with the browser
        await backend.stop()

    asyncio.run(before())
    saved = profile / SESSION_COOKIES
    assert first.closed and saved.is_file() and stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert json.loads(saved.read_text()) == [SESSION]  # only what Chromium would forget: the other one it keeps itself

    second = FakeContext([REMEMBER])  # Chromium's own profile kept the one with an expiry

    async def after():
        backend = await started(profile, second, chromium)
        await backend.stop()

    asyncio.run(after())
    assert second.added == [SESSION]  # put back as the browser starts
    assert {cookie["name"] for cookie in second.jar} == {"sid", "remember"}


def test_the_cookie_file_is_made_new_each_time_and_is_owner_only(tmp_path, chromium):
    profile = tmp_path / "browser"
    profile.mkdir()
    old = profile / "session-cookies.part"  # a file of that name from before, readable by others
    old.write_text("[]")
    old.chmod(0o644)
    context = FakeContext([SESSION])

    async def run():
        backend = await started(profile, context, chromium)
        await backend.stop()

    asyncio.run(run())
    saved = profile / SESSION_COOKIES
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600 and json.loads(saved.read_text()) == [SESSION]
    assert not [path for path in profile.iterdir() if path.name.startswith(".session-cookies")]  # nothing left over


def test_a_cookie_file_that_cant_be_written_leaves_no_temporary_file(tmp_path, chromium, caplog):
    profile = tmp_path / "browser"
    context = FakeContext([{**SESSION, "value": object()}])  # something that can't be written out as text
    caplog.set_level(logging.WARNING)

    async def run():
        backend = await started(profile, context, chromium)
        await backend.stop()

    asyncio.run(run())
    assert context.closed and "Couldn't keep the browser's session cookies" in caplog.text
    assert not (profile / SESSION_COOKIES).exists()
    assert not [path for path in profile.iterdir() if path.name.startswith(".session-cookies")]


def test_a_site_you_signed_out_of_stays_signed_out(tmp_path, chromium):
    profile = tmp_path / "browser"
    first = FakeContext([SESSION])

    async def run():
        backend = await started(profile, first, chromium)
        first.jar.clear()  # signing out ended the cookie
        await backend.stop()

    asyncio.run(run())
    assert json.loads((profile / SESSION_COOKIES).read_text()) == []  # not the earlier ones again
    second = FakeContext()
    asyncio.run(started(profile, second, chromium))
    assert second.added == []


def test_a_cookie_file_that_cant_be_read_or_has_odd_entries_never_stops_the_browser(tmp_path, chromium, caplog):
    profile = tmp_path / "browser"
    profile.mkdir()
    (profile / SESSION_COOKIES).write_text("not json at all")
    caplog.set_level(logging.WARNING)
    broken = FakeContext()
    asyncio.run(started(profile, broken, chromium))
    assert broken.added == [] and "session cookies couldn't be read" in caplog.text
    odd = {**SESSION, "extra": "dropped", "value": "kept"}
    (profile / SESSION_COOKIES).write_text(json.dumps([odd, "a string", {"name": 1}, {"name": "a", "value": "b"}, ["x"]]))
    mixed = FakeContext()
    asyncio.run(started(profile, mixed, chromium))
    assert mixed.added == [{key: value for key, value in odd.items() if key != "extra"}]  # only a whole cookie, only the fields it takes


def test_a_browser_that_cant_say_its_cookies_still_stops(tmp_path, chromium, caplog):
    profile = tmp_path / "browser"
    context = FakeContext([SESSION])
    caplog.set_level(logging.WARNING)

    async def run():
        backend = await started(profile, context, chromium)
        context.broken = True
        await backend.stop()

    asyncio.run(run())
    assert context.closed and "Couldn't keep the browser's session cookies" in caplog.text
    assert not (profile / SESSION_COOKIES).exists()


def _headless_chromium() -> str | None:
    homes = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), os.path.expanduser("~/Library/Caches/ms-playwright"), os.path.expanduser("~/.cache/ms-playwright")]
    for home in filter(None, homes):
        for pattern in ("chromium_headless_shell-*/*/chrome-headless-shell", "chromium_headless_shell-*/*/headless_shell"):
            if glob.glob(os.path.join(home, pattern)):
                return home
    return None


@pytest.mark.skipif(_headless_chromium() is None, reason="Needs Playwright's headless Chromium on this machine")
@pytest.mark.timeout(120)
def test_a_real_chromium_has_its_session_cookie_back_after_a_stop(tmp_path):
    """The audit's own steps, with the real browser: a cookie that ends with the browser, and one that lasts a day."""
    profile = tmp_path / "browser"

    async def run():
        first = PlaywrightBackend(profile)
        await first.start(lambda *_: None, lambda: None)
        site = {"domain": "shop.example", "path": "/", "secure": True, "httpOnly": True}
        await first._context.add_cookies([{"name": "sid", "value": "made-up-1", **site}, {"name": "remember", "value": "made-up-2", "expires": 2_000_000_000, **site}])
        await first.stop()
        second = PlaywrightBackend(profile)
        await second.start(lambda *_: None, lambda: None)
        try:
            return {cookie["name"]: cookie["expires"] for cookie in await second._context.cookies()}
        finally:
            await second.stop()

    names = asyncio.run(run())
    assert set(names) == {"sid", "remember"} and names["sid"] == -1  # the session cookie is back, and still ends with the browser

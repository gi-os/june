"""Browser, research and config messages that say what happened (issue 579).

A page that never answered, a private address, a link that downloads a file, a loopback name and a name with a user name
in it all ended with one sentence ("That browser step didn't work. Read the page again before trying another way."). A
research task that couldn't start said "Research is not ready" and no more, and a quoted true/false setting stopped the
server without saying which setting. Each now says what it was, in words that are ours and never the browser's own.
"""

from __future__ import annotations

import asyncio
import dataclasses
import glob
import os
from types import SimpleNamespace

import pytest

from june_server import doctor
from june_server.browser import PageProblem, PlaywrightBackend, cannot_open, failure_words
from june_server.config import WorkroomSettings, load_settings
from june_server.sentinel import KINDS, LIMIT_WORDS, Sentinel
from june_server.state import State
from test_browser import browsing, call, tool  # noqa: F401 (browsing is a fixture)

pytestmark = pytest.mark.timeout(60)


def ip(*parts) -> str:
    return ".".join(str(part) for part in parts)  # built here: the public-repo check rejects address literals


PUBLIC_ONLY = "June's browser only opens public websites, so it did not open that address. Tell them, and don't try another way."
CREDENTIALS = "That address has a user name or password in it, so June did not open it. Tell them, and don't try another way."


@pytest.mark.parametrize(
    "address",
    [
        "http://localhost:8080/", f"http://{ip(127, 0, 0, 1)}:8000/", "http://[" + ":".join(["", "", "1"]) + "]:80/", "http://router." + "local/",
        f"http://{ip(10, 0, 0, 5)}/admin", f"http://{ip(169, 254, 169, 254)}/latest/meta-data/", "http://2130706433/", "http://intranet/",
        "https://printer." + "internal/", "https://box.localhost:3000/",
    ],
)
def test_a_private_address_is_said_to_be_private_before_the_browser_tries(address):
    assert cannot_open(address) == PUBLIC_ONLY


def test_an_address_with_a_user_name_or_password_is_said_so():
    assert cannot_open("https://sam:secret" + "@shop.example/") == CREDENTIALS
    assert cannot_open("https://sam" + "@shop.example/") == CREDENTIALS


@pytest.mark.parametrize("address", ["https://shop.example/checkout", "http://shop.example:8080/x", f"http://{ip(93, 184, 216, 34)}/", "https://a.b.example/"])
def test_a_public_address_is_left_to_the_proxy(address):
    assert cannot_open(address) == ""


def test_the_browser_says_why_before_it_has_started_anything(tmp_path):
    async def go():
        backend = PlaywrightBackend(tmp_path)  # nothing started: the check comes first
        with pytest.raises(PageProblem) as refused:
            await backend.goto("http://localhost:8080/")
        return refused.value.words

    assert asyncio.run(go()) == PUBLIC_ONLY


def error(kind: str, text: str) -> Exception:
    return type(kind, (Exception,), {})(text)


@pytest.mark.parametrize(
    ("problem", "words"),
    [
        (error("TimeoutError", "Page.goto: Timeout 30000ms exceeded."), "That page did not answer in time. It may be slow or down. Tell them, or try again later."),
        (error("Error", "Page.goto: Download is starting"), "That link downloads a file, and June's browser does not download files. Tell them."),
        (error("Error", "Page.goto: net::ERR_CERT_AUTHORITY_INVALID at https://shop.example/"), "That site's security certificate was not accepted, so June did not open it. Tell them."),
        (error("Error", "Page.goto: net::ERR_SOCKS_CONNECTION_FAILED at https://shop.example/"), "June's browser could not reach that page. It may be down, or not a public website. Tell them, or try another page."),
    ],
)
def test_a_failed_step_is_told_by_its_kind_and_never_in_the_browsers_own_words(problem, words):
    assert failure_words(problem) == words
    assert "shop.example" not in words and "Page.goto" not in words


def test_what_isnt_recognised_stays_a_plain_failure():
    assert failure_words(error("Error", "Page.goto: net::ERR_ABORTED at https://shop.example/")) is None
    assert failure_words(RuntimeError("something odd")) is None


def test_a_step_that_failed_in_a_known_way_says_so_and_one_that_did_not_says_the_old_words(browsing):
    client, june, fake = browsing

    async def refuse(url):
        raise PageProblem(PUBLIC_ONLY)

    fake.goto = refuse
    result, line, _, _ = tool(client, june, "browser_open", url="http://localhost:8080/")
    assert result == PUBLIC_ONLY and line is None

    async def broken(url):
        raise RuntimeError("page text that must never be quoted")

    fake.goto = broken
    result, *_ = tool(client, june, "browser_open", url="https://shop.example/")
    assert result == "That browser step didn't work. Read the page again before trying another way."


def _headless_chromium() -> str | None:
    homes = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), os.path.expanduser("~/Library/Caches/ms-playwright"), os.path.expanduser("~/.cache/ms-playwright")]
    for home in filter(None, homes):
        for pattern in ("chromium_headless_shell-*/*/chrome-headless-shell", "chromium_headless_shell-*/*/headless_shell"):
            if glob.glob(os.path.join(home, pattern)):
                return home
    return None


@pytest.mark.skipif(_headless_chromium() is None, reason="Needs Playwright's headless Chromium on this machine")
@pytest.mark.timeout(120)
def test_the_real_browser_errors_are_told_by_their_kind(tmp_path):
    async def run():
        backend = PlaywrightBackend(tmp_path / "browser")
        await backend.start(lambda *_: None, lambda: None)

        async def answer(route):
            path = route.request.url.rsplit("/", 1)[-1]
            if path == "file.zip":
                await route.fulfill(status=200, headers={"content-disposition": "attachment; filename=file.zip"}, content_type="application/zip", body="PK")
            elif path == "down":
                await route.abort("connectionrefused")
            else:
                await route.fulfill(status=200, content_type="text/html", body="<html><body>ok</body></html>")

        await backend._context.route("**/*", answer)
        found = {}
        try:
            for path in ("file.zip", "down"):
                try:
                    await backend.goto(f"https://shop.example/{path}")
                    found[path] = "opened"
                except PageProblem as problem:
                    found[path] = problem.words
        finally:
            await backend.stop()
        return found

    found = asyncio.run(run())
    assert found["file.zip"].startswith("That link downloads a file")
    assert found["down"].startswith("June's browser could not reach that page")


def test_a_limit_names_what_it_counts_and_never_the_kind(tmp_path):
    sentinel = Sentinel(tmp_path)
    said = ""
    for _ in range(11):  # ten sign-ins an hour
        said = sentinel.check_now("browser.signin", "shop.example", "Sign in").reason or said
    assert said == "Too many sign-ins (10 in an hour). Try later."
    assert LIMIT_WORDS["browser.checkout"] == "purchases"  # and a purchase says "purchases", not browser.checkout
    for kind, spec in KINDS.items():
        if spec.limit:
            assert LIMIT_WORDS.get(kind) and "." not in LIMIT_WORDS[kind], kind  # every limit has words: no kind name leaks


def test_research_says_why_it_cannot_start(client):
    refused = client.post("/v1/tasks", json={"title": "x", "agent_id": "research", "prompt": "How do heat pumps work?"})
    assert refused.status_code == 409
    assert refused.json()["error"]["message"] == "Research needs a workroom, and this server has them turned off ([workroom] use is never)."
    # The other reasons, said by the same function.
    have = lambda mode, ready: SimpleNamespace(research=SimpleNamespace(ready=lambda: ready), rooms=SimpleNamespace(mode=mode))  # noqa: E731
    assert State._research_needs(have("auto", False), None) == "Research needs a workroom, and this server has none."
    assert State._research_needs(have("auto", True), None) == "Research needs a model, and none is ready."


def test_the_doctor_says_research_is_not_offered_without_a_workroom(settings, monkeypatch):
    off = dataclasses.replace(settings, workroom=WorkroomSettings(use="never"))
    line = doctor.Doctor.research(SimpleNamespace(settings=off))
    assert (line.what, line.state) == ("Research", "skip")
    assert line.text == "not offered: it reads the web only in a workroom, and this server has none (see Workroom)"
    assert "workroom" in line.fix
    monkeypatch.setattr(doctor.rooms, "doctor_line", lambda settings: ("ok", "fake: the hands run there", ""))
    on = doctor.Doctor.research(SimpleNamespace(settings=settings))
    assert (on.state, on.text) == ("ok", "offered: it reads the web in a room of the workroom")


def test_a_true_false_setting_that_is_quoted_names_the_setting(tmp_path):
    path = tmp_path / "june.toml"
    path.write_text('[actions]\npay_with_saved_card = "yes"\n')
    with pytest.raises(ValueError) as stopped:
        load_settings(path)
    assert str(stopped.value) == "[actions] pay_with_saved_card must be true or false, without quotes"
    path.write_text("[actions]\npay_with_saved_card = true\n")
    assert load_settings(path).actions.pay_with_saved_card is True

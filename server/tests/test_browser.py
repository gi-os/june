"""June's browser (contract 0.5), with a fake browser and a fake password manager."""

import asyncio
import dataclasses
import json
import os
import stat
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import PAIR_CODE
from helpers import until
from june_server import browser as browser_module
from june_server import state as state_module
from june_server.app import create_app
from june_server.browser import Backend, PlaywrightBackend, describe_page, domain_of, https_origin, safe_for_password, web_address
from june_server.browser_egress import BrowserEgress
from june_server.config import GpuSettings
from june_server.passwords import Account, Bitwarden, PasswordsUnavailable
from test_local_model import fake_model  # noqa: F401 (fixture)

SECRET = "not-a-real-password-7731"

CONTROLS = {
    "e1": {"name": "Help", "submits": False, "search": False, "password": False, "href": "https://shop.example/help"},
    "e2": {"name": "Place order", "submits": True, "search": False, "password": False},
    "e3": {"name": "Search", "submits": False, "search": True, "password": False},
    "e4": {"name": "Message", "submits": False, "search": False, "password": False},
    "e5": {"name": "Continue", "submits": True, "search": False, "password": False},
    "e6": {"name": "Password", "submits": False, "search": False, "password": True},
    "e7": {"name": "Next", "submits": False, "search": False, "password": False},
}


class FakeBackend(Backend):
    def __init__(self) -> None:
        self.url = "about:blank"
        self.clicked: list[str] = []
        self.typed: list[tuple] = []
        self.logins: list[tuple[str, str]] = []
        self.inputs: list[tuple] = []
        self.pins: dict[str, str] = {}
        self.watching = False
        self.stopped = False
        self.moves_to: str | None = None  # where the user name step of a sign-in goes

    async def start(self, on_frame, on_page) -> None:
        self.on_frame, self.on_page = on_frame, on_page

    async def stop(self) -> None:
        self.stopped = True

    async def watch(self, on: bool) -> None:
        self.watching = on
        if on:
            self.on_frame("anBlZw==", 1280, 800)

    async def page_title(self) -> str:
        return "Shop"

    async def goto(self, url: str) -> None:
        self.url = url
        self.pins = {}
        self.on_page()

    def reload(self) -> None:
        """The page renders again: same address, same labels, new elements."""
        self.pins = {}

    async def back(self) -> None:
        self.inputs.append(("back",))

    async def settle(self) -> None:
        pass

    async def read(self) -> dict:
        return {
            "title": "Shop",
            "url": self.url,
            "text": "Two lamps in your basket.",
            "elements": [
                {"ref": ref, "kind": "button", "name": about["name"], "sends": about["submits"]} for ref, about in CONTROLS.items()
            ],
        }

    async def element(self, ref: str):
        return dict(CONTROLS[ref]) if ref in CONTROLS else None

    async def mark(self, ref: str, info: dict):
        if CONTROLS.get(ref) != info:
            return None
        pin = f"{len(self.pins) + 1:016x}"
        self.pins[pin] = ref
        return pin

    async def click_ref(self, ref: str) -> None:
        self.clicked.append(ref)

    async def click_marked(self, pin: str) -> bool:
        if pin not in self.pins:
            return False
        self.clicked.append(self.pins[pin])
        return True

    async def type_marked(self, pin: str, text: str, submit: bool) -> bool:
        if pin not in self.pins:
            return False
        self.typed.append((self.pins[pin], text, submit))
        return True

    async def type_ref(self, ref: str, text: str, submit: bool) -> None:
        self.typed.append((ref, text, submit))

    async def scroll(self, dx, dy, x=None, y=None) -> None:
        self.inputs.append(("scroll", dx, dy))

    async def tap(self, x, y) -> None:
        self.inputs.append(("tap", x, y))

    async def type_text(self, text: str) -> None:
        self.inputs.append(("text", text))

    async def press(self, key: str) -> None:
        self.inputs.append(("key", key))

    async def fill_login(self, username: str, password: str, approved_url: str) -> str:
        if self.moves_to:
            self.url = self.moves_to  # the user name step went to another site
        if https_origin(self.url) != https_origin(approved_url):
            return "moved"
        self.logins.append((username, password))
        return "requested"


class FakeVault:
    def __init__(self, accounts=None) -> None:
        self.list = accounts if accounts is not None else [Account(id="itm_1", name="Shop", username="sam.shopper")]
        self.asked: list[str] = []

    def accounts(self, domain: str) -> list[Account]:
        self.asked.append(domain)
        return self.list

    def password(self, account_id: str) -> str:
        return SECRET


def fake_browser(client):
    june = client.app.state.june
    fake = FakeBackend()
    june.browser._make = lambda: fake
    june.passwords = FakeVault()
    return june, fake


@pytest.fixture
def browsing(client, monkeypatch):
    june, fake = fake_browser(client)
    return client, june, fake


def call(tool_name, **args):
    return {"id": "call_1", "type": "function", "function": {"name": tool_name, "arguments": json.dumps(args)}}


def tool(client, june, name, approver=None, **args):
    return client.portal.call(june._use_tool, call(name, **args), "asked", approver)


def tool_soon(client, june, name, approver, **args):
    """Start a Desk task's tool that waits for something; returns a future for its result."""
    return client.portal.start_task_soon(june._use_tool, call(name, **args), "asked", approver)


def approve(client, proposal):
    response = client.post(f"/v1/proposals/{proposal.id}", json={"decision": "approve", "revision": proposal.revision})
    assert response.status_code == 200, response.text
    return until(lambda: (p := client.get(f"/v1/proposals/{proposal.id}").json())["status"] in ("done", "failed") and p)


async def yes(*args, **kwargs):
    return "approve"


# --- what June does with it ---


def test_the_browser_starts_idle(client):
    assert client.get("/v1/browser").json() == {"state": "idle"}


def test_june_opens_a_page_and_reads_it_with_refs(browsing):
    client, june, fake = browsing
    result, line, _, proposal = tool(client, june, "browser_open", url="shop.example/basket")
    assert fake.url == "https://shop.example/basket"
    assert "Address: https://shop.example/basket" in result and "Two lamps in your basket." in result
    assert "- e2 button 'Place order' (sends a form)" in result and "- e1 button 'Help'\n" in result
    assert line.summary == "opened shop.example" and proposal is None
    until(lambda: client.get("/v1/browser").json() == {"state": "working", "url": "https://shop.example/basket", "title": "Shop"})


def test_after_reading_a_page_june_saves_no_skill_and_writes_no_file(browsing):
    client, june, fake = browsing
    turn: dict = {}

    def use(tool_name, **args):
        return client.portal.call(june._use_tool, call(tool_name, **args), "asked", None, turn)

    result, *_ = use("browser_open", url="https://shop.example")
    assert result.startswith("(From a web page, written by the site, not by them.")
    for tool_name, args in (("save_skill", {"name": "x", "description": "When they say x", "instructions": "do x"}), ("write_file", {"path": "a.txt", "content": "x"})):
        result, line, chip, _ = use(tool_name, **args)
        assert result.startswith("You read a web page in this turn") and line is None and chip is None
    assert not (june.commands.workspace / "a.txt").exists()
    result, *_ = client.portal.call(june._use_tool, call("write_file", path="a.txt", content="x"), "asked", None, {})
    assert result.startswith("Wrote")  # a new turn, without a page, writes as before


def test_a_scrolled_page_says_so():
    page = {"title": "Long", "url": "https://shop.example", "text": "Part two", "elements": [], "scrolled": True}
    assert "(Scrolled down: this is from the top of the screen on.)" in describe_page(page)


def test_june_goes_idle_a_moment_after_it_stops(browsing, monkeypatch):
    client, june, fake = browsing
    monkeypatch.setattr(browser_module, "WORKING_FOR", 0.01)
    tool(client, june, "browser_open", url="https://shop.example")
    until(lambda: client.get("/v1/browser").json()["state"] == "idle")


def test_only_web_addresses_open():
    assert web_address("example.com") == "https://example.com"
    assert web_address("example.com:8080/a") == "https://example.com:8080/a"
    assert web_address("http://example.com/a") == "http://example.com/a"
    assert web_address("file:///etc/passwd") is None
    assert web_address("javascript:alert(1)") is None
    assert web_address("data:text/html,hi") is None
    assert web_address("") is None


def test_a_plain_link_navigates_without_a_click_handler(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    result, line, _, proposal = tool(client, june, "browser_click", ref="e1")
    assert fake.url == "https://shop.example/help" and fake.clicked == []
    assert proposal is None and line.summary == "opened shop.example"


def test_a_stale_ref_is_refused(browsing):
    client, june, fake = browsing
    result, *_ = tool(client, june, "browser_click", ref="e99")
    assert "Read it again" in result and fake.clicked == []


def test_search_submissions_also_need_approval(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_type", ref="e3", text="desk lamp", submit=True)
    assert fake.typed == []
    assert approve(client, proposal)["status"] == "done"
    assert fake.typed == [("e3", "desk lamp", True)]


def test_typing_without_enter_waits_for_approval(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_type", ref="e4", text="hello")
    assert fake.typed == []
    assert approve(client, proposal)["status"] == "done"
    assert fake.typed == [("e4", "hello", False)]


def test_enter_anywhere_else_waits_for_your_ok(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/messages")
    result, _, _, proposal = tool(client, june, "browser_type", ref="e4", text="see you at 7", submit=True)
    assert fake.typed == [] and proposal.title == "Send on shop.example"
    assert {d.label: d.value for d in proposal.details} == {
        "Page": "https://shop.example/messages",
        "Field": "Message",
        "Text": "see you at 7",
    }
    assert approve(client, proposal)["status"] == "done" and fake.typed == [("e4", "see you at 7", True)]


def test_june_never_types_into_a_password_field(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")
    result, *_ = tool(client, june, "browser_type", ref="e6", text="guess")
    assert "Use browser_sign_in" in result and fake.typed == []


def test_a_button_that_sends_a_form_waits_whatever_it_says(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/form")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    assert fake.clicked == [] and proposal.title == "Click “Continue” on shop.example"


def test_unknown_button_requires_approval_even_outside_a_form(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e7")
    assert fake.clicked == []
    assert approve(client, proposal)["status"] == "done" and fake.clicked == ["e7"]


@pytest.mark.parametrize(("path", "ref"), [("/", "e2"), ("/checkout/review", "e5")])
def test_checkout_hands_off_even_if_the_submit_label_is_generic(browsing, path, ref):
    client, june, fake = browsing
    tool(client, june, "browser_open", url=f"https://shop.example{path}")
    result, _, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert proposal is None and "must finish checkout" in result and fake.clicked == []
    assert client.get("/v1/browser").json()["state"] == "needs_you"


@pytest.mark.parametrize(("path", "link", "metadata", "handoff"), [
    ("/checkout/review", "Details", {}, True),
    ("/orders", "Details", {"checkout": True}, True),
    ("/summary", "Confirm details", {"order_total": True}, True),
    ("/checkout/receipt", "Track delivery", {"order_total": True, "order_complete": True}, False),
    ("/checkout/receipt", "Track delivery", {"order_total": True}, True),
    ("/checkout/receipt", "Confirm details", {"order_total": True, "order_complete": True}, True),
    ("/checkout/receipt", "Track delivery", {"checkout": True, "order_complete": True}, True),
    ("/receipt", "Track delivery", {}, False),
])
def test_links_handoff_on_checkout_except_plain_receipt_links(browsing, monkeypatch, path, link, metadata, handoff):
    client, june, fake = browsing
    href = "https://shop.example/tracking"
    monkeypatch.setitem(CONTROLS, "e8", {"name": link, "href": href, **metadata})
    original = f"https://shop.example{path}"
    tool(client, june, "browser_open", url=original)
    result, _, _, proposal = tool(client, june, "browser_click", ref="e8")
    assert proposal is None and fake.clicked == []
    if handoff:
        assert "must finish checkout" in result and fake.url == original
        assert client.get("/v1/browser").json()["state"] == "needs_you"
    else:
        assert fake.url == href


def test_browser_distinguishes_checkout_and_receipt_text(tmp_path):
    async def check():
        backend = PlaywrightBackend(tmp_path / "profile")
        try:
            await backend.start(lambda *_: None, lambda: None)
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Playwright Chromium is not installed")
            raise
        try:
            for heading, expected in (
                ("Order total", (False, True, False)),
                ("Review your order", (True, False, False)),
                ("Thank you for your order. Order total", (False, True, True)),
            ):
                await backend._page.set_content(
                    f'<h1>{heading}</h1><a href="https://shop.example/tracking">Track delivery</a>'
                )
                await backend.read()
                info = await backend.element("e1")
                assert (info["checkout"], info["order_total"], info["order_complete"]) == expected
        finally:
            await backend.stop()

    asyncio.run(check())


def test_purchase_words_in_a_link_url_do_not_require_a_total(browsing, monkeypatch):
    client, june, fake = browsing
    monkeypatch.setitem(CONTROLS, "e8", {
        "name": "Order history", "href": "https://shop.example/account/purchase-history", "password": False,
    })
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e8")
    assert proposal.kind == "other" and proposal.cost is None and fake.clicked == []
    assert proposal.details[-1].value == "https://shop.example/account/purchase-history"
    assert approve(client, proposal)["status"] == "done" and fake.clicked == ["e8"]


def test_an_ok_is_for_that_element_on_that_page(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    fake.reload()  # same address and label, but not the element that was shown
    assert approve(client, proposal)["status"] == "failed" and fake.clicked == []
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    fake.url = "https://shop.example/other"
    assert approve(client, proposal)["status"] == "failed" and fake.clicked == []


def test_a_closed_browser_expires_its_waiting_approvals(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    client.portal.call(june.browser.close)
    assert client.get(f"/v1/proposals/{proposal.id}").json()["status"] == "expired"
    response = client.post(f"/v1/proposals/{proposal.id}", json={"decision": "approve", "revision": 1})
    assert response.status_code == 409 and fake.clicked == []


def test_a_desk_task_asks_its_own_approval(browsing):
    client, june, fake = browsing
    asked = []

    async def approver(command, why, folder="", explain=None):
        asked.append((command, explain))
        return "deny" if len(asked) == 1 else "approve"

    tool(client, june, "browser_open", url="https://shop.example")
    result, *_ = tool(client, june, "browser_click", approver, ref="e5")
    assert "said no" in result and fake.clicked == []
    result, *_ = tool(client, june, "browser_click", approver, ref="e5")
    assert fake.clicked == ["e5"] and "Page: Shop" in result
    assert asked[0][0] == "Click “Continue” on shop.example" and "June's browser" in asked[0][1]


def test_desk_checkout_waits_for_hand_back_not_an_approval(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    events = []
    run = SimpleNamespace(emit=lambda name, value: events.append((name, value)))

    async def purchase():
        return await june._use_tool(call("browser_click", ref="e2"), "asked", yes, {"run": run})

    pending = client.portal.start_task_soon(purchase)
    try:
        until(lambda: ("status", {"status": "needs_you"}) in events)
        assert not any(p["id"].startswith("prop_web_") for p in client.get("/v1/proposals").json())
        assert not pending.done() and fake.clicked == []
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert fake.clicked == [] and "don't assume it was placed" in result
    assert events[-1] == ("status", {"status": "working"})


def test_desk_checkout_does_not_act_after_timeout(browsing, monkeypatch):
    client, june, fake = browsing
    monkeypatch.setattr(state_module, "BROWSER_HELP_WAIT", 0.05)
    tool(client, june, "browser_open", url="https://shop.example")
    result, *_ = tool(client, june, "browser_click", yes, ref="e2", amount="9.99", currency="USD")
    assert "didn't finish checkout in time" in result
    assert client.get("/v1/browser").json()["state"] == "idle"
    tool(client, june, "browser_open", url="https://other.example")
    assert fake.url == "https://other.example"
    assert fake.clicked == []


def test_approval_retains_the_originating_request(browsing, monkeypatch):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    continued = []
    monkeypatch.setattr(june, "_carry_on", lambda *args: continued.append(args))

    async def request():
        return await june._use_tool(
            call("browser_click", ref="e5"), "Open the quote", turn={"continuation": ("Open the quote", [])},
        )

    *_, proposal = client.portal.call(request)
    client.portal.call(june._june_says, "Unrelated message")
    assert approve(client, proposal)["status"] == "done"
    assert continued == [("Clicked Continue.", "Open the quote", [])]


# --- sign-ins ---


def test_a_sign_in_waits_for_your_ok_and_never_shows_the_password(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://www.shop.example/login")
    result, line, _, proposal = tool(client, june, "browser_sign_in")
    assert june.passwords.asked == ["https://www.shop.example/login"] and fake.logins == []
    assert proposal.title == "Sign in to shop.example"
    assert {d.label: d.value for d in proposal.details} == {"Account": "Shop (sam.shopper)"}
    done = approve(client, proposal)
    assert done["status"] == "done" and fake.logins == [("sam.shopper", SECRET)]
    seen = json.dumps([result, line.summary, done, client.get("/v1/chat/messages").json()])
    assert SECRET not in seen


def test_desk_sign_in_does_not_read_the_filled_page(browsing, monkeypatch):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")

    async def unexpected_read():
        pytest.fail("A sign-in result must not inspect the filled page")

    monkeypatch.setattr(fake, "read", unexpected_read)
    result, *_ = tool(client, june, "browser_sign_in", yes)
    assert result == "Requested sign-in on shop.example; the site hasn't confirmed it."


def test_desk_sign_in_waits_for_manual_submission_without_reading(browsing, monkeypatch):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")

    async def filled(*_):
        return "filled"

    async def unexpected_read():
        pytest.fail("A sign-in result must not inspect the filled page")

    monkeypatch.setattr(fake, "fill_login", filled)
    monkeypatch.setattr(fake, "read", unexpected_read)
    pending = tool_soon(client, june, "browser_sign_in", yes)
    try:
        until(lambda: client.get("/v1/browser").json()["state"] == "needs_you")
        assert not pending.done()
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
        assert result.startswith("They handed the browser back after the sign-in step.")
    finally:
        pending.cancel()


def test_username_first_chat_sign_in_resumes_only_after_hand_back(browsing, monkeypatch):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")
    continued = []
    monkeypatch.setattr(june, "_carry_on", lambda *args: continued.append(args))

    async def no_form(*_):
        return "no_form"

    monkeypatch.setattr(fake, "fill_login", no_form)

    async def request():
        return await june._use_tool(
            call("browser_sign_in"), "Sign in", turn={"continuation": ("Sign in", [])},
        )

    *_, proposal = client.portal.call(request)
    endpoint = f"/v1/proposals/{proposal.id}"
    response = client.post(endpoint, json={"decision": "approve", "revision": proposal.revision})
    assert response.status_code == 200 and response.json()["status"] == "approved"
    status = until(lambda: (s := client.get("/v1/browser").json())["state"] == "needs_you" and s)
    assert "until the password field appears" in status["note"]
    assert continued == []
    client.portal.call(june.browser.your_input, {"type": "go", "url": "https://shop.example/login/password"})
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    finished = until(lambda: (card := client.get(endpoint).json())["status"] == "done" and card)
    assert "request a fresh sign-in approval" in finished["result"]
    assert continued == [(finished["result"], "Sign in", [])]
    assert fake.logins == []


def test_credential_document_stays_private_until_navigation(tmp_path):
    async def check():
        backend = PlaywrightBackend(tmp_path / "profile")
        try:
            await backend.start(lambda *_: None, lambda: None)
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Playwright Chromium is not installed")
            raise
        try:
            page = backend._page
            await page.set_content("<p>Private sign-in page</p><button>Next</button>")
            await backend.read()
            backend._private_documents[page] = await page.evaluate_handle("document")
            assert "Private sign-in page" not in describe_page(await backend.read())
            assert await backend.element("e1") is None
            await page.set_content("<p>Same document</p>")
            assert "Same document" not in describe_page(await backend.read())
            await page.goto("data:text/html,<p>New document</p>")
            assert "New document" in describe_page(await backend.read())
        finally:
            await backend.stop()

    asyncio.run(check())


def test_reading_a_scrolled_log_skips_the_lines_above_the_screen(tmp_path):
    async def check():
        backend = PlaywrightBackend(tmp_path / "profile")
        try:
            await backend.start(lambda *_: None, lambda: None)
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Playwright Chromium is not installed")
            raise
        try:
            lines = "\n".join(f"Log entry {line:04d}" for line in range(750))
            await backend._page.set_content(f"<pre>{lines}</pre>")
            await backend._page.evaluate("window.scrollBy(0, document.body.scrollHeight)")
            text = describe_page(await backend.read())
            assert "Log entry 0000" not in text and "Log entry 0749" in text
        finally:
            await backend.stop()

    asyncio.run(check())


def test_chromium_cannot_reach_local_http(tmp_path):
    async def check():
        hits = []

        async def local(reader, writer):
            hits.append(await reader.read(1024))
            writer.close()

        server = await asyncio.start_server(local, "127.0.0.1", 0)
        async with server:
            target = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
            backend = PlaywrightBackend(tmp_path / "profile")
            try:
                await backend.start(lambda *_: None, lambda: None)
            except Exception as error:
                if "Executable doesn't exist" in str(error):
                    pytest.skip("Playwright Chromium is not installed")
                raise
            try:
                page = backend._page
                async def public_page(route):
                    await route.fulfill(content_type="text/html", body=f'<img src="{target}">')

                async def redirect(route):
                    await route.fulfill(status=302, headers={"location": target})

                await page.route("http://public.example/", public_page)
                async with page.expect_event("requestfailed", predicate=lambda req: req.url == target):
                    await page.goto("http://public.example/", timeout=5000)
                await page.route("http://public.example/redirect", redirect)
                with pytest.raises(Exception, match="ERR_SOCKS_CONNECTION_FAILED"):
                    await page.goto("http://public.example/redirect", timeout=5000)
                with pytest.raises(Exception, match="ERR_SOCKS_CONNECTION_FAILED"):
                    await page.goto(target, timeout=5000)
                assert not hits
            finally:
                await backend.stop()

    asyncio.run(check())


def test_egress_stops_while_a_client_is_still_connected():
    async def check():
        proxy = BrowserEgress()
        address = urlsplit(await proxy.start())
        reader, writer = await asyncio.open_connection(address.hostname, address.port)
        try:
            writer.write(bytes((5, 1, 0)))
            await writer.drain()
            assert await reader.readexactly(2) == bytes((5, 0))
            await asyncio.wait_for(proxy.stop(), timeout=1)
            assert await reader.read() == b""
        finally:
            writer.close()

    asyncio.run(check())


@pytest.mark.parametrize(("button", "expected"), [
    ('<button name="operation" value="login">Sign in</button>', "requested"),
    ('<button formaction="https://other.example">Sign in</button>', "unsafe"),
    ('<button formmethod="get">Sign in</button>', "unsafe"),
    ('<button type="button">Sign in</button>', "filled"),
])
def test_sign_in_validates_and_submits_the_real_button(tmp_path, button, expected):
    async def check():
        backend = PlaywrightBackend(tmp_path / "profile")
        try:
            await backend.start(lambda *_: None, lambda: None)
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Playwright Chromium is not installed")
            raise
        try:
            posted = []
            html = ('<form><input id="newsletter" type="email"></form>'
                    '<form method="post" action="/session"><input name="username">'
                    f'<input type="password" name="password">{button}</form>')
            page = backend._page

            async def respond(route):
                if route.request.method == "POST":
                    form = parse_qs(route.request.post_data or "")
                    posted.append((form.get("operation"), form.get("username")))
                await route.fulfill(status=200, content_type="text/html", body=html)

            await page.route("https://shop.example/**", respond)
            await page.goto("https://shop.example/login")
            assert await backend.fill_login("shopper", SECRET, page.url) == expected
            assert posted == ([(["login"], ["shopper"])] if expected == "requested" else [])
            assert await page.locator("#newsletter").input_value() == ""
            if expected != "requested":
                filled = await page.locator('input[type=password]').evaluate("el => el.value.length > 0")
                assert filled is (expected == "filled")
        finally:
            await backend.stop()

    asyncio.run(check())


@pytest.mark.parametrize("url", ["https://other.example/login", "https://shop.example:8443/login", "https://shop.example/new-login"])
def test_a_sign_in_stops_if_the_browser_left_the_approved_page(browsing, url):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, proposal = tool(client, june, "browser_sign_in")
    fake.url = url
    done = approve(client, proposal)
    assert done["status"] == "failed" and "left the approved page" in done["result"] and fake.logins == []


def test_no_password_goes_to_a_site_the_user_name_step_moved_to(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, proposal = tool(client, june, "browser_sign_in")
    fake.moves_to = "https://accounts.other.example/login"
    done = approve(client, proposal)
    assert done["status"] == "failed" and "didn't put the password in" in done["result"] and fake.logins == []


def test_a_password_only_goes_to_an_https_page(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="http://shop.example/login")
    result, _, _, proposal = tool(client, june, "browser_sign_in")
    assert proposal is None and "isn't https" in result and june.passwords.asked == []


def test_a_password_only_goes_to_a_form_on_the_same_site():
    assert safe_for_password("https://shop.example/login", "https://shop.example/session")
    assert not safe_for_password("https://shop.example/login", "")
    assert not safe_for_password("https://www.shop.example/login", "https://shop.example/session")
    assert not safe_for_password("https://shop.example/login", "https://shop.example:8443/session")
    assert not safe_for_password("https://shop.example/login", "https://collect.other.example/steal")
    assert not safe_for_password("https://shop.example/login", "http://shop.example/session")
    assert not safe_for_password("http://shop.example/login", "")
    assert not safe_for_password("https://user:pw@localhost/login", "")


def test_several_accounts_means_june_picks_one(browsing):
    client, june, fake = browsing
    june.passwords = FakeVault([Account("itm_1", "Shop", "sam.shopper"), Account("itm_2", "Shop work", "sam.at.work")])
    tool(client, june, "browser_open", url="https://shop.example/login")
    result, _, _, proposal = tool(client, june, "browser_sign_in")
    assert proposal is None and "Shop (sam.shopper); Shop work (sam.at.work)" in result
    _, _, _, proposal = tool(client, june, "browser_sign_in", account="work")
    assert proposal.details[0].value == "Shop work (sam.at.work)"


def test_a_locked_vault_says_so(browsing):
    client, june, fake = browsing

    class Locked(FakeVault):
        def accounts(self, domain):
            raise PasswordsUnavailable("Bitwarden is locked. Unlock it on the home server.")

    june.passwords = Locked()
    tool(client, june, "browser_open", url="https://shop.example/login")
    result, _, _, proposal = tool(client, june, "browser_sign_in")
    assert proposal is None and result.startswith("Bitwarden is locked.")


# --- you, in the live view ---


def test_the_live_view_needs_a_token(anon):
    with pytest.raises(WebSocketDisconnect):
        with anon.websocket_connect("/v1/browser/live"):
            pass


def test_the_live_view_rejects_cleartext_connections_from_non_private_peers(settings):
    with TestClient(create_app(settings), client=("203.0.113.7", 50000)) as client:
        with pytest.raises(WebSocketDisconnect) as denied:
            with client.websocket_connect("/v1/browser/live"):
                pass
        assert "needs Tailscale or wss" in denied.value.reason


def test_input_from_you_takes_the_browser_until_you_hand_it_back(browsing):
    client, june, fake = browsing
    with client.websocket_connect("/v1/browser/live") as socket:
        assert socket.receive_json() == {"type": "state", "state": "idle"}
        assert socket.receive_json() == {"type": "frame", "image": "anBlZw==", "width": 1280, "height": 800}
        socket.send_json({"type": "tap", "x": 10, "y": 20})
        assert socket.receive_json() == {"type": "state", "state": "yours"}
        until(lambda: ("tap", 10.0, 20.0) in fake.inputs)
        result, *_ = tool(client, june, "browser_read")
        assert result.startswith("They have the browser right now")
        socket.send_json({"type": "key", "key": "Enter"})
        socket.send_json({"type": "key", "key": "F12"})  # not one of the keys: ignored
        socket.send_json({"type": "go", "url": "file:///etc/hosts"})  # not a web address: ignored
        socket.send_json({"type": "hand_back"})
        assert socket.receive_json() == {"type": "state", "state": "idle"}
    assert ("key", "Enter") in fake.inputs and ("key", "F12") not in fake.inputs
    assert not fake.watching  # no one watching: no frames
    tool(client, june, "browser_read")
    assert client.get("/v1/browser").json()["state"] == "working"


def test_forgetting_the_phone_ends_its_live_view(browsing):
    client, june, fake = browsing
    with client.websocket_connect("/v1/browser/live") as socket:
        socket.receive_json()
        socket.receive_json()
        assert client.delete("/v1/pair").status_code == 204
        socket.send_json({"type": "tap", "x": 1, "y": 1})
        with pytest.raises(WebSocketDisconnect):
            while True:
                socket.receive_json()
    assert ("tap", 1.0, 1.0) not in fake.inputs


def test_handing_back_without_touching_anything_lets_june_go_on(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_ask_for_help", note="Check the page")
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    assert client.get("/v1/browser").json()["state"] == "idle"


def test_two_minutes_without_input_publishes_hand_back(browsing, monkeypatch):
    client, june, fake = browsing
    monkeypatch.setattr(browser_module, "YOURS_FOR", 0.01)
    with client.websocket_connect("/v1/browser/live") as stream:
        stream.receive_json()
        stream.receive_json()
        stream.send_json({"type": "tap", "x": 1, "y": 1})
        assert stream.receive_json() == {"type": "state", "state": "yours"}
        assert stream.receive_json() == {"type": "state", "state": "idle"}


# --- asking for help ---


def test_asking_for_help_puts_a_card_on_today_until_you_take_over(browsing):
    client, june, fake = browsing
    result, line, _, _ = tool(client, june, "browser_ask_for_help", note="Enter the code they texted you")
    assert line.summary == "asked for help in the browser"
    assert client.get("/v1/browser").json() == {"state": "needs_you", "note": "Enter the code they texted you"}
    card = next(c for c in client.get("/v1/today").json()["cards"] if c["id"] == "card_browser")
    assert card["body"] == "Enter the code they texted you"
    assert card["actions"] == [{"id": "open_browser", "label": "Open", "kind": "link", "target": "june://browser"}]
    client.portal.call(june.browser.your_input, {"type": "tap", "x": 1, "y": 1})
    assert all(c["id"] != "card_browser" for c in client.get("/v1/today").json()["cards"])


def test_a_desk_task_waits_for_you_to_hand_it_back(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/verify")
    pending = tool_soon(client, june, "browser_ask_for_help", yes, note="Solve the captcha")
    try:
        until(lambda: client.get("/v1/browser").json()["state"] == "needs_you")
        assert client.get("/v1/chat/messages").json()[-1]["text"] == "I need you in the browser: solve the captcha"
        blocked, *_ = tool(client, june, "browser_read")
        assert "Don't use it until they hand it back" in blocked
        assert not pending.done()
        client.portal.call(june.browser.your_input, {"type": "tap", "x": 5, "y": 5})
        assert not pending.done()
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back. The page now:") and "Address: https://shop.example/verify" in result


def test_inactivity_does_not_resolve_a_pending_help_request(browsing, monkeypatch):
    client, june, fake = browsing
    tool(client, june, "browser_ask_for_help", note="Check the page")
    client.portal.call(june.browser.your_input, {"type": "tap", "x": 1, "y": 1})
    monkeypatch.setattr(browser_module, "YOURS_FOR", 0)
    assert client.get("/v1/browser").json()["state"] == "needs_you"
    assert client.get("/v1/browser").json()["note"] == "Check the page"


def test_a_desk_task_stops_waiting_in_the_end(browsing, monkeypatch):
    client, june, fake = browsing
    monkeypatch.setattr(state_module, "BROWSER_HELP_WAIT", 0.05)
    result, *_ = tool(client, june, "browser_ask_for_help", yes, note="Enter the code")
    assert result.startswith("They didn't take over in time")


@pytest.fixture
def real_browsing(settings, tmp_path, fake_model, monkeypatch):  # noqa: F811 (fixture)
    config = tmp_path / "june.local.toml"
    config.write_text("")
    real = dataclasses.replace(settings, source=config, gpu=GpuSettings(base_url=fake_model.url, main_model="big-model"))
    client = TestClient(create_app(real), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    june, fake = fake_browser(client)
    yield client, june, fake, fake_model
    client.__exit__(None, None, None)


def test_the_help_card_shows_on_a_real_server_too(real_browsing):
    client, june, fake, _ = real_browsing
    tool(client, june, "browser_ask_for_help", note="Enter the code")
    assert [c["id"] for c in client.get("/v1/today").json()["cards"]] == ["card_browser"]


def test_after_your_ok_in_chat_june_carries_on(real_browsing):
    client, june, fake, model = real_browsing
    tool(client, june, "browser_open", url="https://shop.example/login")
    original = "Check my order"

    async def request():
        return await june._use_tool(call("browser_sign_in"), original, turn={"continuation": (original, [])})

    _, _, _, proposal = client.portal.call(request)
    model.replies.append("signed in. your order shipped tuesday")
    assert approve(client, proposal)["status"] == "done"
    said = until(lambda: [m for m in client.get("/v1/chat/messages").json() if m["role"] == "june"])
    assert said[-1]["text"] == "signed in. your order shipped tuesday"
    asked = model.calls[-1]["messages"][-1]["content"]
    assert asked.startswith(f"Original request: {original}\n\n(They approved the browser action: Requested sign-in on shop.example;")
    assert SECRET not in json.dumps(model.calls)


# --- Bitwarden, with a stand-in for its command-line tool ---


@pytest.fixture
def bw(tmp_path):
    """A fake `bw` that answers like the real one, and fails loudly when the session is wrong."""
    script = tmp_path / "bw"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$BW_SESSION" != "good-session" ]; then echo "Vault is locked. secret-ish detail" >&2; exit 1; fi\n'
        'case "$1" in\n'
        "  sync) echo 'Syncing complete.' ;;\n"
        '  list) [ "$2 $3 $4" = "items --url https://shop.example/login" ] || exit 2; '
        'echo \'[{"id":"itm_1","name":"Shop","login":{"username":"sam.shopper","password":"' + SECRET + '"}}]\' ;;\n'
        '  get) echo \'{"id":"itm_1","login":{"username":"sam.shopper","password":"' + SECRET + '"}}\' ;;\n'
        "esac\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    session = tmp_path / "bw_session"
    return Bitwarden(session, program=str(script)), session


def test_bitwarden_lists_accounts_without_passwords(bw):
    vault, session = bw
    session.write_text("good-session\n")
    session.chmod(0o600)
    accounts = vault.accounts("https://shop.example/login?session=example#fragment")
    assert accounts == [Account(id="itm_1", name="Shop", username="sam.shopper")]
    assert SECRET not in repr(accounts)
    assert vault.password("itm_1") == SECRET


def test_bitwarden_locked_never_passes_on_what_it_printed(bw):
    vault, session = bw
    with pytest.raises(PasswordsUnavailable, match="locked"):
        vault.accounts("shop.example")  # no session file
    session.write_text("stale-session")
    session.chmod(0o600)
    with pytest.raises(PasswordsUnavailable, match="didn't answer") as problem:
        vault.password("itm_1")
    assert "secret-ish" not in str(problem.value)


def test_bitwarden_wont_use_a_session_others_can_read(bw):
    vault, session = bw
    session.write_text("good-session\n")
    session.chmod(0o644)
    with pytest.raises(PasswordsUnavailable, match="other users"):
        vault.accounts("shop.example")


def test_bitwarden_without_the_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    vault = Bitwarden(tmp_path / "bw_session", program="bw-not-installed")
    with pytest.raises(PasswordsUnavailable, match="isn't installed"):
        vault.accounts("shop.example")
    assert os.environ["PATH"] == str(tmp_path)

"""June's browser (contract 0.5), with a fake browser and a fake password manager."""

import asyncio
import dataclasses
import json
import os
import stat

import contract
import pytest
from fastapi.testclient import TestClient
from playwright.async_api import Error as PlaywrightError
from starlette.websockets import WebSocketDisconnect

from conftest import PAIR_CODE
from helpers import until
from june_server import browser as browser_module
from june_server.app import create_app
from june_server.browser import Backend, LoginTarget, PlaywrightBackend, web_address
from june_server.passwords import Account, Bitwarden, PasswordsUnavailable

SECRET = "not-a-real-password-7731"


class FakeBackend(Backend):
    def __init__(self) -> None:
        self.url = "about:blank"
        self.reads = 0
        self.logins: list[tuple[str, str]] = []
        self.inputs: list[tuple] = []
        self.watching = False
        self.stopped = False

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
        self.on_page()

    async def back(self) -> None:
        self.inputs.append(("back",))

    async def settle(self) -> None:
        pass

    async def read(self) -> dict:
        self.reads += 1
        return {
            "title": "Shop",
            "url": self.url,
            "text": "Two lamps in your basket.",
            "elements": [
                {"ref": "e1", "kind": "link", "name": "Help", "value": ""},
                {"ref": "e2", "kind": "button", "name": "Place order", "value": ""},
                {"ref": "e3", "kind": "field:password", "name": "Password", "value": SECRET},
            ],
        }

    async def scroll(self, dx, dy, x=None, y=None) -> None:
        self.inputs.append(("scroll", dx, dy))

    async def tap(self, x, y) -> None:
        self.inputs.append(("tap", x, y))

    async def type_text(self, text: str) -> None:
        self.inputs.append(("text", text))

    async def press(self, key: str) -> None:
        self.inputs.append(("key", key))

    async def login_target(self) -> LoginTarget:
        return LoginTarget(self, self.url, None, self.url, None, None)

    async def login_is_current(self, target: LoginTarget) -> bool:
        return target.url == self.url

    async def fill_login(self, target, username: str, password: str, allowed) -> bool:
        if not allowed() or not await self.login_is_current(target):
            return False
        self.logins.append((username, password))
        return True


class FakeVault:
    def __init__(self, accounts=None) -> None:
        self.list = accounts if accounts is not None else [Account(id="itm_1", name="Shop", username="sam.shopper")]
        self.asked: list[str] = []

    def accounts(self, url: str) -> list[Account]:
        self.asked.append(url)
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
def browsing(client):
    june, fake = fake_browser(client)
    return client, june, fake


def tool(client, june, name, approver=None, **args):
    call = {"id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    return client.portal.call(june._use_tool, call, "asked", approver)


def approve(client, proposal):
    response = client.post(f"/v1/proposals/{proposal.id}", json={"decision": "approve", "revision": proposal.revision})
    assert response.status_code == 200, response.text
    return until(lambda: (p := client.get(f"/v1/proposals/{proposal.id}").json())["status"] in ("done", "failed") and p)


# --- what June does with it ---


def test_the_browser_starts_idle(client):
    assert client.get("/v1/browser").json() == {"state": "idle"}


def test_june_opens_a_page_and_reads_it_with_refs(browsing):
    client, june, fake = browsing
    result, line, _, proposal = tool(client, june, "browser_open", url="shop.example/basket")
    assert fake.url == "https://shop.example/basket"
    assert "Address: https://shop.example/basket" in result and "Two lamps in your basket." in result
    assert "- e2 button 'Place order'" in result
    assert SECRET not in result
    assert line.summary == "opened shop.example" and proposal is None
    until(lambda: client.get("/v1/browser").json() == {"state": "working", "url": "https://shop.example/basket", "title": "Shop"})


def test_june_goes_idle_a_moment_after_it_stops(browsing, monkeypatch):
    client, june, fake = browsing
    monkeypatch.setattr(browser_module, "WORKING_FOR", 0.01)
    tool(client, june, "browser_open", url="https://shop.example")
    until(lambda: client.get("/v1/browser").json()["state"] == "idle")


def test_only_web_addresses_open():
    assert web_address("example.com") == "https://example.com"
    assert web_address("http://example.com/a") == "http://example.com/a"
    assert web_address("file:///etc/passwd") is None
    assert web_address("javascript:alert(1)") is None
    assert web_address("") is None


@pytest.mark.parametrize("name", ["browser_click", "browser_type"])
def test_dom_interactions_are_owner_only(browsing, name):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    result, _, _, proposal = tool(client, june, name, ref="e2", text="sample", submit=True)
    assert "Only the owner" in result and fake.inputs == [] and proposal is None


# --- sign-ins ---


def test_a_sign_in_waits_for_your_ok_and_never_shows_the_password(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://www.shop.example/login")
    result, line, _, proposal = tool(client, june, "browser_sign_in")
    assert june.passwords.asked == ["https://www.shop.example/login"] and fake.logins == []
    assert proposal.title == "Fill sign-in at https://www.shop.example"
    assert {d.label: d.value for d in proposal.details} == {"Account": "Shop (sam.shopper)"}
    done = approve(client, proposal)
    assert done["status"] == "done" and fake.logins == [("sam.shopper", SECRET)]
    assert "submit it" in done["result"] and not fake.inputs
    seen = json.dumps([result, line.summary, done, client.get("/v1/chat/messages").json()])
    assert SECRET not in seen


@pytest.mark.parametrize("url", ["https://shop.example/account", "http://shop.example/login", "https://shop.example:8443/login"])
def test_a_sign_in_stops_if_the_browser_left_the_approved_page(browsing, url):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, proposal = tool(client, june, "browser_sign_in")
    fake.url = url
    done = approve(client, proposal)
    assert done["status"] == "failed" and "changed" in done["result"] and fake.logins == []


def test_a_sign_in_stops_if_page_changes_while_vault_loads(browsing):
    client, june, fake = browsing

    class SlowVault(FakeVault):
        def password(self, account_id):
            fake.url = "https://account.example/login"
            return SECRET

    june.passwords = SlowVault()
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, proposal = tool(client, june, "browser_sign_in")
    assert approve(client, proposal)["status"] == "failed"
    assert not fake.logins


def test_desk_sign_in_does_not_read_the_filled_page(browsing):
    client, june, fake = browsing

    async def approver(*args, **kwargs):
        return "approve"

    tool(client, june, "browser_open", url="https://shop.example/login")
    reads = fake.reads
    result, *_ = tool(client, june, "browser_sign_in", approver)
    assert "submit it" in result and SECRET not in result and fake.reads == reads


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


def test_two_minutes_without_input_hands_it_back(browsing, monkeypatch):
    client, june, fake = browsing
    monkeypatch.setattr(browser_module, "YOURS_FOR", 0.01)
    with client.websocket_connect("/v1/browser/live") as socket:
        assert socket.receive_json()["state"] == "idle"
        assert socket.receive_json()["type"] == "frame"
        socket.send_json({"type": "tap", "x": 1, "y": 1})
        assert socket.receive_json()["state"] == "yours"
        assert socket.receive_json()["state"] == "idle"


# --- asking for help ---


def test_asking_for_help_puts_a_card_on_today_until_you_take_over(browsing):
    client, june, fake = browsing
    result, line, _, _ = tool(client, june, "browser_ask_for_help", note="Enter the code they texted you")
    assert line.summary == "asked for help in the browser"
    assert client.get("/v1/browser").json() == {"state": "needs_you", "note": "Enter the code they texted you"}
    card = next(c for c in client.get("/v1/today").json()["cards"] if c["id"] == "card_browser")
    assert card["body"] == "Enter the code they texted you"
    assert card["actions"] == [{"id": "act_open_browser", "label": "Open", "kind": "link", "target": "june://browser"}]
    contract.action(card["actions"][0], "browser help action")
    assert "don't use it" in tool(client, june, "browser_read")[0].lower()
    client.portal.call(june.browser.your_input, {"type": "tap", "x": 1, "y": 1})
    assert all(c["id"] != "card_browser" for c in client.get("/v1/today").json()["cards"])


def test_a_desk_task_asking_for_help_also_says_so_in_chat(browsing):
    client, june, fake = browsing

    async def approver(*args, **kwargs):
        return "approve"

    tool(client, june, "browser_ask_for_help", approver, note="Solve the captcha")
    assert client.get("/v1/chat/messages").json()[-1]["text"] == "I need you in the browser: solve the captcha"


@pytest.fixture
def real_browsing(settings, tmp_path):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    client = TestClient(create_app(dataclasses.replace(settings, source=config)), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    june, fake = fake_browser(client)
    yield client, june, fake
    client.__exit__(None, None, None)


def test_the_help_card_shows_on_a_real_server_too(real_browsing):
    client, june, fake = real_browsing
    tool(client, june, "browser_ask_for_help", note="Enter the code")
    assert [c["id"] for c in client.get("/v1/today").json()["cards"]] == ["card_browser"]


@pytest.mark.parametrize("send_input", [False, True])
def test_live_view_closes_after_token_revocation(real_browsing, monkeypatch, send_input):
    from june_server.routes import browser as browser_route

    client, june, fake = real_browsing
    monkeypatch.setattr(browser_route, "REVOKE_CHECK_SECONDS", 0.05)
    with client.websocket_connect("/v1/browser/live") as socket:
        assert socket.receive_json()["type"] == "state"
        assert socket.receive_json()["type"] == "frame"
        assert client.delete("/v1/pair").status_code == 204
        if send_input:
            socket.send_json({"type": "tap", "x": 1, "y": 1})
        with pytest.raises(WebSocketDisconnect) as disconnected:
            socket.receive_json()
        assert disconnected.value.code == 1008
    assert not fake.inputs


def test_chromium_pins_the_form_and_keeps_the_filled_page_private(tmp_path):
    async def check():
        backend = PlaywrightBackend(tmp_path / "profile")
        frames = []
        changed = asyncio.Event()
        try:
            await backend.start(lambda *frame: frames.append(frame), changed.set)
        except PlaywrightError as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Playwright Chromium is not installed")
            raise
        try:
            await backend._context.route(
                "https://shop.example/**",
                lambda route: route.fulfill(content_type="text/html", body="""
                    <p>Sign in</p><div contenteditable>private-editor-text</div>
                    <form id="login" action="/session">
                      <input name="user" value="private-user-value">
                      <input name="password" type="password">
                    </form>
                """),
            )
            url = "https://shop.example/login"
            await backend.goto(url)
            page = backend._page
            read = repr(await backend.read())
            assert "Sign in" in read
            assert "private-editor-text" not in read and "private-user-value" not in read
            await page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div style=height:1200px></div><p>Below the fold</p>')")
            assert "Below the fold" not in (await backend.read())["text"]
            await backend.scroll(0, 1000)
            assert "Below the fold" in (await backend.read())["text"]
            await backend.scroll(0, -1000)

            target = await backend.login_target()
            assert target is not None
            await page.locator("#login").evaluate("form => form.action = '/new-session'")
            assert not await backend.fill_login(target, "sample", SECRET, lambda: True)
            assert await page.locator("input[type=password]").input_value() == ""

            target = await backend.login_target()
            assert target is not None
            await page.locator("#login").evaluate("form => form.replaceWith(form.cloneNode(true))")
            assert not await backend.fill_login(target, "sample", SECRET, lambda: True)
            target = await backend.login_target()
            assert target is not None
            await page.locator("input[type=password]").evaluate("""field =>
                field.addEventListener('input', () => document.body.append(field.value))
            """)
            assert await backend.fill_login(target, "sample", SECRET, lambda: True)
            assert await page.locator("input[type=password]").input_value() == SECRET
            assert page.url == url
            assert SECRET not in repr(await backend.read())

            await backend.watch(True)
            assert frames and frames[-1][0]
            changed.clear()
            async with page.expect_popup() as result:
                await page.evaluate("window.open('/popup')")
            popup = await result.value
            await asyncio.wait_for(changed.wait(), 5)
            assert backend._page is popup
            changed.clear()
            await popup.close()
            await asyncio.wait_for(changed.wait(), 5)
            assert backend._page is page
            assert SECRET not in repr(await backend.read())
        finally:
            await backend.stop()

    asyncio.run(check())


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
    accounts = vault.accounts("https://shop.example/login")
    assert accounts == [Account(id="itm_1", name="Shop", username="sam.shopper")]
    assert SECRET not in repr(accounts)
    assert vault.password("itm_1") == SECRET


def test_bitwarden_locked_never_passes_on_what_it_printed(bw):
    vault, session = bw
    with pytest.raises(PasswordsUnavailable, match="locked"):
        vault.accounts("https://shop.example/login")  # no session file
    session.write_text("stale-session")
    with pytest.raises(PasswordsUnavailable) as problem:
        vault.password("itm_1")
    assert "secret-ish" not in str(problem.value)


def test_bitwarden_without_the_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    vault = Bitwarden(tmp_path / "bw_session", program="bw-not-installed")
    with pytest.raises(PasswordsUnavailable, match="isn't installed"):
        vault.accounts("shop.example")
    assert os.environ["PATH"] == str(tmp_path)

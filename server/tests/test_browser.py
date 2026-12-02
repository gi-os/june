"""June's browser (contract 0.5), with a fake browser and a fake password manager."""

import dataclasses
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import PAIR_CODE
from helpers import until
from june_server import browser as browser_module
from june_server.app import create_app
from june_server.browser import Backend, web_address
from june_server.passwords import Account, Bitwarden, PasswordsUnavailable

SECRET = "not-a-real-password-7731"


class FakeBackend(Backend):
    def __init__(self) -> None:
        self.url = "about:blank"
        self.clicked: list[str] = []
        self.typed: list[tuple] = []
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
        return {
            "title": "Shop",
            "url": self.url,
            "text": "Two lamps in your basket.",
            "elements": [
                {"ref": "e1", "kind": "link", "name": "Help", "value": ""},
                {"ref": "e2", "kind": "button", "name": "Place order", "value": ""},
                {"ref": "e3", "kind": "field:search", "name": "Search", "value": ""},
            ],
        }

    async def element(self, ref: str):
        return {"e1": "Help", "e2": "Place order", "e3": "Search"}.get(ref)

    async def click_ref(self, ref: str) -> None:
        self.clicked.append(ref)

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

    async def fill_login(self, username: str, password: str) -> bool:
        self.logins.append((username, password))
        return True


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


def test_a_plain_click_happens_at_once(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    result, line, _, proposal = tool(client, june, "browser_click", ref="e1")
    assert fake.clicked == ["e1"] and proposal is None and line.summary == "clicked Help"


def test_a_stale_ref_is_refused(browsing):
    client, june, fake = browsing
    result, *_ = tool(client, june, "browser_click", ref="e99")
    assert "Read it again" in result and fake.clicked == []


def test_typing_is_not_a_click(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    result, *_ = tool(client, june, "browser_type", ref="e3", text="desk lamp", submit=True)
    assert fake.typed == [("e3", "desk lamp", True)] and "Page: Shop" in result


def test_a_risky_click_waits_for_your_ok_in_chat(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    result, line, _, proposal = tool(client, june, "browser_click", ref="e2", why="Order the two lamps")
    assert fake.clicked == [] and "Waiting for their OK" in result
    assert proposal.title == "Click “Place order” on shop.example"
    assert {d.label: d.value for d in proposal.details} == {"Page": "https://shop.example", "Button": "Place order"}
    done = approve(client, proposal)
    assert done["status"] == "done" and fake.clicked == ["e2"]


def test_a_risky_click_does_nothing_if_the_page_changed(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e2")
    fake.url = "https://other.example"
    assert approve(client, proposal)["status"] == "failed" and fake.clicked == []


def test_a_desk_task_asks_its_own_approval(browsing):
    client, june, fake = browsing
    asked = []

    async def approver(command, why, folder="", explain=None):
        asked.append((command, explain))
        return "deny" if len(asked) == 1 else "approve"

    tool(client, june, "browser_open", url="https://shop.example")
    result, *_ = tool(client, june, "browser_click", approver, ref="e2")
    assert "said no" in result and fake.clicked == []
    result, *_ = tool(client, june, "browser_click", approver, ref="e2")
    assert fake.clicked == ["e2"] and "Page: Shop" in result
    assert asked[0][0] == "Click “Place order” on shop.example" and "June's browser" in asked[0][1]


# --- sign-ins ---


def test_a_sign_in_waits_for_your_ok_and_never_shows_the_password(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://www.shop.example/login")
    result, line, _, proposal = tool(client, june, "browser_sign_in")
    assert june.passwords.asked == ["shop.example"] and fake.logins == []
    assert proposal.title == "Sign in to shop.example"
    assert {d.label: d.value for d in proposal.details} == {"Account": "Shop (sam.shopper)"}
    done = approve(client, proposal)
    assert done["status"] == "done" and fake.logins == [("sam.shopper", SECRET)]
    seen = json.dumps([result, line.summary, done, client.get("/v1/chat/messages").json()])
    assert SECRET not in seen


def test_a_sign_in_stops_if_the_browser_left_the_site(browsing):
    client, june, fake = browsing
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, proposal = tool(client, june, "browser_sign_in")
    fake.url = "https://shop.example.evil.example/login"
    done = approve(client, proposal)
    assert done["status"] == "failed" and "left shop.example" in done["result"] and fake.logins == []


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
    monkeypatch.setattr(browser_module, "YOURS_FOR", 0.0)
    client.portal.call(june.browser.your_input, {"type": "tap", "x": 1, "y": 1})
    assert client.get("/v1/browser").json()["state"] == "idle"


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
        '  list) echo \'[{"id":"itm_1","name":"Shop","login":{"username":"sam.shopper","password":"' + SECRET + '"}}]\' ;;\n'
        '  get) echo \'{"id":"itm_1","login":{"username":"sam.shopper","password":"' + SECRET + '"}}\' ;;\n'
        "esac\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    session = tmp_path / "bw_session"
    return Bitwarden(session, program=str(script)), session


def test_bitwarden_lists_accounts_without_passwords(bw):
    vault, session = bw
    session.write_text("good-session\n")
    accounts = vault.accounts("shop.example")
    assert accounts == [Account(id="itm_1", name="Shop", username="sam.shopper")]
    assert SECRET not in repr(accounts)
    assert vault.password("itm_1") == SECRET


def test_bitwarden_locked_never_passes_on_what_it_printed(bw):
    vault, session = bw
    with pytest.raises(PasswordsUnavailable, match="locked"):
        vault.accounts("shop.example")  # no session file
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

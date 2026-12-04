"""End to end: a real browser pairs with June, makes a passkey and approves a proposal with it.

Chromium runs headless with its virtual authenticator (``WebAuthn.addVirtualAuthenticator`` over CDP), which
answers ``navigator.credentials`` as a platform passkey would, user verification included. June serves the web
client on ``http://localhost``, which a browser counts as a secure context, so passkeys work without a certificate.

Skipped where Chromium isn't installed (``uv run playwright install chromium``). CI's server job doesn't install it,
so this test runs on a developer's machine, not in CI.
"""

from __future__ import annotations

import socket
import threading
import time

import httpx2 as httpx
import pytest
import uvicorn

from conftest import PAIR_CODE
from helpers import until
from june_server.app import create_app
from phone import Phone

playwright = pytest.importorskip("playwright.sync_api")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def live(settings):
    """June on a real port, for a real browser."""
    app = create_app(settings)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert time.monotonic() < deadline, "the server didn't start"
        time.sleep(0.05)
    yield app, f"http://localhost:{port}"
    server.should_exit = True
    thread.join(10)


@pytest.fixture
def chromium():
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except playwright.Error as problem:
            pytest.skip(f"Chromium isn't installed here: {str(problem).splitlines()[0]}")
        try:
            yield browser
        finally:
            browser.close()


def test_a_browser_pairs_makes_a_passkey_and_approves_and_its_cookie_alone_cant(live, chromium):
    app, base = live
    context = chromium.new_context()
    page = context.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    # The client asks who it is when it opens; before pairing and after signing out that's a 401, which Chromium
    # logs. Anything else in red is a problem.
    page.on("console", lambda line: problems.append(line.text) if line.type == "error" and "status of 401" not in line.text else None)
    cdp = context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    authenticator = cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
        "isUserVerified": True, "automaticPresenceSimulation": True,
    }})["authenticatorId"]
    expect = playwright.expect

    # Pair, from the web link's code, by keyboard.
    page.goto(f"{base}/web/#code={PAIR_CODE}")
    expect(page.get_by_label("Code")).to_have_value(PAIR_CODE)
    assert "#code" not in page.url  # the code leaves the address bar at once
    page.get_by_label("Name").fill("Test laptop")
    page.get_by_label("Name").press("Enter")

    # Make the passkey.
    page.get_by_role("button", name="Create passkey").click()
    expect(page.get_by_role("link", name="Approvals")).to_be_visible()
    devices = app.state.devices
    browser = next(record for record in devices.records() if record.get("client") == "web")
    assert browser["passkey"]["credential_id"] and devices.can_approve(browser)
    made = cdp.send("WebAuthn.getCredentials", {"authenticatorId": authenticator})["credentials"]
    assert len(made) == 1 and made[0]["isResidentCredential"] is True

    # Approve the latte with it.
    page.get_by_role("link", name="Approvals").click()
    latte = page.locator("li.card", has_text="Order a latte")
    latte.get_by_role("button", name="Approve").click()
    expect(page.locator("li.card", has_text="Order a latte").locator(".status")).to_have_text("Approved")
    approved = app.state.june.proposals.get("prop_latte")
    assert approved.approved_by.device_id == browser["id"] and approved.approved_by.signed_with == "auth"

    # The cookie, copied out of the browser, reads but can't approve.
    session = next(cookie for cookie in context.cookies() if cookie["name"] == "__Host-june")
    assert session["httpOnly"] and session["secure"] and session["sameSite"] == "Strict" and session["path"] == "/"
    copied = {"Cookie": f"__Host-june={session['value']}", "X-June": "1", "Origin": base}
    with httpx.Client(base_url=base) as other:
        assert other.get("/v1/today", headers=copied).status_code == 200
        seen = other.get("/v1/proposals/prop_table", headers=copied).json()
        refused = other.post("/v1/proposals/prop_table", headers=copied, json={"decision": "approve", "revision": seen["revision"]})
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "signature_required"
        forged = other.post("/v1/proposals/prop_table", headers={**copied, "Origin": "https://evil.example"},
                            json={"decision": "deny", "revision": seen["revision"]})
        assert forged.status_code == 403 and forged.json()["error"]["code"] == "forbidden"
    assert app.state.june.proposals.get("prop_table").status == "waiting"

    # Sign out, and back in with the passkey.
    page.get_by_role("button", name="Sign out").click()
    page.get_by_role("button", name="Sign in with a passkey").click()
    expect(page.get_by_role("link", name="Devices")).to_be_visible()
    page.get_by_role("link", name="Devices").click()
    expect(page.get_by_text("Browser · This browser")).to_be_visible()

    assert not problems, problems
    context.close()


def test_every_screen_fits_a_phone(live, chromium):
    _, base = live
    context = chromium.new_context(viewport={"width": 375, "height": 740}, is_mobile=True, has_touch=True)
    page = context.new_page()
    cdp = context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
        "isUserVerified": True, "automaticPresenceSimulation": True,
    }})
    expect = playwright.expect

    def fits(where: str) -> None:
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= 375, f"{where} is {width} pixels wide on a 375 pixel screen"

    page.goto(f"{base}/web/#code={PAIR_CODE}")
    fits("Pairing")
    page.get_by_role("button", name="Pair").click()
    page.get_by_role("button", name="Create passkey").click()
    for name, heading in (("Approvals", "Approvals"), ("Devices", "Devices"), ("Chat", "Chat"), ("Today", None)):
        page.get_by_role("link", name=name).click()
        if heading:
            expect(page.get_by_role("heading", name=heading, level=1)).to_be_visible()
        page.wait_for_timeout(200)
        fits(name)
    page.get_by_role("link", name="Approvals").click()
    expect(page.locator(".facts").first).to_be_visible()
    assert "object HTMLElement" not in page.locator("main").inner_text()
    context.close()


def a_browser_on_the_virtual_authenticator(chromium):
    context = chromium.new_context()
    page = context.new_page()
    cdp = context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
        "isUserVerified": True, "automaticPresenceSimulation": True,
    }})
    return page, context


def the_phone_lets_the_browser_in(base, phone, token):
    """A function that has the phone let the web browser in: its ``device.add`` card, signed on the phone."""
    other = httpx.Client(base_url=base)
    auth = {"Authorization": f"Bearer {token}"}

    def browser_record() -> dict:
        return next(item for item in other.get("/v1/devices", headers=auth).json() if item.get("client") == "web")

    def let_in() -> None:
        card = browser_record()["proposal_id"]
        seen = other.get(f"/v1/proposals/{card}", headers=auth).json()
        body = {"decision": "approve", "revision": seen["revision"], "signature": phone.sign(seen["intent"]), "signed_with": "auth", "grant": "once"}
        assert other.post(f"/v1/proposals/{card}", headers=auth, json=body).status_code == 200
        until(lambda: browser_record()["can_approve"])

    return let_in


def waiting_behind_a_phone(live, chromium):
    """A browser that paired and made its passkey on a server where a phone that signs is already paired, so it waits for its owner's OK
    behind the waiting screen and opens nothing. Returns its page and a function that has the phone let it in."""
    _, base = live
    phone = Phone()
    paired = httpx.Client(base_url=base).post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone", "keys": phone.keys()}).json()
    page, context = a_browser_on_the_virtual_authenticator(chromium)
    page.goto(f"{base}/web/#code={PAIR_CODE}")
    page.get_by_label("Name").fill("Test laptop")
    page.get_by_label("Name").press("Enter")
    page.get_by_role("button", name="Create passkey").click()
    playwright.expect(page.get_by_role("heading", name="Waiting for approval on your other phone", level=1)).to_be_visible()
    return page, context, the_phone_lets_the_browser_in(base, phone, paired["token"])


def asking_to_approve_behind_a_phone(live, chromium):
    """A browser that paired before any phone signed, so it is in, and made its passkey after one did: it does not wait as a whole, it asks to
    approve (a ``device.add`` card on the phone), and until the phone lets it in its Approve buttons are off. Returns its page and a function
    that has the phone let it in."""
    _, base = live
    phone = Phone()
    page, context = a_browser_on_the_virtual_authenticator(chromium)
    page.goto(f"{base}/web/#code={PAIR_CODE}")
    page.get_by_label("Name").fill("Test laptop")
    page.get_by_label("Name").press("Enter")
    playwright.expect(page.get_by_role("button", name="Create passkey")).to_be_visible()  # paired, and in: no phone signs yet
    paired = httpx.Client(base_url=base).post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone", "keys": phone.keys()}).json()
    page.get_by_role("button", name="Create passkey").click()
    playwright.expect(page.get_by_role("link", name="Approvals")).to_be_visible()
    return page, context, the_phone_lets_the_browser_in(base, phone, paired["token"])


def test_a_browser_waiting_behind_a_phone_goes_on_by_itself_when_the_phone_lets_it_in_and_can_approve(live, chromium):
    page, context, let_in = waiting_behind_a_phone(live, chromium)
    expect = playwright.expect
    expect(page.get_by_text("Check that your other phone shows")).to_be_visible()
    expect(page.get_by_role("link", name="Approvals")).to_have_count(0)  # nothing of June is behind the waiting screen
    let_in()
    expect(page.get_by_role("link", name="Approvals")).to_be_visible(timeout=15000)  # it looks again every 3 seconds and goes on by itself
    page.get_by_role("link", name="Approvals").click()
    expect(page.locator("li.card", has_text="Order a latte").get_by_role("button", name="Approve")).to_be_enabled()
    context.close()


def test_a_browser_the_phone_lets_in_can_approve_when_it_opens_approvals_again_without_a_reload(live, chromium):
    page, context, let_in = asking_to_approve_behind_a_phone(live, chromium)
    expect = playwright.expect
    page.get_by_role("link", name="Approvals").click()
    latte = page.locator("li.card", has_text="Order a latte")
    expect(latte.get_by_role("button", name="Approve")).to_be_disabled()  # right so far: it has not been let in
    let_in()
    page.get_by_role("link", name="Chat").click()  # somewhere else, and back: the page is not reloaded
    page.get_by_role("link", name="Today").click()
    page.get_by_role("link", name="Approvals").click()
    expect(page.locator("li.card", has_text="Order a latte").get_by_role("button", name="Approve")).to_be_enabled()
    context.close()


def test_a_browser_sitting_on_approvals_notices_it_was_let_in_when_the_page_is_shown_again(live, chromium):
    page, context, let_in = asking_to_approve_behind_a_phone(live, chromium)
    expect = playwright.expect
    page.get_by_role("link", name="Approvals").click()
    expect(page.locator("li.card", has_text="Order a latte").get_by_role("button", name="Approve")).to_be_disabled()
    expect(page.locator("#banner")).to_contain_text("Waiting for a device you already use")
    let_in()
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the tab comes back to the front
    expect(page.locator("li.card", has_text="Order a latte").get_by_role("button", name="Approve")).to_be_enabled()
    expect(page.locator("#banner")).to_be_hidden()
    context.close()

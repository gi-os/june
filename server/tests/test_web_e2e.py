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
from june_server.app import create_app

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

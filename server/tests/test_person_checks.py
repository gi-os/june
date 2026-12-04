"""Person checks in June's browser (issue 410): June notices them, stops, and hands the page to you. She never solves one.

The pages here are tiny and invented: only the telltale marks (a check service's frame host, a check's own class or id)
are real-world facts. The flows use the fake browser from test_browser.py."""

import ast
import asyncio
import datetime as dt
import glob
import json
import os
import re
from pathlib import Path

import pytest

import june_server
from helpers import until
from june_server import browser as browser_module
from june_server import person_check
from june_server import state as state_module
from june_server.browser import PERSON_CHECK_BODY, REASONS, PlaywrightBackend, describe_page, help_body, help_title, where
from june_server.person_check import Check, cleared, find, invisible, registered_domain, service_of, site_of
from test_browser import CARD, CONTROLS, SECRET, approve, browsing, call, control, fake_browser, paying, real_browsing, tool, tool_soon, yes  # noqa: F401 (fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_push import at, fake, june as server_of, key, now, phone, push_settings, sweep  # noqa: F401 (fixtures)

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")

SHOP = "https://shop.example/menu"
TURNSTILE = "https://challenges.cloudflare.com/widget/check"
RECAPTCHA = "https://www.google.com/recaptcha/api2/anchor"
LONG = {"length": 8000, "controls": 60}  # a real page: plenty of text and links
ARTICLE = (
    "How to tell a person from a program. Sites ask you to verify you are human, or to tick a box that says I'm not a "
    "robot, and some show a puzzle. This article looks at why. "
) * 30


def frame(url, x=490.0, y=300.0, width=300.0, height=65.0, hidden=False):
    return {"url": url, "x": x, "y": y, "width": width, "height": height, "invisible": hidden}


def page(**more):
    """What the probe sees on a short page with nothing on it, plus ``more``."""
    return {"marks": [], "answers": 0, "filled": 0, "title": "", "text": "", "length": 120, "controls": 2, "width": 1280, "frames": [], **more}


CHECK_PAGE = page(marks=["cloudflare"], frames=[frame(TURNSTILE)], title="One moment", text="Verify you are human by completing the action below.")
WIDGET = page(**LONG, frames=[frame(RECAPTCHA, y=1400, width=304, height=78)], answers=1, text="Create your account. Name. Email.")
BLOCKED = page(title="Blocked", text="Sorry, you have been blocked. You are unable to reach this site. Cloudflare Ray ID: 8f2a1c")


# --- what counts as a person check ---


def test_a_page_in_front_of_a_site_is_a_check():
    assert find(CHECK_PAGE, SHOP) == Check("page", "shop.example", "Cloudflare", False)


# The rule for words (person_check.py, above CHALLENGE), tried on every sentence a review has quoted and the ones it was
# written from. Each is the whole of a short page with no check frame or mark.
CHECKS = [
    "Verify you are human by completing the action below.",
    "Verifying you are human. This may take a few seconds.",
    "Checking your browser before you go on.",
    "Checking if the site connection is secure",
    "Press & Hold to confirm you are a human (and not a bot).",
    "Press and hold the button to verify you are human.",
    "Please prove you're not a robot.",
    "Sorry, we just need to make sure you're not a robot. Type the characters you see in this image:",
    "Type the characters you see in the image",
    "Enter the characters shown",
    "I'm not a robot",
    "Are you a robot?",
    "Your browser could not be verified. Please verify you are human.",  # a failure, then a new test
    "Human verification\nPress and hold the button",  # a hold under human-verification words
]
NOT_CHECKS = [
    "We verified you're not a robot.",  # a result, not a test
    "You are not a robot. Thanks!",
    "Verification complete. Taking you back to the site.",
    "Verifying you are human. Verification successful. Waiting for the site to respond.",  # the result wins
    "Press and hold the reset button for ten seconds.",  # an instruction about something else
    "Slide the panel to open the menu.",
    "Enter the characters printed on the back of your card.",
    "Complete the security check list before you open the box.",
    "Sign in. Email. Password. This site is protected by reCAPTCHA and the Privacy Policy applies.",
]
REFUSALS = [
    ("Blocked", "Sorry, you have been blocked. You are unable to reach this site. Cloudflare Ray ID: 8f2a1c"),  # a block page's marks
    ("Access Denied", "Access Denied\nYou don't have permission to access this page.\nReference #18.2f3a.1700000000.1a2b3c"),
    ("", "Automated requests are not allowed here."),
    ("", "Request blocked: we think you are a bot."),
    ("Request blocked", "We think you are a bot."),  # the refusal in the title, the bot in the text
    ("", "Automated requests\nare not allowed."),  # a line break in between
    ("", "We block bots and scrapers."),
    ("", "Automated access to this page is prohibited."),
    ("", "Automated requests from your network have been blocked."),
    ("", "Access denied for automated requests."),
    ("", "Requests blocked for automated traffic"),
    ("", "Access forbidden to automated clients"),
]
NOT_REFUSALS_WITH_TITLES = [
    ("Access denied", "Sign in to manage your bots."),  # a refusal beside other words about bots: a sign-in page
]
NOT_REFUSALS = [
    "Automated requests are welcome. See our documentation.",  # automation without a refusal
    "This page lists the limits for automated requests.",
    "Our crawlers respect robots.txt. Bots are welcome to read it.",
    "Crawlers are not blocked on this site.",
    "No crawlers detected.",
    "No unusual traffic detected. All systems normal.",
    "Bot traffic detected.",
    "Your request was blocked because a required field was missing.",  # a refusal without automation: the site's own error
    "Request blocked: your session has expired. Please sign in again.",
    "Unusual traffic detected from your network.",
    "Suspicious activity detected on your account.",
    "Sorry, you have been blocked from posting for a day.",
    "Access denied. Sign in to see this page.",
]


@pytest.mark.parametrize("words", CHECKS)
def test_a_short_page_that_sets_a_test_is_a_check(words):
    assert find(page(text=words), SHOP) == Check("page", "shop.example"), words


@pytest.mark.parametrize("words", NOT_CHECKS)
def test_a_short_page_that_reports_a_result_or_says_something_else_is_not(words):
    assert find(page(text=words), SHOP) is None, words


@pytest.mark.parametrize(("title", "words"), REFUSALS)
def test_a_refusal_says_it_refuses_and_names_automation_or_is_a_block_page(title, words):
    assert find(page(title=title, text=words), SHOP) == Check("refused", "shop.example"), words


@pytest.mark.parametrize("words", NOT_REFUSALS)
def test_automation_alone_or_a_refusal_alone_is_no_refusal(words):
    assert find(page(text=words), SHOP) is None, words


@pytest.mark.parametrize(("title", "words"), NOT_REFUSALS_WITH_TITLES)
def test_a_refusal_beside_other_words_about_bots_is_no_refusal(title, words):
    assert find(page(title=title, text=words), SHOP) is None, words


def test_a_site_shows_only_inside_fixed_words_and_as_punycode():
    # A registered name is the site owner's choice, and a sentence fits in one: the push and the Today card put it
    # inside fixed words, never as the title on its own.
    site = "call-555-0100-now-or-lose-your-account.example"
    words = {help_title({"reason": reason, "site": site}).replace(site, "<site>") for reason in (*REASONS, "anything")}
    assert words == {
        "<site> is checking for a person", "<site> wants a code", "Finish signing in to <site>", "Pay on <site>", "June needs you on <site>",
    }  # fmt: skip
    assert help_title({"reason": "person_check"}) == "June needs you in the browser"
    # A name in another script is shown as punycode, as the browser's own address has it, and never turned back into letters.
    assert person_check.host_of("https://B\u00fccher.example/kasse") == "xn--bcher-kva.example"
    assert site_of("https://shop.b\u00fccher.example/") == "xn--bcher-kva.example"
    assert where("https://xn--bcher-kva.example/") == {"site": "xn--bcher-kva.example", "host": "xn--bcher-kva.example"}
    assert person_check.host_of("https://\u2603\u2603.example/").startswith("xn--")
    assert help_title({"reason": "person_check", "site": site_of("https://b\u00fccher.example/")}) == "xn--bcher-kva.example is checking for a person"


def test_a_check_can_only_make_june_stop_and_ask():
    # A page writes the words and marks this reads, so what it decides may only make June stop and ask, stop and say a
    # site turned her away, or warn you. Only these places read its verdicts, and what decides what June may do never
    # reads the file at all. A change that wants more from it has to change this test, and say why.
    source = Path(june_server.__file__).parent
    readers, verdicts = set(), set()
    for path in sorted(source.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        name = path.relative_to(source).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import | ast.ImportFrom) and any(
                part == "person_check" for alias in node.names for part in (*(getattr(node, "module", None) or "").split("."), *alias.name.split("."))
            ):
                readers.add(name)
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "person_check":
                verdicts.update(f"imports {alias.name}: {name}" for alias in node.names if alias.name in ("find", "cleared", "Check"))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "person_check":
                scope = node
                while scope in parents and not isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
                    scope = parents[scope]
                if node.func.attr in ("find", "cleared"):
                    verdicts.add(f"{node.func.attr}: {name}:{getattr(scope, 'name', '<module>')}")
    deciders = {"gate.py", "grants.py", "taint.py", "autonomy.py", "budgets.py", "sentinel.py", "egress.py", "browser_egress.py", "zones.py"}
    assert deciders <= {path.relative_to(source).as_posix() for path in source.rglob("*.py")}  # renamed? name it here again
    assert not readers & deciders
    assert verdicts == {
        "find: state.py:_check_on",  # stop, and ask you or say the site turned her away
        "find: browser.py:_look", "cleared: browser.py:_look",  # help.done and help.warning for the app
        "find: browser.py:_solved", "cleared: browser.py:_solved",  # at your hand-back: hold the site off, or not
        "cleared: state.py:_ask_for_help",  # a Desk task stops, or goes on as before the check
    }  # fmt: skip


def test_a_desk_task_goes_on_from_the_page_that_says_the_check_passed(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    pending = tool_soon(client, june, "browser_open", yes, url=SHOP)
    try:
        until(lambda: june.browser.state == "needs_you")
        fake.signals = page(title="Thanks", text="We verified you're not a robot. Taking you to the site.")
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back. The page now:")


def test_a_check_in_a_real_page_is_a_widget_until_someone_answers_it():
    found = find(WIDGET, SHOP)
    assert found == Check("widget", "shop.example", "reCAPTCHA", False)
    assert not cleared(found)
    answered = find({**WIDGET, "filled": 1}, SHOP)
    assert answered.answered and cleared(answered)


def test_a_check_someone_answered_is_done_even_on_a_short_form():
    form = page(frames=[frame(RECAPTCHA, width=304, height=78)], answers=1, text="Join. Email.")
    assert find(form, SHOP).kind == "page"  # short, and not answered yet: a check in front of the form
    answered = find({**form, "filled": 1}, SHOP)
    assert answered == Check("widget", "shop.example", "reCAPTCHA", True) and cleared(answered)


def test_a_page_in_front_of_a_site_is_done_only_when_it_is_gone():
    still_there = find({**CHECK_PAGE, "answers": 1, "filled": 1}, SHOP)  # its answer field filled, the page still up
    assert still_there.kind == "page" and not cleared(still_there)


def test_a_check_with_its_words_inside_a_site_layout_is_still_the_page():
    gate = page(**LONG, frames=[frame("https://newassets.hcaptcha.com/captcha/v1/frame", width=303, height=78)],
                text="Header. Menu. Please verify you are human to continue. Footer.")
    assert find(gate, SHOP).kind == "page"


def test_a_captcha_field_is_a_check():
    assert find(page(**LONG, marks=["field"]), SHOP) == Check("widget", "shop.example")


@pytest.mark.parametrize(
    "signals",
    [
        page(**LONG, frames=[frame(RECAPTCHA, x=1024, y=726, width=256, height=60, hidden=True)]),  # a score badge
        page(frames=[frame(RECAPTCHA, x=1024, y=726, width=256, height=60, hidden=True)]),  # ...on a short page too
        page(**LONG, frames=[frame(RECAPTCHA, x=1210, y=726, width=256, height=60)]),  # mostly off the side of the screen
        page(**LONG, frames=[frame(RECAPTCHA, y=-10000, width=400, height=580)]),  # parked above the page
        page(**LONG, frames=[frame(TURNSTILE, width=1, height=1)]),  # a pixel
        page(**LONG, frames=[frame("https://ads.example/slot", width=300, height=250)]),  # not a check service
        page(**LONG, title="Why sites check", text=ARTICLE),  # an article about checks
        page(title="Sign in", text="Sign in. Email. Password. This site is protected by reCAPTCHA and the Privacy Policy applies."),
        page(title="Access denied", text="Access denied. Sign in to see this page."),  # members only, not a bot wall
        page(title="Error", text="Something went wrong."),
        page(length="lots", controls=None),  # nonsense from a page
        {},
        None,
    ],
)
def test_what_is_not_a_check(signals):
    assert find(signals, SHOP) is None


def test_check_services_by_frame_address():
    assert service_of("https://www.google.com/recaptcha/api2/anchor?k=x") == "reCAPTCHA"
    assert service_of("https://www.recaptcha.net/recaptcha/api2/bframe") == "reCAPTCHA"
    assert service_of("https://newassets.hcaptcha.com/captcha/v1/static/hcaptcha.html") == "hCaptcha"
    assert service_of(TURNSTILE) == "Cloudflare"
    assert service_of("https://client-api.arkoselabs.com/fc/gc/") == "Arkose"
    assert service_of("https://geo.captcha-delivery.com/captcha/") == "DataDome"
    assert service_of("https://www.google.com/search?q=recaptcha") is None
    assert service_of("https://notgoogle.com/recaptcha/") is None
    assert invisible(RECAPTCHA + "?k=test-key&size=invisible") and not invisible(RECAPTCHA + "?k=test-key&size=normal")


def test_the_site_a_request_names_is_the_registered_domain():
    assert site_of("https://www.Shop.Example/menu?table=4#top") == "shop.example"
    assert site_of("https://" + ".".join(["part"] * 20) + ".shop.example/") == "shop.example"  # no room for a message
    assert site_of("about:blank") == ""
    assert registered_domain("pay.shop.example") == "shop.example"
    assert registered_domain("www.shop.co.uk") == "shop.co.uk"
    assert registered_domain("a.b.someone.github.io") == "someone.github.io"  # each name there is someone else's
    assert registered_domain("example") == "example"
    address = ".".join(["192", "0", "2", "7"])  # built here: the repository keeps no addresses
    assert registered_domain(address) == address


# --- what June does ---


@pytest.fixture
def checking(browsing, monkeypatch):
    monkeypatch.setattr(state_module, "CHECK_SETTLE", 0.0)
    return browsing


def test_a_check_page_asks_for_you_by_itself(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    result, line, _, _ = tool(client, june, "browser_open", url=SHOP)
    assert result == person_check.asked_note("shop.example")
    assert "don't click it" in result and "don't load the page again" in result and "another way" in result
    assert line.summary == "asked for help in the browser"
    assert client.get("/v1/browser").json() == {
        "state": "needs_you", "url": SHOP, "title": "Shop", "site": "shop.example", "host": "shop.example",
        "note": "shop.example is checking for a person", "help": {"reason": "person_check", "site": "shop.example", "host": "shop.example"},
    }  # fmt: skip
    card = next(c for c in client.get("/v1/today").json()["cards"] if c["id"] == "card_browser")
    assert (card["title"], card["body"]) == ("shop.example is checking for a person", PERSON_CHECK_BODY)
    note = june.notifier.browser_note()
    assert (note.title, note.body, note.link) == ("shop.example is checking for a person", PERSON_CHECK_BODY, "june://browser")
    result, *_ = tool(client, june, "browser_read")
    assert result.startswith("June asked them for help in the browser")  # nothing more until they hand it back


def test_asking_goes_through_the_gate(checking, monkeypatch):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    asked = []
    check = june.gate.check

    async def counted(kind, *args, **kwargs):
        asked.append(kind)
        return await check(kind, *args, **kwargs)

    monkeypatch.setattr(june.gate, "check", counted)
    tool(client, june, "browser_open", url=SHOP)
    assert "owner.ask" in asked


def test_a_check_page_that_finishes_by_itself_is_no_alarm(checking, monkeypatch):
    client, june, fake = checking
    monkeypatch.setattr(state_module, "CHECK_SETTLE", 2.0)
    monkeypatch.setattr(state_module, "CHECK_SETTLE_STEP", 0.01)
    fake.signals = [CHECK_PAGE, page(**LONG)]  # it moves on by itself after a moment
    result, *_ = tool(client, june, "browser_open", url=SHOP)
    assert "Address: https://shop.example/menu" in result and june.browser.state != "needs_you"
    assert ("back",) not in fake.inputs and fake.clicked == []  # June only waited


def test_a_check_page_gets_its_moment_once(checking):
    _, june, _ = checking
    assert june.browser.first_look(SHOP) and not june.browser.first_look(SHOP)
    assert june.browser.first_look("https://shop.example/other")


def test_a_check_in_a_page_is_told_not_raised(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url=SHOP)
    fake.signals = WIDGET
    result, *_ = tool(client, june, "browser_read")
    assert result.startswith(person_check.widget_note(find(WIDGET, SHOP)))
    assert "(reCAPTCHA)" in result and "browser_ask_for_help, reason person_check" in result
    assert june.browser.state != "needs_you"


def test_june_never_clicks_or_types_into_a_check(checking, monkeypatch):
    client, june, fake = checking
    monkeypatch.setitem(CONTROLS, "e11", control("I'm not a robot", check=True))
    monkeypatch.setitem(CONTROLS, "e12", control("Type the characters", field=True, check=True))
    tool(client, june, "browser_open", url=SHOP)
    for name, args in (("browser_click", {"ref": "e11"}), ("browser_type", {"ref": "e12", "text": "x7k2p"})):
        result, line, _, proposal = tool(client, june, name, yes, **args)
        assert result.startswith("That's part of a person check") and line is None and proposal is None
    assert fake.clicked == [] and fake.typed == []


def test_the_page_marks_the_parts_of_a_check():
    described = describe_page({"title": "Join", "url": SHOP, "text": "Join", "elements": [
        {"ref": "e1", "kind": "button", "name": "Join", "sends": True},
        {"ref": "e2", "kind": "checkbox", "name": "I'm not a robot", "check": True},
    ]})  # fmt: skip
    assert "- e2 checkbox \"I'm not a robot\" (part of a person check: only they can use it)" in described
    assert "- e1 button 'Join' (sends a form)\n" in described + "\n"


def test_a_site_that_turns_june_away_stops_her_and_isnt_opened_again(checking):
    client, june, fake = checking
    fake.signals = BLOCKED
    result, line, _, _ = tool(client, june, "browser_open", url=SHOP)
    assert result == person_check.refused_note("shop.example") and line.summary == "turned away by shop.example"
    assert "doesn't let June's browser in" in result and "taking over wouldn't help" in result and "their own browser" in result
    assert june.browser.state != "needs_you" and all(c["id"] != "card_browser" for c in client.get("/v1/today").json()["cards"])
    fake.signals = {}
    result, *_ = tool(client, june, "browser_open", url="https://shop.example/other-way-in")
    assert result == person_check.held_note("shop.example", "refused")
    assert fake.url == SHOP  # never loaded
    result, *_ = tool(client, june, "browser_open", url="https://cafe.example/")
    assert "Address: https://cafe.example/" in result  # other sites are fine


def test_a_desk_task_waits_on_a_check_and_goes_on_from_the_page(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    pending = tool_soon(client, june, "browser_open", yes, url=SHOP)
    try:
        until(lambda: june.browser.state == "needs_you")
        assert client.get("/v1/chat/messages").json()[-1]["text"] == "shop.example is checking for a person, so I need you in the browser."
        client.portal.call(june.browser.your_input, {"type": "tap", "x": 640, "y": 330})
        fake.signals = page(**LONG, text="Today's menu")  # they got past it
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back. The page now:") and "Address: https://shop.example/menu" in result
    assert not june.browser.asked_lately("shop.example")


def test_a_check_still_there_after_your_turn_stops_the_task(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    pending = tool_soon(client, june, "browser_open", yes, url=SHOP)
    try:
        until(lambda: june.browser.state == "needs_you")
        client.portal.call(june.browser.your_input, {"type": "hand_back"})  # they looked, and left it
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back, but shop.example is still checking for a person. Stop")
    result, *_ = tool(client, june, "browser_open", yes, url=SHOP)
    assert result == person_check.held_note("shop.example", "person_check")


def test_a_desk_task_goes_on_from_a_short_form_once_you_did_its_check(checking):
    client, june, fake = checking
    form = page(frames=[frame(RECAPTCHA, width=304, height=78)], answers=1, text="Join. Email.")
    fake.signals = form
    pending = tool_soon(client, june, "browser_open", yes, url=SHOP)
    try:
        until(lambda: june.browser.state == "needs_you")
        fake.signals = {**form, "filled": 1}  # they ticked the box, and left sending the form to June
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back. The page now:\n\n" + person_check.answered_note())
    assert not june.browser.asked_lately("shop.example") and june.browser.holding_off("shop.example") is None


def test_a_check_after_an_approved_click_is_noticed_too(checking):
    client, june, fake = checking
    fake.total = None  # a page that shows no total: "Archive" is no spending step, so the click itself asks
    tool(client, june, "browser_open", url=SHOP)
    fake.signals = CHECK_PAGE  # what the approved click leads to
    pending = tool_soon(client, june, "browser_click", yes, ref="e8")  # "Archive": it asks first
    try:
        until(lambda: june.browser.state == "needs_you")
        assert fake.clicked == ["e8"]
        fake.signals = {}
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back. The page now:")


def test_a_check_after_an_approved_address_is_noticed_too(checking):
    client, june, fake = checking
    turn: dict = {}
    client.portal.call(june._use_tool, call("browser_open", url=SHOP), "asked", yes, turn)  # the turn has read a page now
    fake.signals = CHECK_PAGE
    pending = client.portal.start_task_soon(june._use_tool, call("browser_open", url="https://cafe.example/menu"), "asked", yes, turn)
    try:
        until(lambda: june.browser.state == "needs_you")  # the address waited for an OK, then the check asked for them
        assert june.browser.help == {"reason": "person_check", "site": "cafe.example", "host": "cafe.example"}
        fake.signals = {}
        client.portal.call(june.browser.your_input, {"type": "hand_back"})
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back. The page now:") and "Address: https://cafe.example/menu" in result


def test_asking_again_doesnt_make_the_hold_last_longer(checking, monkeypatch):
    client, june, fake = checking
    tool(client, june, "browser_open", url=SHOP)
    fake.signals = WIDGET
    tool(client, june, "browser_ask_for_help", note="Tick the box", reason="person_check")
    client.portal.call(june.browser.your_input, {"type": "hand_back"})  # not ticked: the site is held off from now
    held = june.browser._holds["shop.example"]
    tool(client, june, "browser_ask_for_help", note="Tick the box", reason="person_check")
    assert june.browser._holds["shop.example"] == held


def test_after_you_leave_a_check_june_cant_reload_it_or_ask_again(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url=SHOP)
    fake.signals = WIDGET
    tool(client, june, "browser_read")
    result, *_ = tool(client, june, "browser_ask_for_help", note="Tick the box", reason="person_check")
    assert june.browser.state == "needs_you"
    client.portal.call(june.browser.your_input, {"type": "hand_back"})  # not ticked
    result, *_ = tool(client, june, "browser_open", url=SHOP)  # the first thing a resumed turn might try
    assert result == person_check.held_note("shop.example", "person_check")
    result, line, _, _ = tool(client, june, "browser_ask_for_help", note="Please tick the box", reason="person_check")
    assert result == person_check.still_note("shop.example") and line is None
    assert june.browser.state != "needs_you"


def test_a_desk_task_nobody_helps_stops_and_says_the_site_needs_you(checking, monkeypatch):
    client, june, fake = checking
    monkeypatch.setattr(state_module, "wait_ends", lambda now, seconds, quiet: now + dt.timedelta(seconds=0.05))
    fake.signals = CHECK_PAGE
    result, *_ = tool(client, june, "browser_open", yes, url=SHOP)
    assert result.startswith("Nobody took over in time, so shop.example still checks for a person")
    assert june.browser.state == "idle" and june.browser.holding_off("shop.example") == "person_check"


def test_a_check_asked_for_from_chat_that_nobody_comes_for_holds_the_site_off(real_browsing, monkeypatch):
    # From chat nobody may come (#595): the wait runs out and the browser is free again. The site is held off all the
    # same, for thirty minutes as on the Desk path, so June doesn't walk straight back into the same check.
    client, june, fake, _ = real_browsing  # a model: with none, a chat turn has nothing to go on with, and never waits
    monkeypatch.setattr(state_module, "CHECK_SETTLE", 0.0)
    monkeypatch.setattr(state_module, "HELP_WAIT", 0.3)  # a day on the server, a moment here
    monkeypatch.setattr(browser_module, "WAIT_STEP", 0.02)
    fake.signals = CHECK_PAGE
    result, *_ = tool(client, june, "browser_open", url=SHOP)  # a chat turn: June asks, and goes on only if you come
    assert result == person_check.asked_note("shop.example") and june.browser.state == "needs_you"
    until(lambda: june.browser.state == "idle", seconds=10)  # nobody came: the browser is free again
    assert june.browser.holding_off("shop.example") == "person_check" and june.browser.asked_lately("shop.example")
    result, *_ = tool(client, june, "browser_open", url=SHOP)
    assert result == person_check.held_note("shop.example", "person_check")  # not straight back into the same check
    assert browser_module.HOLD_OFF == 30 * 60
    why, since = june.browser._holds["shop.example"]
    june.browser._holds["shop.example"] = (why, since - browser_module.HOLD_OFF + 60)  # 29 minutes on: still held off
    assert june.browser.holding_off("shop.example") == "person_check"
    june.browser._holds["shop.example"] = (why, since - browser_module.HOLD_OFF - 1)  # thirty minutes on: open again
    assert june.browser.holding_off("shop.example") is None


def test_no_second_request_for_a_site_you_handed_back_unsolved(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url=SHOP)
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    assert june.browser.asked_lately("shop.example")
    result, line, _, _ = tool(client, june, "browser_read")
    assert result == person_check.still_note("shop.example") and line is None
    assert june.browser.state != "needs_you"


def test_a_check_you_got_past_doesnt_count_against_the_site(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url=SHOP)
    fake.signals = {}
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    assert not june.browser.asked_lately("shop.example")


def test_the_live_view_says_when_the_check_is_gone(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url=SHOP)
    asked = {"reason": "person_check", "site": "shop.example", "host": "shop.example"}
    with client.websocket_connect("/v1/browser/live") as socket:
        assert socket.receive_json() == {"type": "state", "state": "needs_you", "note": "shop.example is checking for a person", "help": asked}
        socket.send_json({"type": "tap", "x": 640, "y": 330})
        seen = [socket.receive_json() for _ in range(3)]  # the page, its first frame, and you having it
        assert {"type": "state", "state": "yours", "help": asked} in seen
        fake.signals = page(**LONG)
        client.portal.call(fake.goto, "https://shop.example/menu?checked=1")  # the check sends the page on
        while (message := socket.receive_json())["type"] != "state":
            pass
        assert message == {"type": "state", "state": "yours", "help": {**asked, "done": True}}
        assert client.get("/v1/browser").json()["help"] == {**asked, "done": True}
        assert june.browser.state == "yours"  # it only says so: the browser is still yours
        socket.send_json({"type": "hand_back"})
        while (message := socket.receive_json())["type"] != "state":
            pass
        assert message == {"type": "state", "state": "idle"}
    assert "help" not in client.get("/v1/browser").json()


def test_requests_name_the_site_and_the_kind_of_help():
    assert help_title({"reason": "person_check", "site": "shop.example"}) == "shop.example is checking for a person"
    assert help_title({"reason": "one_time_code", "site": "shop.example"}) == "shop.example wants a code"
    assert help_title({"reason": "sign_in", "site": "shop.example"}) == "Finish signing in to shop.example"
    assert help_title({"reason": "payment", "site": "shop.example"}) == "Pay on shop.example"
    assert help_title({"reason": "other", "site": "shop.example"}) == "June needs you on shop.example"
    assert help_title({"reason": "person_check"}) == help_title(None) == "June needs you in the browser"
    asked = {"reason": "person_check", "site": "shop.example"}
    assert help_body(asked, "shop.example is checking for a person") == PERSON_CHECK_BODY
    assert help_body(asked, "Tick the box so I can see the menu") == "Tick the box so I can see the menu"
    assert help_body({"reason": "one_time_code", "site": "shop.example"}, "Enter the code") == "Enter the code"


def test_june_says_why_she_asks(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url=SHOP)
    tool(client, june, "browser_ask_for_help", note="Enter the code they texted you", reason="one_time_code")
    assert client.get("/v1/browser").json()["help"] == {"reason": "one_time_code", "site": "shop.example", "host": "shop.example"}
    card = next(c for c in client.get("/v1/today").json()["cards"] if c["id"] == "card_browser")
    assert (card["title"], card["body"]) == ("shop.example wants a code", "Enter the code they texted you")
    client.portal.call(june.browser.your_input, {"type": "hand_back"})
    tool(client, june, "browser_ask_for_help", note="Have a look", reason="anything else")
    assert client.get("/v1/browser").json()["help"] == {"reason": "other", "site": "shop.example", "host": "shop.example"}


def test_a_note_june_writes_after_reading_a_page_loses_its_links(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url=SHOP)
    tool(client, june, "browser_ask_for_help", note="Sign in at https://elsewhere.example/login?next=x first")
    status = client.get("/v1/browser").json()
    assert "elsewhere.example" not in json.dumps(status) and "(link left out)" in status["note"]
    card = next(c for c in client.get("/v1/today").json()["cards"] if c["id"] == "card_browser")
    assert "elsewhere.example" not in card["body"]


def test_the_browser_says_where_the_page_is_all_the_time(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url="https://pay.shop.example/cart")
    assert {key: client.get("/v1/browser").json()[key] for key in ("site", "host")} == {"site": "shop.example", "host": "pay.shop.example"}
    with client.websocket_connect("/v1/browser/live") as socket:
        socket.receive_json()
        page_message = socket.receive_json()
    assert page_message == {"type": "page", "url": "https://pay.shop.example/cart", "title": "Shop", "site": "shop.example", "host": "pay.shop.example"}


def test_a_page_cannot_rotate_subdomains_to_ask_again(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url="https://a1.shop.example/")
    assert june.browser.help["site"] == "shop.example"
    client.portal.call(june.browser.your_input, {"type": "hand_back"})  # left unsolved
    result, *_ = tool(client, june, "browser_open", url="https://a2.shop.example/")
    assert result == person_check.held_note("shop.example", "person_check")


def test_only_three_person_check_requests_an_hour_ring_your_phone(phone, fake, now):
    browser = server_of(phone).browser
    for number in range(4):
        browser.ask_for_help(f"site{number}.example is checking for a person", "person_check", f"site{number}.example")
        sweep(phone)
        cards = [c["title"] for c in phone.get("/v1/today").json()["cards"] if c["id"] == "card_browser"]
        assert cards == [f"site{number}.example is checking for a person"]  # on Today every time
        browser._set("idle", None)
        until(lambda: not server_of(phone).notifier.store.sent("card_browser"))
    assert [p.body["aps"]["alert"]["title"] for p in fake.pushes] == [f"site{n}.example is checking for a person" for n in range(3)]


def test_nothing_fills_a_password_while_a_person_check_is_open(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, proposal = tool(client, june, "browser_sign_in")
    tool(client, june, "browser_ask_for_help", note="Tick the box", reason="person_check")
    done = approve(client, proposal)
    assert done["status"] == "failed" and "while a person check is open" in done["result"]
    assert fake.logins == [] and SECRET not in json.dumps(done)


def test_nothing_fills_a_password_if_a_check_opens_while_it_is_fetched(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, proposal = tool(client, june, "browser_sign_in")
    fetch = june.passwords.password

    def slow(account_id, record=None):  # a check shows up on the page while the password manager answers
        june.browser.help = {"reason": "person_check", "site": "shop.example"}
        return fetch(account_id, record)

    june.passwords.password = slow
    done = approve(client, proposal)
    assert done["status"] == "failed" and "while a person check is open" in done["result"] and fake.logins == []


def test_nothing_fills_a_card_if_a_check_opens_while_it_is_fetched(paying):
    client, june, fake = paying
    tool(client, june, "browser_open", url="https://shop.example/checkout")
    _, _, _, proposal = tool(client, june, "browser_pay", ref="e2", amount="42.50", currency="USD", why="Two lamps")
    fetch = june.passwords.card

    def slow(item_id, record=None):
        june.browser.help = {"reason": "person_check", "site": "shop.example"}
        return fetch(item_id, record)

    june.passwords.card = slow
    done = approve(client, proposal)
    assert done["status"] == "failed" and "while a person check is open" in done["result"] and fake.cards_filled == []


def test_a_desk_task_given_back_an_unanswered_form_stops(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url=SHOP)
    fake.signals = WIDGET  # a long form with a box to tick
    pending = tool_soon(client, june, "browser_ask_for_help", yes, note="Tick the box", reason="person_check")
    try:
        until(lambda: june.browser.state == "needs_you")
        client.portal.call(june.browser.your_input, {"type": "hand_back"})  # not ticked
        result, *_ = pending.result(timeout=5)
    finally:
        pending.cancel()
    assert result.startswith("They handed it back, but shop.example is still checking for a person. Stop")


def test_a_desk_hand_off_is_one_alert(phone, fake, now):
    state, _ = fake_browser(phone)
    run = state.tasks._new("Book a table for Friday", "local", "test-model")
    pending = phone.portal.start_task_soon(
        state._use_tool, call("browser_ask_for_help", note="Enter the code", reason="one_time_code"), "asked", yes,
        {"run": run, "task": run.task.id},
    )
    try:
        until(lambda: state.browser.state == "needs_you" and run.task.status == "needs_you")
        sweep(phone)
        sweep(phone)
        assert [p.body["aps"]["alert"]["title"] for p in fake.pushes] == ["June needs you in the browser"]  # not a second one for the task
        phone.portal.call(state.browser.your_input, {"type": "hand_back"})
        pending.result(timeout=5)
    finally:
        pending.cancel()


def test_four_desk_hand_offs_ring_three_times(phone, fake, now):
    state, _ = fake_browser(phone)
    for number in range(4):
        run = state.tasks._new(f"Task {number}", "local", "test-model")
        pending = phone.portal.start_task_soon(
            state._use_tool, call("browser_ask_for_help", note="Tick the box", reason="person_check"), "asked", yes,
            {"run": run, "task": run.task.id},
        )
        try:
            until(lambda: state.browser.state == "needs_you" and run.task.status == "needs_you")
            sweep(phone)
            sweep(phone)
            phone.portal.call(state.browser.your_input, {"type": "hand_back"})
            pending.result(timeout=5)
        finally:
            pending.cancel()
        until(lambda: not state.notifier.store.sent("card_browser"))
    titles = [p.body["aps"]["alert"]["title"] for p in fake.pushes]
    assert titles == ["June needs you in the browser"] * 3  # no task alert beside them, and the fourth waits on Today


def test_the_ceiling_counts_pushes_that_reach_you(phone, fake, now):
    browser = server_of(phone).browser

    def ask(number: int) -> None:
        browser._set("idle", None)
        until(lambda: not server_of(phone).notifier.store.sent("card_browser"))
        browser.ask_for_help(f"site{number}.example is checking for a person", "person_check", f"site{number}.example")
        sweep(phone)

    now["now"] = at(6, 50, day=3)  # quiet hours: the first waits
    ask(1)
    assert fake.pushes == []
    now["now"] = at(7, 0, day=3)
    sweep(phone)  # quiet hours end: it rings now, and counts from now
    for number, (hour, minute) in ((2, (7, 10)), (3, (7, 20)), (4, (7, 51)), (5, (8, 1))):
        now["now"] = at(hour, minute, day=3)
        ask(number)
    titles = [p.body["aps"]["alert"]["title"] for p in fake.pushes]
    assert titles == [f"site{n}.example is checking for a person" for n in (1, 2, 3, 5)]  # 7:51 had three in the hour


def test_nothing_fills_a_card_while_a_person_check_is_open(paying):
    client, june, fake = paying
    tool(client, june, "browser_open", url="https://shop.example/checkout")
    _, _, _, proposal = tool(client, june, "browser_pay", ref="e2", amount="42.50", currency="USD", why="Two lamps")
    tool(client, june, "browser_ask_for_help", note="Tick the box", reason="person_check")
    done = approve(client, proposal)
    assert done["status"] == "failed" and "while a person check is open" in done["result"]
    assert fake.cards_filled == [] and fake.clicked == []


def test_a_password_field_during_a_check_gets_a_warning(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url=SHOP)
    with client.websocket_connect("/v1/browser/live") as socket:
        socket.receive_json()
        socket.send_json({"type": "tap", "x": 640, "y": 330})
        fake.signals = page(**LONG, password=True)  # past the check, a page that asks for a password
        client.portal.call(fake.goto, "https://shop.example/login")
        while (message := socket.receive_json()).get("type") != "state" or "warning" not in message.get("help", {}):
            pass
        assert message["help"] == {"reason": "person_check", "site": "shop.example", "host": "shop.example", "done": True, "warning": "password_field"}
        fake.signals = page(**LONG)
        client.portal.call(fake.goto, "https://shop.example/menu")
        while (message := socket.receive_json()).get("type") != "state":
            pass
        assert "warning" not in message["help"]
    assert person_check.secret_field({"card": True}) == "card_field" and person_check.secret_field({}) is None


def test_typing_into_a_password_or_card_field_during_a_check_goes_nowhere(checking):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url=SHOP)
    with client.websocket_connect("/v1/browser/live") as socket:
        socket.receive_json()
        for field, warning in (("password", "password_field"), ("card", "card_field")):
            fake.focused = field  # the page put its own field in front of you
            socket.send_json({"type": "text", "text": "4242 hunter2"})
            while (message := socket.receive_json()).get("type") != "state" or message.get("help", {}).get("warning") != warning:
                pass
            assert message["help"]["reason"] == "person_check"
        fake.focused = None  # the check's own answer field
        socket.send_json({"type": "text", "text": "x7kp"})
        until(lambda: ("text", "x7kp") in fake.inputs)
    assert [entry for entry in fake.inputs if entry[0] == "text"] == [("text", "x7kp")]
    assert person_check.secret_field({"card": True}, "password") == "password_field"  # the field you're in comes first


def test_typing_into_a_password_field_goes_in_when_june_asked_you_to_sign_in(checking):
    client, june, fake = checking
    tool(client, june, "browser_open", url=SHOP)
    client.portal.call(june.browser.ask_for_help, "Sign in to shop.example", "sign_in", "shop.example")
    fake.focused = "password"
    with client.websocket_connect("/v1/browser/live") as socket:
        socket.receive_json()
        socket.send_json({"type": "text", "text": "hunter2"})
        until(lambda: ("text", "hunter2") in fake.inputs)


def test_the_push_keeps_the_site_home_when_it_is_private(checking, monkeypatch):
    client, june, fake = checking
    fake.signals = CHECK_PAGE
    tool(client, june, "browser_open", url=SHOP)
    checked = []
    monkeypatch.setattr(june.notifier, "is_private", lambda **kwargs: checked.append(kwargs.get("text", "")) or True)
    assert june.notifier.browser_note().private
    assert "shop.example is checking for a person" in checked[-1]  # the title is checked, not only the body


# --- the line that doesn't move ---

SOLVERS = re.compile(r"2captcha|anti-?captcha|capsolver|capmonster|deathbycaptcha|nopecha|captchaai", re.IGNORECASE)
DRESSING = re.compile(r"user_agent\s*=|--user-agent|add_init_script|AutomationControlled|navigator\.webdriver|stealth", re.IGNORECASE)


def test_june_never_dresses_up_her_browser_or_calls_a_solver():
    source = Path(june_server.__file__).parent
    for path in sorted(source.rglob("*.py")):
        assert not SOLVERS.search(path.read_text()), f"{path.name} names a captcha-solving service"
    for name in ("browser.py", "browser_egress.py", "rooms.py", "person_check.py"):
        assert not DRESSING.search((source / name).read_text()), f"{name} changes how June's browser looks to sites"


# --- the probe, in a real browser ---


def _chromium() -> bool:
    homes = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), os.path.expanduser("~/Library/Caches/ms-playwright"), os.path.expanduser("~/.cache/ms-playwright")]
    return any(glob.glob(os.path.join(home, "chromium_headless_shell-*")) for home in filter(None, homes))


FOCUS_FRAMES = {"https://js.stripe.com/card": '<input name="cardnumber" style="width:220px;height:32px">'}


@pytest.mark.skipif(not _chromium(), reason="Needs Playwright's headless Chromium on this machine")
@pytest.mark.timeout(120)
def test_the_field_with_the_focus_is_found_in_a_real_browser(tmp_path):
    async def scenario():
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch(headless=True)
            try:
                context = await chromium.new_context(viewport={"width": 1280, "height": 800})

                async def serve(route):  # no network
                    await route.fulfill(status=200, content_type="text/html", body=FOCUS_FRAMES.get(route.request.url, "<p>frame</p>"))

                await context.route("**/*", serve)
                tab = await context.new_page()
                await tab.set_content(
                    '<input id="answer"><input id="secret" type="password"><input id="shown" autocomplete="current-password">'
                    '<input id="dots" style="-webkit-text-security: disc"><div id="host"></div>'
                    '<iframe src="https://js.stripe.com/card" width="300" height="80"></iframe>',
                    wait_until="load",
                )
                await tab.evaluate("document.getElementById('host').attachShadow({mode: 'open'}).innerHTML = '<input type=password>'")
                backend = PlaywrightBackend(tmp_path)
                backend._context, backend._page = context, tab
                seen = {"nothing": await backend.focused_field()}
                for name in ("answer", "secret", "shown", "dots"):
                    await tab.focus(f"#{name}")
                    seen[name] = await backend.focused_field()
                await tab.locator("#host input").focus()
                seen["shadow"] = await backend.focused_field()
                await tab.frame_locator("iframe").locator("input").focus()
                seen["card"] = await backend.focused_field()
                return seen
            finally:
                await chromium.close()

    assert asyncio.run(scenario()) == {
        "nothing": None, "answer": None, "secret": "password", "shown": "password", "dots": "password", "shadow": "password", "card": "card",
    }


SYNTHETIC = """<!doctype html><title>Join</title>
<form action="/join" method="post">
  <input name="email" placeholder="Email">
  <div class="g-recaptcha" style="width:304px;height:78px">
    <iframe src="https://www.google.com/recaptcha/api2/anchor?k=test-key" width="304" height="78" style="border:0"></iframe>
    <button type="button">Audio</button>
    <textarea name="g-recaptcha-response" style="display:none">ANSWER-NEVER-READ-7731</textarea>
  </div>
  <button>Join</button>
  <button class="g-recaptcha" data-callback="send">Sign in</button>
</form>
<iframe src="https://www.google.com/recaptcha/api2/anchor?k=test-key&size=invisible" width="256" height="60"
  style="position:fixed;right:-186px;bottom:14px;border:0"></iframe>
<iframe src="https://www.google.com/recaptcha/api2/bframe?k=test-key" width="400" height="580"
  style="visibility:hidden;position:absolute;top:-10000px"></iframe>
<div id="host"></div>
<script>
  const root = document.getElementById('host').attachShadow({mode: 'closed'});
  root.innerHTML = '<iframe src="https://challenges.cloudflare.com/widget/check" width="300" height="65" style="border:0"></iframe>';
</script>"""


@pytest.mark.skipif(not _chromium(), reason="Needs Playwright's headless Chromium on this machine")
@pytest.mark.timeout(120)
def test_the_probe_sees_check_frames_and_marks_in_a_real_browser(tmp_path):
    async def scenario():
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch(headless=True)
            try:
                context = await chromium.new_context(viewport={"width": 1280, "height": 800})
                async def serve(route):  # no network: every frame gets the same tiny page from here
                    await route.fulfill(status=200, content_type="text/html", body="<p>frame</p>")

                await context.route("**/*", serve)
                tab = await context.new_page()
                await tab.set_content(SYNTHETIC, wait_until="load")
                backend = PlaywrightBackend(tmp_path)
                backend._context, backend._page = context, tab
                return await backend.probe(), await backend.read()
            finally:
                await chromium.close()

    signals, read = asyncio.run(scenario())
    assert "ANSWER-NEVER-READ-7731" not in json.dumps(signals)  # only that it's filled
    assert signals["marks"] == [] and (signals["answers"], signals["filled"]) == (1, 1)  # reCAPTCHA is found by its frame
    shown = {(f["url"], f["invisible"]) for f in signals["frames"]}
    assert ("https://www.google.com/recaptcha/api2/anchor", False) in shown  # the box
    assert ("https://challenges.cloudflare.com/widget/check", False) in shown  # inside a closed shadow root
    assert all("bframe" not in url for url, _ in shown)  # hidden above the page
    assert all("?" not in url for url, _ in shown)  # never a frame's query: keys go there
    found = find(signals, "https://shop.example/join")
    assert found == Check("widget", "shop.example", "reCAPTCHA", True)  # already answered: done, short page or not
    parts = {element["name"]: element.get("check") for element in read["elements"]}
    assert parts["Audio"] is True and parts["Join"] is False and parts["Email"] is False
    assert parts["Sign in"] is False  # a send button that carries the class of an invisible check is no check


PAYMENT_FRAMES = {  # a payment processor's frames, served from here: one with a card field, one with only a button
    "https://js.stripe.com/card": '<input autocomplete="cc-number" style="width:220px;height:32px">',
    "https://js.stripe.com/button": "<button style='width:220px;height:40px'>Pay</button>",
}


@pytest.mark.skipif(not _chromium(), reason="Needs Playwright's headless Chromium on this machine")
@pytest.mark.timeout(120)
def test_a_pay_button_is_no_card_field_but_a_card_input_is(tmp_path):
    async def scenario():
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch(headless=True)
            try:
                context = await chromium.new_context(viewport={"width": 1280, "height": 800})

                async def serve(route):  # no network
                    await route.fulfill(status=200, content_type="text/html", body=PAYMENT_FRAMES.get(route.request.url, "<p>frame</p>"))

                await context.route("**/*", serve)
                seen = {}
                for name, url in (("button", "https://js.stripe.com/button"), ("card", "https://js.stripe.com/card")):
                    tab = await context.new_page()
                    await tab.set_content(f'<p>Checkout</p><iframe src="{url}" width="300" height="80"></iframe>', wait_until="load")
                    backend = PlaywrightBackend(tmp_path)
                    backend._context, backend._page = context, tab
                    seen[name] = (await backend.probe()).get("card")
                    await tab.close()
                return seen
            finally:
                await chromium.close()

    assert asyncio.run(scenario()) == {"button": False, "card": True}

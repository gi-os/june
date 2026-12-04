"""Person checks in June's browser: a captcha, "verify you are human", a bot-check page (issue 410).

June never solves a person check and never tries to get past one. When her browser meets one, the server notices it
by itself, from the page's structure first (a visible frame from a known check service, a check's own marks in the
page) and from its words only on a short page. ``find`` sorts what it sees into:

- ``page``: the check is the page, like an interstitial in front of a site, or a check on a short page. June stops,
  and the server asks the owner to take over (``State._met_check``).
- ``widget``: a check inside a real page, usually next to a form's send button. June is told; she can't do it, and
  the server refuses her clicks and typing on it.
- ``refused``: no check, only a refusal of automated visitors. June says so and stops.

``PROBE`` runs in the page and returns only what this needs: which check marks show, how many answer fields the
checks have and how many are filled (never what is in them), the title, the start of the text, its length and how
many controls the page has. The frames come from the browser's own frame tree (``PlaywrightBackend.probe``), so a
frame inside a closed shadow root counts too.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("june.browser")

# Check services, and where their frames come from: (service, host, path prefix). A host matches its subdomains too.
SERVICES = (
    ("reCAPTCHA", "google.com", "/recaptcha/"),
    ("reCAPTCHA", "recaptcha.net", "/recaptcha/"),
    ("hCaptcha", "hcaptcha.com", ""),
    ("Cloudflare", "challenges.cloudflare.com", ""),
    ("Arkose", "arkoselabs.com", ""),
    ("Arkose", "funcaptcha.com", ""),
    ("DataDome", "captcha-delivery.com", ""),
    ("GeeTest", "geetest.com", ""),
    ("HUMAN", "px-cdn.net", ""),
    ("HUMAN", "px-cloud.net", ""),
)

# A check's own marks in the page, for checks that aren't a frame, by what they are. Only visible ones count (see
# PROBE). reCAPTCHA, hCaptcha and Turnstile are found by their frames: a site may put their class on its own send button
# (an invisible check bound to it), which is no check for a person.
MARKS = {
    "cloudflare": "#challenge-form, #challenge-stage, #challenge-running, #cf-challenge-running",
    "human": "#px-captcha",
    "aws": "#captcha-container, awswaf-captcha",
    "geetest": ".geetest_holder, .geetest_panel, .geetest_box",
    "field": "input[name*=captcha i]:not([type=hidden]), input[id*=captcha i]:not([type=hidden])",
}
MARK_SERVICE = {"cloudflare": "Cloudflare", "human": "HUMAN", "aws": "AWS", "geetest": "GeeTest"}
INTERSTITIAL = {"cloudflare"}  # marks only a page that stands in front of a site has
# Anything inside one of these is part of a check: June's clicks and typing on it are refused. A check frame's own box
# counts (a div, never a button that carries the class).
PARTS = ", ".join(["div.g-recaptcha", "div.h-captcha", "div.cf-turnstile", *MARKS.values()])
# A card number field, as checkouts mark them. A card field in a payment processor's own frame is found by its frame.
CARDS = (
    "input[autocomplete='cc-number'], input[name*='cardnumber' i], input[name*='card_number' i], input[name*='card-number' i], "
    "input[id*='cardnumber' i], input[id*='card-number' i], input[aria-label*='card number' i], input[placeholder*='card number' i]"
)
# Run in a payment processor's frame: whether a card field shows there (a pay button alone is no card field).
CARD_FIELD_SHOWN = """
() => [...document.querySelectorAll(CARDS)].some(el => {
  const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
})
""".replace("CARDS", json.dumps(CARDS))
# What you type during a person check doesn't go into one of these when it has the focus (``FOCUSED``): a password field,
# also one a "show" button turned into plain text, and any part of a card.
SECRET_PASSWORD = "input[type=password], input[autocomplete~='current-password' i], input[autocomplete~='new-password' i]"
SECRET_CARD = CARDS + (
    ", input[autocomplete*='cc-' i], input[name*='cvc' i], input[name*='cvv' i], input[id*='cvc' i], input[id*='cvv' i]"
)
# Run in a frame: the field that has the focus there, through open shadow roots. "password" or "card" for one of the
# fields above (or a text field drawn as dots), the frame element itself when the focus is in a frame inside it, ""
# for anything else. Never what's in the field.
FOCUSED = """
() => {
  let el = document.activeElement;
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  if (!el) return '';
  if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') return el;
  const dots = getComputedStyle(el).getPropertyValue('-webkit-text-security');
  if (el.matches(PASSWORD) || (el.matches('input, textarea') && dots && dots !== 'none')) return 'password';
  return el.matches(CARD) ? 'card' : '';
}
""".replace("PASSWORD", json.dumps(SECRET_PASSWORD)).replace("CARD", json.dumps(SECRET_CARD))
# Where a check puts its answer once a person has done it. Only whether one is filled is read, never what it holds.
ANSWERS = 'textarea[name^="g-recaptcha-response"], textarea[name="h-captcha-response"], input[name="cf-turnstile-response"]'

# Public suffixes of more than one label that matter often: countries' second levels, and hosting where each name under
# it is someone else's site. Not the whole public suffix list (issue 410, Left out): an unknown suffix counts as one
# label, which only joins more hosts under one site (a stricter limit), and the full host is always shown beside it.
SUFFIXES = frozenset("""
co.uk org.uk ac.uk gov.uk me.uk ltd.uk plc.uk net.uk sch.uk nhs.uk police.uk
com.au net.au org.au edu.au gov.au asn.au id.au co.nz org.nz net.nz govt.nz ac.nz school.nz
co.jp ne.jp or.jp ac.jp go.jp gr.jp ad.jp ed.jp lg.jp co.kr or.kr ne.kr go.kr ac.kr re.kr
com.cn net.cn org.cn gov.cn edu.cn com.hk org.hk gov.hk edu.hk net.hk com.tw org.tw gov.tw edu.tw net.tw
com.sg org.sg gov.sg edu.sg net.sg com.my org.my gov.my net.my edu.my co.id or.id go.id ac.id web.id
com.ph org.ph gov.ph net.ph co.th or.th go.th ac.th in.th com.vn net.vn org.vn gov.vn edu.vn
co.in net.in org.in gov.in ac.in firm.in gen.in ind.in com.pk org.pk gov.pk edu.pk net.pk
co.il org.il gov.il ac.il net.il com.tr org.tr gov.tr edu.tr net.tr com.sa org.sa gov.sa net.sa edu.sa
com.eg org.eg gov.eg edu.eg net.eg co.za org.za gov.za ac.za net.za co.ke or.ke go.ke ac.ke com.ng org.ng gov.ng edu.ng
com.br net.br org.br gov.br edu.br com.mx org.mx gob.mx edu.mx com.ar org.ar gob.ar net.ar com.co net.co org.co gov.co
com.pe org.pe gob.pe net.pe com.ua org.ua gov.ua net.ua com.pl org.pl net.pl gov.pl co.at or.at gv.at ac.at
com.es org.es gob.es nom.es edu.es
github.io gitlab.io pages.dev workers.dev vercel.app netlify.app herokuapp.com appspot.com web.app firebaseapp.com
azurewebsites.net cloudfront.net blogspot.com wordpress.com glitch.me onrender.com fly.dev ngrok.io ngrok-free.app
s3.amazonaws.com amplifyapp.com translate.goog replit.app repl.co deno.dev surge.sh neocities.org
""".split())

SHORT_TEXT = 1500  # a page with less text than this...
FEW_CONTROLS = 15  # ...and fewer controls than this is short: its words may say it's a check
MIN_WIDTH, MIN_HEIGHT = 60, 40  # a check frame smaller than this is a badge or a pixel, not something to do
MOST_SITE = 60  # characters of a site's name in a request

# What this file decides from a page can only make June stop and ask you, stop and say a site turned her away, or warn
# you: no rule here may ever let her do something she couldn't do on a page with no check. A page writes its own words
# and marks, so a rule that unlocked anything would be a key the page holds. Its verdicts are read only where June
# stops, asks, holds a site off or warns you, and never by the gate, grants, taint or autonomy:
# test_a_check_can_only_make_june_stop_and_ask pins both.
#
# Words are the weakest of the three kinds of evidence (frames, marks, words), so they count only on a short page, and only
# two ways. A check is a page that sets the visitor a test: an instruction or a question to them ("verify you are human",
# "prove you're not a robot", "make sure you're not a robot", "type the characters you see", "are you a robot?", "I'm not
# a robot"), the test at work ("checking your browser"), or a hold or slide instruction under explicit human-verification
# wording ("Human verification. Press and hold the button."). A page that reports a success ("we verified you're not a
# robot", "verification complete", "you are not a robot") never is, even beside such words: that test is over. A failure
# ("your browser could not be verified") reports nothing of the kind, so a test beside it still counts. A refusal is a page
# whose words tie it to automation ("automated requests are not allowed", "access denied for automated requests", "requests
# blocked for automated traffic", "we block bots"), or that refuses beside words calling the visitor a bot ("request
# blocked" and "we think you are a bot"), anywhere in its title or text; or one that carries a known block page's own marks
# (Cloudflare's 1020 or Ray ID, Akamai's reference number, Incapsula's incident ID). A refusal beside other words about
# bots ("Access denied. Sign in to manage your bots"), automation alone ("automated requests are welcome") and a refusal
# alone ("request blocked: your session expired") are none of these.
CHALLENGE = re.compile(
    r"\b(?:verify|confirm|prove)\s+(?:that\s+)?you(?:'re|’re|\s+are)\s+(?:a\s+)?(?:human|person|not\s+a\s+(?:robot|bot))\b"
    r"|\bverifying\s+(?:that\s+)?you(?:'re|’re|\s+are)\s+(?:a\s+)?human\b"
    r"|\b(?:make\s+sure|check)\s+(?:that\s+)?you(?:'re|’re|\s+are)\s+(?:a\s+)?(?:human|not\s+a\s+(?:robot|bot))\b"
    r"|\bi(?:'m|’m|\s+am)\s+not\s+a\s+robot\b"
    r"|\bare\s+you\s+a\s+(?:robot|human|bot)\s*\?"
    r"|\bchecking\s+(?:your\s+browser|if\s+the\s+site\s+connection\s+is\s+secure)\b"
    r"|\b(?:type|enter)\s+the\s+(?:characters|letters|text|words)\s+(?:you\s+see|shown|displayed|(?:in|from)\s+(?:the|this)\s+(?:image|picture))\b"
    r"|\bsolve\s+(?:this|the)\s+captcha\b",
    re.IGNORECASE,
)
GESTURE = re.compile(r"\b(?:press\s+(?:&|and)\s+hold|slide|drag)\b", re.IGNORECASE)  # a test only under the next words
HUMAN_VERIFICATION = re.compile(r"\bhuman\s+verification\b|\bverify\s+(?:that\s+)?you(?:'re|’re|\s+are)\b", re.IGNORECASE)
SUCCESS = re.compile(
    r"\bwe(?:'ve|’ve|\s+have)?\s+(?:successfully\s+)?verified\b"
    r"|\byou(?:'ve|’ve|\s+have)\s+been\s+verified\b"
    r"|\byou(?:'re|’re|\s+are|\s+were)\s+(?:now\s+)?verified\b"
    r"|\bsuccessfully\s+verified\b"
    r"|\bverification\s+(?:complete|completed|successful|succeeded|passed|done)\b"
    r"|\bthanks?\s+(?:you\s+)?for\s+verifying\b"
    # "you're not a robot" said as a fact, not after "make sure", "verify that" and the like
    r"|(?<!sure\s)(?<!verify\s)(?<!confirm\s)(?<!prove\s)(?<!check\s)(?<!that\s)\byou(?:'re|’re|\s+are)\s+not\s+a\s+(?:robot|bot)\b",
    re.IGNORECASE,
)
_AUTOMATION = r"(?:automated\s+(?:access|requests?|queries|traffic|browsing|tools?|programs?|clients?)|bots?|robots?|crawlers?|scrapers?)"
_REFUSED = r"(?:blocked|denied|prohibited|forbidden|not\s+(?:allowed|permitted))"
_QUALIFIER = r"(?:\s+(?:to|from|on|for|of|by|in)\s+[\w'’-]+(?:\s+[\w'’-]+){0,4}?)?"  # "to this page", "from your network"
TIED_REFUSAL = re.compile(
    rf"(?<!\bno\s)\b{_AUTOMATION}{_QUALIFIER}\s+(?:is|are|was|were|has\s+been|have\s+been)\s+{_REFUSED}\b"
    rf"|\b(?:access|requests?|entry)\s+(?:is\s+|are\s+|was\s+|were\s+|has\s+been\s+|have\s+been\s+)?{_REFUSED}\s+(?:to|for)\s+(?:all\s+)?{_AUTOMATION}\b"
    rf"|\b(?:we|this\s+site|this\s+website)\s+(?:blocks?|do(?:es)?\s+not\s+allow|don['’]t\s+allow)\s+{_AUTOMATION}\b",
    re.IGNORECASE,
)
REFUSES = re.compile(
    rf"\b(?:access|requests?|entry)\s+(?:is\s+|are\s+|was\s+|were\s+|has\s+been\s+|have\s+been\s+)?{_REFUSED}\b"
    r"|\byou(?:'ve|’ve|\s+have)\s+been\s+blocked\b",
    re.IGNORECASE,
)
VISITOR_IS_A_BOT = re.compile(
    r"\b(?:you|your\s+(?:browser|device|computer|request|traffic))\s+(?:are|is|might\s+be|may\s+be|appears?\s+to\s+be|seems?\s+to\s+be)"
    r"\s+(?:an?\s+)?(?:bot|robot|automated)\b",
    re.IGNORECASE,
)
BLOCK_PAGES = re.compile(
    r"\byou(?:'ve|’ve|\s+have)\s+been\s+blocked\b.{0,1500}\b(?:ray\s+id|cloudflare|security\s+service)\b"
    r"|\berror\s+(?:code\s*:?\s*)?1020\b"
    r"|\baccess\s+denied\b.{0,400}\breference\s+#"
    r"|\bincapsula\s+incident\b",
    re.IGNORECASE | re.DOTALL,
)


def _says_check(words: str) -> bool:
    tests = CHALLENGE.search(words) or (GESTURE.search(words) and HUMAN_VERIFICATION.search(words))
    return bool(tests) and not SUCCESS.search(words)


def _says_refused(words: str) -> bool:
    return bool(BLOCK_PAGES.search(words) or TIED_REFUSAL.search(words) or (REFUSES.search(words) and VISITOR_IS_A_BOT.search(words)))


# Run in the page. Which check marks you can see, the checks' answer fields (how many, and how many are filled), and
# how big the page is. Never what is typed anywhere, and never an answer.
PROBE = """
() => {
  const width = innerWidth;
  const shown = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width < 20 || r.height < 16 || s.visibility === 'hidden' || s.display === 'none' || Number(s.opacity) === 0) return false;
    return r.bottom > 0 && Math.min(r.right, width) - Math.max(r.left, 0) >= r.width / 2;
  };
  const marks = Object.entries(MARKS).filter(([, selector]) => [...document.querySelectorAll(selector)].some(shown)).map(([name]) => name);
  const answers = [...document.querySelectorAll(ANSWERS)];
  const text = document.body ? document.body.innerText : '';
  // Whether a password or a card field shows: never what's in it.
  const password = [...document.querySelectorAll('input[type=password]')].some(shown);
  const card = [...document.querySelectorAll(CARDS)].some(shown);
  return {
    marks, answers: answers.length, filled: answers.filter(el => !!el.value).length, password, card,
    title: (document.title || '').slice(0, 200), text: text.slice(0, 3000), length: text.length, width,
    controls: document.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link]').length,
  };
}
""".replace("MARKS", json.dumps(MARKS)).replace("ANSWERS", json.dumps(ANSWERS)).replace("CARDS", json.dumps(CARDS))


@dataclass(frozen=True)
class Check:
    kind: str  # page, widget or refused
    site: str  # the host of the page, without www.
    service: str = ""  # reCAPTCHA, Cloudflare...; "" when only its words gave it away
    answered: bool = False  # every check answer field on the page is filled: a person did it


def registered_domain(host: str) -> str:
    """The part of a host that someone registered: shop.example for pay.shop.example, shop.co.uk for www.shop.co.uk,
    someone.github.io for someone.github.io. An address that is a number is itself."""
    host = host.lower().strip(".")
    if not host or ":" in host or host.replace(".", "").isdigit():
        return host
    labels = host.split(".")
    for take in range(len(labels) - 1, 0, -1):  # the longest known suffix first
        if ".".join(labels[-take:]) in SUFFIXES:
            return ".".join(labels[-take - 1 :])
    return ".".join(labels[-2:])


def host_of(url: str) -> str:
    """A page's full host, lowercase, and a name in another script as punycode (``xn--``), as browsers write it: it is
    shown as it is, so a name can't pass for another one by its letters."""
    return _ascii((urlsplit(url).hostname or "").lower())


def _ascii(host: str) -> str:
    if host.isascii():
        return host
    labels = []
    for label in host.split("."):
        try:
            labels.append(label if label.isascii() else label.encode("idna").decode("ascii"))
        except UnicodeError:  # not a name IDNA allows: punycode all the same, never the letters
            labels.append("xn--" + label.encode("punycode").decode("ascii"))
    return ".".join(labels)


def site_of(url: str) -> str:
    """The site a request names, and the key of every limit and hold: the registered domain of the page's host, so a
    page can't rotate subdomains to ask again, and a long made-up host can't carry a message into a notification."""
    return registered_domain(host_of(url))[:MOST_SITE]


def service_of(url: str) -> str | None:
    """The check service a frame's address belongs to, or None."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    for service, name, path in SERVICES:
        if (host == name or host.endswith("." + name)) and parts.path.startswith(path):
            return service
    return None


def invisible(url: str) -> bool:
    """A frame a check service marks as invisible (a score badge that never asks anything)."""
    parts = urlsplit(url)
    return bool(re.search(r"(?:^|[?&#])size=invisible\b", f"{parts.query}#{parts.fragment}"))


def _shows(frame: dict, width: int) -> bool:
    """A check frame you can see: not marked invisible, not a badge or a pixel, not above the page, and at least half of it
    across the screen."""
    if frame.get("invisible") or service_of(str(frame.get("url", ""))) is None:
        return False
    try:
        x, y, w, h = (float(frame.get(key, 0)) for key in ("x", "y", "width", "height"))
    except (TypeError, ValueError):
        return False
    if w < MIN_WIDTH or h < MIN_HEIGHT or y + h <= 0:
        return False
    return min(x + w, width) - max(x, 0) >= w / 2


def find(signals: dict | None, url: str = "") -> Check | None:
    """Whether a page is checking for a person, from what ``PROBE`` and the frame tree saw (``Backend.probe``)."""
    if not signals:
        return None
    site = site_of(url or str(signals.get("url", "")))
    try:
        width = int(signals.get("width") or 1280)
        short = int(signals.get("length", SHORT_TEXT)) < SHORT_TEXT and int(signals.get("controls", FEW_CONTROLS)) < FEW_CONTROLS
        answers, filled = int(signals.get("answers") or 0), int(signals.get("filled") or 0)
    except (TypeError, ValueError):
        return None
    frames = [frame for frame in signals.get("frames") or [] if isinstance(frame, dict) and _shows(frame, width)]
    marks = [mark for mark in signals.get("marks") or [] if mark in MARKS]
    # Each on one line: a line break in the page (a <br>) doesn't hide words that belong together.
    words = " ".join(str(signals.get("title") or "").split()) + "\n" + " ".join(str(signals.get("text") or "").split())
    if frames or marks:
        service = service_of(str(frames[0]["url"])) if frames else MARK_SERVICE.get(marks[0], "")
        if answers > 0 and filled >= answers and not INTERSTITIAL.intersection(marks):
            # A person did it, and it waits for the form around it to be sent: whatever the page's size, June may go on.
            # A page that stands in front of a site is done only when it's gone, filled answer or not.
            return Check("widget", site, service or "", True)
        whole = short or bool(INTERSTITIAL.intersection(marks)) or _says_check(words)
        return Check("page" if whole else "widget", site, service or "")
    if short and _says_check(words):
        return Check("page", site)
    if short and _says_refused(words):
        return Check("refused", site)
    return None


def secret_field(signals: dict | None, focused: str | None = None) -> str | None:
    """What a person check never needs (``help.warning``): the field with the focus when it's a password or a card field
    (``Backend.focused_field``), or else such a field on the page now."""
    if focused in ("password", "card"):
        return f"{focused}_field"
    if not signals:
        return None
    if signals.get("password"):
        return "password_field"
    return "card_field" if signals.get("card") else None


def cleared(check: Check | None) -> bool:
    """While the owner has the browser for a check: whether the check is gone (the page moved on), or a check in a page
    now has its answer (they did it)."""
    return check is None or check.kind == "refused" or (check.kind == "widget" and check.answered)


# --- what June is told -----------------------------------------------------------------------------------------


def widget_note(check: Check) -> str:
    """The first line of a page with a check in it."""
    service = f" ({check.service})" if check.service else ""
    return (
        f"This page has a person check{service}. It's for a person: you can't do it and mustn't try, so don't click it "
        "or type into it. If you need what's behind it, ask them with browser_ask_for_help, reason person_check."
    )


def answered_note() -> str:
    """The first line of a page whose person check a person has done."""
    return "They did the person check on this page. Go on with the rest, and don't touch the check."


def asked_note(site: str) -> str:
    """In chat, after the server asked the owner to take over a page that is a check."""
    return (
        f"{site} is checking for a person, so they've been asked to take over: they have a card on Today and can do it "
        "from the app. Never try it yourself: don't click it, don't load the page again, and don't look for another way "
        "to the same page. Tell them in a few words, and don't use the browser until they hand it back."
    )


def refused_note(site: str) -> str:
    return (
        f"{site} doesn't let June's browser in. Tell them so plainly in a line: taking over wouldn't help, since it's the "
        "same browser, so they can open it in their own browser. Then stop: don't try again, and don't look for another "
        "way to the same page."
    )


def still_note(site: str) -> str:
    """A check on a site the owner was asked about a moment ago: no second request."""
    return (
        f"{site} is still checking for a person, and they've been asked already. Stop, and tell them in a line that "
        "this site needs them. Don't load it again."
    )


def usually_note(site: str, times: int, last: dt.date) -> str:
    """Before a page on a site that usually checks for a person."""
    return (
        f"({site} has checked for a person {times} times, last on {last.isoformat()}. If you need it, tell them up front "
        "that it may ask for them.)"
    )


def held_note(site: str, why: str) -> str:
    """June tried to open a site she was turned away from, or one still checking for a person, a moment ago."""
    if why == "refused":
        return f"{site} turned automated browsers away a few minutes ago. Don't try again: tell them in a line."
    return f"{site} is checking for a person and needs them. Don't load it again: tell them in a line that this site needs them."


# --- sites that usually ask ---------------------------------------------------------------------------------------

USUALLY = 2  # checks within ``RECENT_DAYS`` that make a site one that usually asks
HOSTS = re.compile(r"(?<![\w.-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?![\w-]|\.\w)", re.IGNORECASE)
RECENT_DAYS = 90
MOST_SITES = 300  # sites remembered at once: the ones that asked longest ago go first


class Sites:
    """Per site, how many times it checked for a person and the last day it did. It is browsing history (issue 410,
    security read 4), so it keeps the registered domain, a count and a date, never a path, a query or anything from a
    page. It lives in June's browser profile folder (``sites.json``, mode 600), so clearing her browser data clears it
    too; ``forget`` and ``clear`` are for a control that lets you do it from the app. A cloud model sees it only as the
    one line for a site you named yourself in your request (``State``). Nothing here tries to make a site ask less."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        # site -> (how many times, the last day, the day before that one: None until it asked twice)
        self.sites: dict[str, tuple[int, dt.date, dt.date | None]] = {}
        self._seen: tuple | None = None  # the file as last read or written here
        self._load()

    def _stat(self) -> tuple | None:
        try:
            found = self.path.stat() if self.path is not None else None
        except OSError:
            return None
        return (found.st_ino, found.st_size, found.st_mtime_ns) if found else None

    def _fresh(self) -> None:
        """Read the file again if it changed since: ``june browser forget`` and ``clear`` take effect in a running server at
        once, and nothing writes back a site they forgot."""
        if self.path is not None and self._stat() != self._seen:
            self._load()

    def _load(self) -> None:
        self.sites = {}
        self._seen = self._stat()
        path = self.path
        if path is not None and path.is_file():
            try:
                saved = json.loads(path.read_text())
                for site, entry in saved.items():
                    # Only a registered domain: never a host with more in it, a path or a query.
                    if isinstance(site, str) and site == site_of(f"https://{site}/") and isinstance(entry, dict):
                        before = entry.get("previous")
                        self.sites[site] = (
                            max(int(entry["checks"]), 1), dt.date.fromisoformat(str(entry["last"])),
                            dt.date.fromisoformat(str(before)) if before else None,
                        )  # fmt: skip
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as problem:
                log.warning("Couldn't read the sites that ask for a person: %s", type(problem).__name__)

    def checked(self, site: str, day: dt.date) -> None:
        """``site`` (a registered domain) checked for a person on ``day``."""
        site = site_of(f"https://{site}/") if site else ""
        if not site:
            return
        self._fresh()
        times, last, _ = self.sites.get(site, (0, None, None))
        self.sites[site] = (times + 1, day, last)
        if len(self.sites) > MOST_SITES:
            for old in sorted(self.sites, key=lambda name: self.sites[name][1])[: len(self.sites) - MOST_SITES]:
                del self.sites[old]
        self._save()

    def usually(self, site: str, today: dt.date) -> tuple[int, dt.date] | None:
        """How many times and when last, for a site that asked at least twice within ``RECENT_DAYS``: its last two checks
        both fall in them (one recent check beside an old one is no habit)."""
        self._fresh()
        times, last, before = self.sites.get(site, (0, today, None))
        if times < USUALLY or before is None or (today - before).days > RECENT_DAYS:
            return None
        return times, last

    def named_in(self, text: str, today: dt.date, *, names: bool = False) -> list[tuple[str, int, dt.date]]:
        """The sites that usually ask that ``text`` names. A host in it counts by its registered domain, the same as the
        limits, so www.quickbook.co.uk names quickbook.co.uk and quickbook.example.org never names quickbook.example.
        With ``names`` (the model at home only), a site's own name counts too, as a word of its own that isn't part of a
        host: "Quickbook" names quickbook.co.uk, "quickbook.io" doesn't."""
        self._fresh()
        hosts = {registered_domain(host) for host in HOSTS.findall(text or "")}
        found = []
        for site in sorted(self.sites):
            if (usual := self.usually(site, today)) is None:
                continue
            name = site.split(".")[0]
            if site in hosts or (names and len(name) >= 4 and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\w)", text or "", re.IGNORECASE)):
                found.append((site, *usual))
        return found

    def forget(self, site: str) -> None:
        """You forgot this site: nothing about it is kept."""
        self._fresh()
        if self.sites.pop(site_of(f"https://{site}/"), None) is not None:
            self._save()

    def clear(self) -> None:
        """You cleared June's browser data: nothing about any site is kept."""
        self.sites.clear()
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            part = self.path.with_suffix(".part")
            handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "w") as file:
                json.dump({
                    site: {"checks": times, "last": last.isoformat(), **({"previous": before.isoformat()} if before else {})}
                    for site, (times, last, before) in self.sites.items()
                }, file)  # fmt: skip
            os.replace(part, self.path)
            self._seen = self._stat()
        except OSError as problem:
            log.warning("Couldn't keep the sites that ask for a person: %s", type(problem).__name__)


def sites_hint(found: list[tuple[str, int, dt.date]]) -> str:
    """A line for a request that names sites that usually ask."""
    named = ", ".join(f"{site} ({times} times, last on {last.isoformat()})" for site, times, last in found[:3])
    return f"Sites in this request that usually check for a person: {named}. If you'll need one, tell them up front that it may ask for them."

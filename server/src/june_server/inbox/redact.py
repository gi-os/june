"""Account-takeover material, taken out of mail and Messages text before anything reads it.

One small function, ``redact``. It masks, with its own three markers:

- one-time codes (2FA, verification, security codes, recovery codes) with ``[sign-in code removed]``;
- password-reset, magic sign-in and account-recovery links, and any link with a long opaque token,
  with ``[sign-in link removed]``;
- a password someone's message spells out ("temporary password: ...") with ``[password removed]``.

Then the full redactor (``june_server/redact.py``) goes over the rest, so card numbers, IBANs, API keys,
tokens and private keys go too, each with that module's own marker.

It is applied where text first comes in (``InboxStore.add``, so none is ever kept), again on what is
given to the model, on what the model answers (a fact that changes under it is dropped), and on the
words of a Today card. It would rather mask too much than too little: a date or an order number is
left alone, a "zip code 94110" is not.
"""

from __future__ import annotations

import re

from ..redact import redact as _full
from ..redact import scan as _scan

CODE = "[sign-in code removed]"
LINK = "[sign-in link removed]"
PASSWORD = "[password removed]"

_MARKERS = re.compile("(" + "|".join(re.escape(marker) for marker in (CODE, LINK, PASSWORD)) + ")")

_DIGITS = r"\d(?:[ -]?\d){3,9}(?!\d)"  # 4 to 10 digits, in groups ("482 913", "482-913")
_NOT_A_DATE = r"(?!\d{4}-\d{2}-\d{2}\b)"

# "Postal code", "ZIP code" and the like name a number that is no credential.
_NOT_A_LABEL = "".join(f"(?<!{label} )" for label in ("postal", "zip", "post", "area", "country", "dialing", "promo", "discount", "coupon", "tracking", "source", "product", "item", "colour", "color"))
# "verification code: 482913", "your code is G-482913", "PIN 4829", and a code on the next line. Between the word
# and the digits there are at most 40 characters of one phrase: no sentence end (a full stop inside "example.test"
# is not one), nothing from a marker, and numbers only as part of how long the code lasts ("valid for 10 minutes")
# or of a name ("app2.example.test", "1Password"): not an option number, a floor or an order number.
_GAP = (
    r"(?:(?>"  # atomic: the first way an element matches is the only one tried, so a bad text can't make the match backtrack
    r"\d{1,3}\s?(?:minutes?|mins?|seconds?|secs?|hours?|hrs?|days?)\b"  # how long it lasts
    r"|(?<=[A-Za-z.-])\d{1,3}(?!\d)"  # a number inside a name: app2, x1.example
    r"|(?<![A-Za-z.-])\d{1,3}(?=[A-Za-z])"  # a name that starts with one: 1Password
    r"|\.(?!\s|$)"  # a full stop that is not a sentence end
    r"|[^\d.!?\[\]]"  # anything else but a number, a sentence end or a marker
    r")){0,40}?"
)
_CODE_AFTER = re.compile(
    r"(?i)(\b(?:" + _NOT_A_LABEL + r"code|passcode|pin|otp|verification|one[- ]time)\b" + _GAP + r")(?:[A-Z]-)?" + _NOT_A_DATE + r"(" + _DIGITS + r")"
)
# "482913 is your verification code", "G-482913 is your Google code"
_CODE_BEFORE = re.compile(
    r"(?i)(?:\b[A-Z]-)?" + _NOT_A_DATE + r"\b" + _DIGITS + r"(?=[^\n]{0,30}\b(?:is|as)\b[^\n]{0,25}\b(?:code|passcode|pin|otp|verification)\b)"
)
# Codes with letters: "code is A7K2-9QXM"
_CODE_WORDS = re.compile(
    r"(?i)\b(" + _NOT_A_LABEL + r"code|passcode|otp|pin|recovery key|backup code)((?:\s*(?:is|are|:|=)\s*){1,3})([A-Z0-9]{3,10}(?:-[A-Z0-9]{3,10})*)\b"
)
_PASSWORD = re.compile(r"(?i)\b((?:temporary |temp |new |initial |one[- ]time )?password\s*(?:is|:|=)\s*)(?!\[)(\S+)")
_TOTP = re.compile(r"(?i)otpauth://\S+")

_URL = re.compile(r"(?i)\bhttps?://[^\s<>\"'\])]+")
_LINK_WORDS = re.compile(
    r"reset|recover|forgot|magic|passwordless|sign-?in|log-?in|login|verif|confirm|activate|unlock|auth|token|otp|2fa|"
    r"one-?time|session|sso|invite|claim|secure|password|credential|key=|sig=|code=",
    re.IGNORECASE,
)
_OPAQUE = re.compile(r"[A-Za-z0-9_~-]{24,}")  # a long token in a path or query


def _link(match: re.Match) -> str:
    url = match.group(0)
    trail = ""
    while url and url[-1] in ".,;:!?":
        url, trail = url[:-1], url[-1] + trail
    rest = url.split("://", 1)[1]
    return (LINK if _LINK_WORDS.search(rest) or _OPAQUE.search(rest) else url) + trail


def _code_words(match: re.Match) -> str:
    # "code is Monday" is not a code: it has to hold a digit
    return match.group(0) if not any(c.isdigit() for c in match.group(3)) else f"{match.group(1)}{match.group(2)}{CODE}"


def redact(text: str) -> str:
    """The text with codes, sign-in and recovery links, and spelled-out passwords masked, and then everything
    else the full redactor knows (card numbers, keys, tokens)."""
    if not text:
        return text
    text = _TOTP.sub(LINK, text)
    text = _URL.sub(_link, text)
    text = _PASSWORD.sub(lambda m: m.group(1) + PASSWORD, text)
    text = _CODE_WORDS.sub(_code_words, text)
    text = _CODE_AFTER.sub(lambda m: m.group(1) + CODE, text)
    text = _CODE_BEFORE.sub(CODE, text)
    return _apart(text, _rest)


def redact_all(text: str) -> str:
    """``redact``, and then the full redactor's one-time code rule over the rest too. For text that goes into the wiki,
    where a masked "room 1204" costs less than a code that got through."""
    return _apart(redact(text), _full)


def _apart(text: str, mask) -> str:
    """``mask`` applied to what lies between this module's own markers, never to a marker: the full redactor would read
    "password: [password removed]" as a password again."""
    return "".join(piece if n % 2 else mask(piece) for n, piece in enumerate(_MARKERS.split(text)))


_LONG_RUN = re.compile(r"\S{1500,}")  # no word, address or key is this long: it is a blob (an inline image, a pasted dump)


def _rest(piece: str) -> str:
    """The full redactor's work on a piece, except its one-time code rule: codes in mail are this module's call (its
    rules are tuned to mail and texts, and leave "the door code is with reception, room 1204" alone)."""
    # A long run with no space in it is taken out first: the full redactor's time grows with the square of such a run.
    piece = _LONG_RUN.sub("[long text removed]", piece)
    found = _scan(piece)
    return piece if set(found.kinds) <= {"otp"} else found.text

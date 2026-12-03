"""One mail message, read for what June needs: who, when, what about, and the words.

Only the start of a message is fetched (see ``imap.py``), so a message may be cut off; this
reads what is there. The text is the new part of the message: quoted replies, signatures and
tags are left out. Nothing here changes a message or the server.
"""

from __future__ import annotations

import datetime as dt
import email
import email.header
import email.policy
import re
from dataclasses import dataclass, field
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser

MOST_TEXT = 3000

_AUTO_SENDER = re.compile(
    r"^(no-?reply|do-?not-?reply|donotreply|mailer-daemon|postmaster|notifications?|notify|alerts?|bounce[s]?|"
    r"updates?|news(letter)?|marketing|promo(tions?)?|offers|deals|digest|billing|receipts?|orders?|support|info|hello|team)\b",
    re.IGNORECASE,
)
_TRANSACTIONAL = re.compile(
    r"\b(order|receipt|invoice|shipp(?:ed|ing)|shipment|deliver(?:y|ed)|out for delivery|tracking|package|booking|"
    r"reservation|confirmation|confirmed|appointment|itinerary|statement|bill|payment|ticket|flight|renewal|due)\b",
    re.IGNORECASE,
)
_PROMOTIONAL = re.compile(
    r"\b(newsletter|unsubscribe|\d+% off|sale|deal|offer|discount|webinar|weekly digest|daily digest|promo|coupon|"
    r"limited time|don't miss|last chance|free shipping)\b",
    re.IGNORECASE,
)
_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|sv|antw)\s*:\s*)+", re.IGNORECASE)
_QUOTE_START = re.compile(
    r"^(on .{5,120} wrote:|le .{5,120} a écrit\s*:|-{2,}\s*(original message|forwarded message).*|_{5,}|from:\s.+|"
    r"sent from my .*|get outlook for .*)$",
    re.IGNORECASE,
)
_ID = re.compile(r"<[^<>\s]+>")


@dataclass
class Mail:
    message_id: str
    in_reply_to: str
    references: list[str]
    subject: str
    from_name: str
    from_addr: str
    to: list[str] = field(default_factory=list)  # addresses of everyone it went to
    to_names: list[str] = field(default_factory=list)
    date: dt.datetime | None = None
    text: str = ""
    flag: str = "person"  # person | auto | bulk


class _Text(HTMLParser):
    SKIP = {"script", "style", "head", "title"}
    BREAK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_text(markup: str) -> str:
    reader = _Text()
    try:
        reader.feed(markup)
        reader.close()
    except Exception:  # broken markup: take what was read
        pass
    return "".join(reader.parts)


def strip_subject(subject: str) -> str:
    return " ".join(_PREFIX.sub("", subject or "").split())


def new_words(text: str) -> str:
    """The part of a message its writer wrote: no quoted replies, no signature, no blank runs."""
    kept: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if _QUOTE_START.match(stripped) or stripped == "--" or stripped == "-- ":
            break
        if stripped.startswith(">"):
            continue
        kept.append(stripped)
    words = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return re.sub(r"[ \t]{2,}", " ", words)


def _body(message) -> str:
    try:
        part = message.get_body(preferencelist=("plain", "html"))
    except Exception:
        part = None
    if part is None:
        return ""
    try:
        content = part.get_content()
    except Exception:  # an odd charset or a cut-off part
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", "replace")
    return html_text(content) if part.get_content_type() == "text/html" else content


def _timestamp(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        moment = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def classify(headers: dict[str, str], from_addr: str, subject: str, text: str) -> str:
    """person, auto (a shop, a bank, a service) or bulk (a newsletter or promotion)."""
    lowered = {key.lower(): value for key, value in headers.items()}
    local = from_addr.split("@", 1)[0]
    listed = bool(lowered.get("list-unsubscribe") or lowered.get("list-id")) or lowered.get("precedence", "").lower() in {"bulk", "list", "junk"}
    machine = lowered.get("auto-submitted", "no").lower() != "no" or bool(lowered.get("x-auto-response-suppress")) or bool(_AUTO_SENDER.match(local))
    transactional = bool(_TRANSACTIONAL.search(subject))
    if listed and not transactional:
        return "bulk"
    if listed or machine:
        return "bulk" if _PROMOTIONAL.search(subject) and not transactional else "auto"
    if _PROMOTIONAL.search(subject) and not transactional and not _addressed_to_one(headers):
        return "bulk"
    return "person"


def _addressed_to_one(headers: dict[str, str]) -> bool:
    to = {key.lower(): value for key, value in headers.items()}.get("to", "")
    return len(getaddresses([to])) <= 2


def thread_root(mail: Mail) -> str:
    """What every message of a conversation shares: the first message it answers, or the message itself."""
    if mail.references:
        return mail.references[0]
    return mail.in_reply_to or mail.message_id


_NAMED = re.compile(r"\s*([^<>\r\n]*?)\s*<\s*([^<>\s@,;\"()\[\]\\]+@[^<>\s,;\"()\[\]\\]+)\s*>\s*")


def sender_of(header: str) -> tuple[str, str]:
    """The display name and address in a From header. Real mail has display names that break the rules (``Robin [Vale]``
    unquoted, with the brackets an address header sets aside): Python 3.12 read those, later patch releases of 3.14 refuse them
    and give nothing. When the library finds no address, the one in ``<angle brackets>`` after a name that holds no
    ``<`` or ``>`` is taken, and it still has to look like an address (no spaces, quotes, brackets or commas)."""
    name, address = parseaddr(header)
    if address:
        return name, address
    found = _NAMED.fullmatch(header or "")
    return (found.group(1), found.group(2)) if found else ("", "")


def _plain(value) -> str:
    """A header as it was sent, unfolded, with any encoded words (``=?utf-8?…?=``) decoded. The library's own parsed header
    (``policy.default``) rewrites an address header that breaks the rules, a name with brackets in it for one, into something else
    (``Robin, <>``); the sender and the recipients are read from what was sent."""
    try:
        return " ".join(str(email.header.make_header(email.header.decode_header(str(value)))).split())
    except Exception:  # noqa: BLE001 - a header the library can't decode: the text as it is
        return " ".join(str(value).split())


def parse(raw: bytes) -> Mail | None:
    try:
        message = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception:
        return None
    headers = {key: _plain(value) for key, value in message.raw_items()}
    name, address = sender_of(headers.get("From", ""))
    address = address.lower()
    if not address:
        return None
    try:
        subject = strip_subject(str(message.get("Subject", "") or ""))
    except Exception:
        subject = ""
    recipients = getaddresses([headers.get("To", ""), headers.get("Cc", "")])
    references = _ID.findall(headers.get("References", ""))
    reply_to = _ID.findall(headers.get("In-Reply-To", ""))
    own_id = _ID.findall(headers.get("Message-ID", ""))
    text = new_words(_body(message))[:MOST_TEXT]
    return Mail(
        message_id=own_id[0] if own_id else "",
        in_reply_to=reply_to[0] if reply_to else "",
        references=references,
        subject=subject,
        from_name=" ".join(name.split()).strip("\"' "),
        from_addr=address,
        to=[a.lower() for _, a in recipients if a],
        to_names=[" ".join(n.split()).strip("\"' ") for n, a in recipients if a],
        date=_timestamp(headers.get("Date")),
        text=text,
        flag=classify(headers, address, subject, text),
    )

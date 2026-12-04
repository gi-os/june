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
    CELL = {"td", "th"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BREAK:
            self.parts.append("\n")
        elif tag in self.CELL:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BREAK:
            self.parts.append("\n")
        elif tag in self.CELL:
            self.parts.append(" ")  # the cells of a table row are not one word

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
    return len(_pieces(to)) <= 2


def thread_root(mail: Mail) -> str:
    """What every message of a conversation shares: the first message it answers, or the message itself."""
    if mail.references:
        return mail.references[0]
    return mail.in_reply_to or mail.message_id


_LOCAL = r'(?:"(?:[^"\\]|\\.)*"|[^<>\s@,;:"()\[\]\\]+)'  # before the @: a quoted string (it may hold commas and an @) or plain characters
_ADDRESS = re.compile(_LOCAL + r"@[^<>\s@,;:\"()\[\]\\]+")  # something that looks like an address


def _read(text: str):
    """One mailbox, taken apart by its structure (quoted strings, comments, one pair of angle brackets) and not by counting
    characters: ``(name, inside the brackets, after them, comments, separators outside any of these)``, or None when it doesn't
    close properly. A quoted name or local part keeps its text exactly (spaces too); comments are set aside."""
    name: list[str] = []
    written: list[str] = []  # the part before any bracket exactly as it was written (a bare address keeps its quotes)
    angle: list[str] = []
    after: list[str] = []
    comments: list[str] = []
    seps, state, i, n = "", "name", 0, len(text)
    while i < n:
        c = text[i]
        bucket = {"name": name, "angle": angle, "after": after}[state]
        if c == '"':
            j, chunk = i + 1, []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    chunk.append(text[j + 1])
                    j += 2
                else:
                    chunk.append(text[j])
                    j += 1
            if j >= n:
                return None  # a quote that is never closed
            bucket.append('"' + text[i + 1 : j] + '"' if state == "angle" else "".join(chunk))  # a local part keeps its quotes
            if state == "name":
                written.append(text[i : j + 1])
            i = j + 1
            continue
        if c == "(":
            depth, j, chunk = 1, i + 1, []
            while j < n and depth:
                if text[j] == "\\" and j + 1 < n:
                    chunk.append(text[j + 1])
                    j += 2
                    continue
                depth += (text[j] == "(") - (text[j] == ")")
                if depth:
                    chunk.append(text[j])
                j += 1
            if depth:
                return None
            comments.append("".join(chunk))
            bucket.append(" ")  # a comment is a boundary between tokens, never glued to them (``ro(x)bin`` is not ``robin``)
            if state == "name":
                written.append(" ")
            i = j
            continue
        if c == "<":
            if state != "name":
                return None  # a second pair of brackets: a second mailbox
            state = "angle"
        elif c == ">":
            if state != "angle":
                return None
            state = "after"
        else:
            if state != "angle" and c in ",;:":
                seps += c
            bucket.append(c)
            if state == "name":
                written.append(c)
        i += 1
    if state == "angle":
        return None
    return name, angle, after, comments, seps, state == "after", written


MOST_ADDRESS = 320  # an address is at most 64 + 1 + 255 characters


def _tidy(address: str) -> str:
    """The spaces and tabs around an @ or a dot, outside a quoted local part, taken out (what a comment between address parts leaves).
    Linear: runs of spaces are made one, then the few places a space may go are cleared."""
    parts = re.split(r'("(?:[^"\\]|\\.)*")', address)
    out = []
    for part in parts:
        if not part.startswith('"'):
            part = re.sub(r"[ \t]+", " ", part)  # only a space and a tab fold a header: any other blank (a no-break space) is part of what was sent
            for around in (" @", "@ ", " .", ". "):
                part = part.replace(around, around.strip())
        out.append(part)
    return "".join(out).strip()


def _mailbox(text: str) -> tuple[str, str] | None:
    """The display name (as sent, encoded words not decoded: see ``decoded``) and address of ONE mailbox, or None.

    Read as it was sent, before anything is decoded, so no encoded word can add structure, and the same on every Python (no
    library parser: its strictness has differed between releases). The mailbox is the one inside a single pair of angle brackets
    (comments around it are fine) with nothing after it, or a bare address with comments. A comma, semicolon or colon outside
    quotes and comments makes it a list or a group: no mailbox. A name holding an ``@`` is left out of the name, never taken for
    the address. What is inside the brackets has to look like an address (a quoted local part is fine)."""
    found = _read(text)
    if found is None:
        return None
    name, angle, after, comments, seps, angled, written = found
    commas_in_the_name = False
    if seps:
        # A comma with nothing but a name before the one pair of brackets (the name "Vale, Robin" with its address in them) is a name that
        # was not quoted, not a second mailbox: there is exactly one address, in the brackets, and the name is left out
        # because it cannot be told from a list. A semicolon or colon (a group), a second mailbox after the brackets, or an
        # at sign before them is still no mailbox.
        if not (angled and set(seps) == {","} and not "".join(after).strip() and "@" not in "".join(name)):
            return None
        commas_in_the_name = True
    if angled:
        if "".join(after).strip():
            return None  # something after the mailbox: a second one, or text that isn't a comment
        address, shown = "".join(angle).strip(), "".join(name)
    else:
        address, shown = "".join(written).strip(), comments[0] if comments else ""
    if comments or " " in address:
        address = _tidy(address)  # a comment may sit next to the @ or a dot: the spaces it leaves are folding, not part of the address
    if len(address) > MOST_ADDRESS:
        return None  # no mailbox is this long once the folding is out of it: not worth reading
    if not _ADDRESS.fullmatch(address):
        return None
    shown = " ".join(shown.split())
    return ("" if "@" in shown or commas_in_the_name else shown), address


def _pieces(text: str) -> list[str]:
    """A list of mailboxes cut at the commas and semicolons that are outside quotes, comments and angle brackets."""
    pieces, current, quoted, depth, angle, i = [], [], False, 0, False, 0
    while i < len(text):
        c = text[i]
        if c == "\\" and (quoted or depth) and i + 1 < len(text):
            current.append(text[i : i + 2])
            i += 2
            continue
        if c == '"' and not depth:
            quoted = not quoted
        elif not quoted and c == "(":
            depth += 1
        elif not quoted and c == ")" and depth:
            depth -= 1
        elif not quoted and not depth and c == "<":
            angle = True
        elif not quoted and not depth and c == ">":
            angle = False
        elif c in ",;" and not (quoted or depth or angle):
            pieces.append("".join(current))
            current = []
            i += 1
            continue
        current.append(c)
        i += 1
    pieces.append("".join(current))
    return [piece for piece in pieces if not _blank(piece)]


def _blank(piece: str) -> bool:
    """Nothing but spaces and comments (what a trailing comment after the last mailbox leaves): not another mailbox."""
    found = _read(piece)
    return not piece.strip() or (found is not None and not "".join([*found[0], *found[1], *found[2]]).strip() and not found[5])


def sender_of(header: str) -> tuple[str, str]:
    """The name (as sent) and address of a From header, or ("", "") unless it names exactly one mailbox."""
    return _mailbox(header or "") or ("", "")


def recipients_of(*headers: str) -> list[tuple[str, str]]:
    """The mailboxes in To and Cc headers, each read the same way (one that doesn't read is left out)."""
    return [found for header in headers for piece in _pieces(header) if (found := _mailbox(piece))]


def _sent(value) -> str:
    """A header as the message carried it: non-ASCII bytes made back into text (the parser keeps them as surrogates, which a
    database refuses), and folding removed (a line break and its indent), with the spaces inside quotes left as they were."""
    text = str(value)
    if any("\ud800" <= ch <= "\udfff" for ch in text):
        text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return re.sub(r"\r?\n(?=[ \t])", "", text).replace("\r", "").replace("\n", " ").strip()


def decoded(text: str) -> str:
    """A display name with its encoded words (``=?utf-8?…?=``) decoded, and quotes and spaces tidied. Done after the header
    was read, never before: decoded text must not be able to add an address or a bracket."""
    try:
        text = str(email.header.make_header(email.header.decode_header(text)))
    except Exception:  # noqa: BLE001 - a name the library can't decode: the text as it is
        pass
    return " ".join(text.split()).strip("\"' ")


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
    sent = {key.title(): _sent(value) for key, value in message.raw_items() if key.lower() in ("from", "to", "cc")}
    headers.update(sent)  # who it is from and for: as it was sent, never the decoded text
    name, address = sender_of(sent.get("From", ""))
    address = address.lower()
    if not address:
        return None
    try:
        subject = strip_subject(str(message.get("Subject", "") or ""))
    except Exception:
        subject = ""
    recipients = recipients_of(sent.get("To", ""), sent.get("Cc", ""))
    references = _ID.findall(headers.get("References", ""))
    reply_to = _ID.findall(headers.get("In-Reply-To", ""))
    own_id = _ID.findall(headers.get("Message-ID", ""))
    text = new_words(_body(message))[:MOST_TEXT]
    return Mail(
        message_id=own_id[0] if own_id else "",
        in_reply_to=reply_to[0] if reply_to else "",
        references=references,
        subject=subject,
        from_name=decoded(name),
        from_addr=address,
        to=[a.lower() for _, a in recipients if a],
        to_names=[decoded(n) for n, a in recipients if a],
        date=_timestamp(headers.get("Date")),
        text=text,
        flag=classify(headers, address, subject, text),
    )

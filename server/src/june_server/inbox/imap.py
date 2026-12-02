"""Reading mail over IMAP, and only reading.

June looks at a mailbox the way a second pair of eyes would: nothing is marked read, moved,
flagged or deleted. Three things make that so, and a test checks them against a server that
writes down every command it gets:

- folders are opened read-only (``EXAMINE``), so the server refuses any change to them;
- messages are fetched with ``BODY.PEEK``, which does not set the Seen flag;
- ``Session`` has no way to send anything else: it can only list, open, search and fetch.

The connection is IMAP over TLS (``IMAP4_SSL``, with the system's certificate checks). There is
no plain IMAP and no STARTTLS.
"""

from __future__ import annotations

import datetime as dt
import imaplib
import re
import socket
import ssl
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from .accounts import Account

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
FETCH_BYTES = 60000  # the start of each message is enough: text parts come first
TIMEOUT = 60
SENT_NAMES = {"sent", "sent messages", "sent items", "sent mail", "[gmail]/sent mail", "[google mail]/sent mail", "inbox.sent"}

# What a fetch may ask for. Anything that could set a flag (a plain BODY[], RFC822) is refused here.
_SAFE_FETCH = re.compile(r"^\((UID |INTERNALDATE |BODY\.PEEK\[[^\]]*\](<\d+\.\d+>)? ?)+\)$")


class MailError(Exception):
    """Something about the mailbox, in words that are safe to show (never the password)."""

    def __init__(self, message: str, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind  # failed | sign_in


def imap_date(day: dt.date) -> str:
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year}"


def tls_connection(host: str, port: int, timeout: float = TIMEOUT) -> imaplib.IMAP4:
    return imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=timeout)


@dataclass
class Folder:
    name: str
    role: str  # inbox | sent


@dataclass
class Fetched:
    uid: int
    arrived: dt.datetime
    raw: bytes
    day: dt.date  # the date part of INTERNALDATE as the server wrote it: what SINCE and BEFORE go by


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Session:
    """A signed-in connection that can only look."""

    def __init__(self, client: imaplib.IMAP4) -> None:
        self._client = client

    def folders(self) -> list[Folder]:
        status, lines = self._client.list()
        if status != "OK":
            raise MailError("The server did not list its folders.")
        found: list[Folder] = []
        for line in lines or []:
            if not isinstance(line, bytes):
                continue
            match = re.match(rb'\((?P<flags>[^)]*)\)\s+(?:"(?P<sep>[^"]*)"|NIL)\s+(?P<name>.+)$', line)
            if not match:
                continue
            flags = match["flags"].decode("ascii", "replace").lower()
            name = match["name"].decode("utf-8", "replace").strip()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            if "\\noselect" in flags:
                continue
            if name.upper() == "INBOX":
                found.append(Folder(name, "inbox"))
            elif "\\sent" in flags or name.lower() in SENT_NAMES:
                found.append(Folder(name, "sent"))
        # Sent first: who you have written to decides which newsletters count as yours.
        sent = next((f for f in found if f.role == "sent"), None)
        inbox = next((f for f in found if f.role == "inbox"), None)
        return [f for f in (sent, inbox) if f is not None]

    def open(self, folder: str) -> str:
        """Open a folder read-only. Returns its UIDVALIDITY: if that changes, the old UIDs mean nothing."""
        status, _ = self._client.select(_quote(folder), readonly=True)
        if status != "OK":
            raise MailError(f"Could not open the folder {folder}.")
        validity = self._client.response("UIDVALIDITY")[1]
        return (validity[0].decode() if validity and validity[0] else "0")

    def search(self, since: dt.date, before: dt.date | None) -> list[int]:
        criteria = ["SINCE", imap_date(since)]
        if before is not None:
            criteria += ["BEFORE", imap_date(before)]
        status, data = self._client.uid("SEARCH", None, *criteria)
        if status != "OK":
            raise MailError("The search did not work.")
        return [int(n) for n in (data[0] or b"").split()]

    def fetch(self, uids: list[int]) -> list[Fetched]:
        if not uids:
            return []
        spec = f"(UID INTERNALDATE BODY.PEEK[]<0.{FETCH_BYTES}>)"
        assert _SAFE_FETCH.match(spec)  # nothing that could mark a message read
        status, data = self._client.uid("FETCH", ",".join(str(u) for u in uids), spec)
        if status != "OK":
            raise MailError("The messages could not be fetched.")
        found = []
        for item in data or []:
            if not isinstance(item, tuple):
                continue
            head, raw = item[0], item[1]
            uid = re.search(rb"UID (\d+)", head)
            if not uid or not isinstance(raw, bytes):
                continue
            stamp = imaplib.Internaldate2tuple(head)
            arrived = dt.datetime.fromtimestamp(time.mktime(stamp), dt.timezone.utc) if stamp else dt.datetime.now(dt.timezone.utc)
            written = re.search(rb'INTERNALDATE "\s*(\d{1,2})-([A-Za-z]{3})-(\d{4})', head)
            day = dt.date(int(written[3]), MONTHS.index(written[2].decode().title()) + 1, int(written[1])) if written else arrived.date()
            found.append(Fetched(int(uid.group(1)), arrived, raw, day))
        return found

    def close(self) -> None:
        try:
            self._client.logout()
        except Exception:  # already gone
            pass

    def abort(self) -> None:
        """Cut the connection from outside, without waiting for anything: a call blocked on it (in another thread) ends at once.
        Only the socket is shut down. Its buffered reader is not closed here, because closing it waits for the thread that is
        reading: that thread ends the session itself (``dispose``) when it wakes, so nothing blocks the caller."""
        try:
            self._client.sock.shutdown(socket.SHUT_RDWR)
        except (AttributeError, OSError):  # already gone
            pass

    def dispose(self) -> None:
        """Close the client and its socket, from the thread that was using it (never while another is reading)."""
        try:
            self._client.shutdown()
        except Exception:  # already gone
            pass

    def set_timeout(self, seconds: float) -> None:
        """No call waits longer than this for the server."""
        try:
            self._client.sock.settimeout(seconds)
        except (AttributeError, OSError):
            pass


def sign_in(account: Account, connect: Callable[[str, int], imaplib.IMAP4] = tls_connection, timeout: float | None = None) -> Session:
    """Connect and sign in. Raises ``MailError`` with a message that is safe to show. With ``timeout``, no call
    (the sign-in included) waits longer than that for the server."""
    try:
        client = connect(account.host, account.port)
    except (OSError, ssl.SSLError, imaplib.IMAP4.error) as problem:
        raise MailError(f"Could not reach {account.name}.") from problem
    if timeout:
        Session(client).set_timeout(timeout)
    try:
        client.login(account.user, account.password)
    except imaplib.IMAP4.error as problem:
        try:
            client.shutdown()
        except Exception:
            pass
        raise MailError(f"Could not sign in to {account.name}. Check the app password.", "sign_in") from problem
    except (OSError, ssl.SSLError) as problem:
        Session(client).dispose()  # a server that stopped answering: the connection is closed, not left open
        raise MailError(f"Could not reach {account.name}.") from problem
    return Session(client)


def batches(items: list[int], size: int = 20) -> Iterator[list[int]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]

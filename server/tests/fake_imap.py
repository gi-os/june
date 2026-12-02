"""A small IMAP server for tests: invented mailboxes, and a record of every command it was sent.

It speaks just enough IMAP for June's reader (LOGIN, LIST, EXAMINE, UID SEARCH, UID FETCH, LOGOUT) over a
plain socket on this machine. Anything else it was sent is written down and answered BAD, so a test can
check that June never asked for a change: no STORE, EXPUNGE, COPY, APPEND, DELETE, SELECT.
"""

from __future__ import annotations

import datetime as dt
import re
import socketserver
import threading
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import format_datetime

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def address(local: str) -> str:
    """Built here so the repo check does not take test addresses for real ones."""
    return local + "@" + "example.test"


def make_mail(sender, to, subject, body, when, message_id=None, reply_to=None, extra=None, name=None) -> bytes:
    message = EmailMessage()
    message["From"] = f"{name} <{address(sender)}>" if name else address(sender)
    message["To"] = ", ".join(address(t) for t in ([to] if isinstance(to, str) else to))
    message["Subject"] = subject
    message["Date"] = format_datetime(when)
    if message_id:
        message["Message-ID"] = f"<{message_id}>"
    if reply_to:
        message["In-Reply-To"] = f"<{reply_to}>"
        message["References"] = f"<{reply_to}>"
    for key, value in (extra or {}).items():
        message[key] = value
    message.set_content(body)
    return bytes(message)


@dataclass
class Stored:
    folder: str
    uid: int
    when: dt.datetime
    raw: bytes


class Mailbox:
    def __init__(self, user: str, password: str) -> None:
        self.user, self.password = user, password
        self.messages: list[Stored] = []
        self.commands: list[str] = []
        self.logins: int = 0
        self._lock = threading.Lock()

    def add(self, folder: str, when: dt.datetime, raw: bytes) -> int:
        uid = 1 + max((m.uid for m in self.messages if m.folder == folder), default=0)
        self.messages.append(Stored(folder, uid, when, raw))
        return uid

    def remove(self, folder: str, uid: int) -> None:
        self.messages = [m for m in self.messages if not (m.folder == folder and m.uid == uid)]

    def seen(self, command: str) -> None:
        with self._lock:
            self.commands.append(command)

    def verbs(self) -> list[str]:
        """The command names that were sent, in order, with UID commands as "UID FETCH" and so on."""
        found = []
        for line in self.commands:
            parts = line.split()
            found.append(" ".join(parts[:2]) if parts and parts[0].upper() == "UID" else parts[0].upper() if parts else "")
        return found


def _date(text: str) -> dt.date:
    day, month, year = text.split("-")
    return dt.date(int(year), MONTHS.index(month) + 1, int(day))


class _Handler(socketserver.StreamRequestHandler):
    def send(self, text: str) -> None:
        self.wfile.write(text.encode() + b"\r\n")

    def handle(self) -> None:
        box: Mailbox = self.server.box
        self.send("* OK IMAP4rev1 ready")
        folder = None
        while True:
            line = self.rfile.readline().decode(errors="replace").rstrip("\r\n")
            if not line:
                return
            tag, _, command = line.partition(" ")
            verb = command.split(" ", 1)[0].upper()
            box.seen(command if verb != "LOGIN" else "LOGIN")
            if verb == "CAPABILITY":
                self.send("* CAPABILITY IMAP4rev1")
                self.send(f"{tag} OK done")
            elif verb == "LOGIN":
                args = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', command.split(" ", 1)[1])
                user, password = [(a or b).replace('\\"', '"').replace("\\\\", "\\") for a, b in args][:2]
                if user == box.user and password == box.password:
                    box.logins += 1
                    self.send(f"{tag} OK LOGIN completed")
                else:
                    self.send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
            elif verb == "LIST":
                self.send('* LIST (\\HasNoChildren) "/" "INBOX"')
                self.send('* LIST (\\HasNoChildren \\Sent) "/" "Sent Messages"')
                self.send('* LIST (\\HasNoChildren \\Drafts) "/" "Drafts"')
                self.send('* LIST (\\HasNoChildren \\Trash) "/" "Trash"')
                self.send(f"{tag} OK done")
            elif verb == "EXAMINE":
                folder = command.split(" ", 1)[1].strip().strip('"')
                count = len([m for m in box.messages if m.folder == folder])
                self.send(f"* {count} EXISTS")
                self.send("* OK [UIDVALIDITY 7] ok")
                self.send(f"{tag} OK [READ-ONLY] EXAMINE completed")
            elif command.upper().startswith("UID SEARCH"):
                since = re.search(r"SINCE (\S+)", command)
                before = re.search(r"BEFORE (\S+)", command)
                found = [
                    m.uid for m in box.messages
                    if m.folder == folder
                    and (not since or m.when.date() >= _date(since.group(1)))
                    and (not before or m.when.date() < _date(before.group(1)))
                ]  # fmt: skip
                self.send("* SEARCH " + " ".join(str(u) for u in found))
                self.send(f"{tag} OK done")
            elif command.upper().startswith("UID FETCH"):
                wanted = {int(u) for u in command.split()[2].split(",")}
                for n, m in enumerate(box.messages, 1):
                    if m.folder != folder or m.uid not in wanted:
                        continue
                    stamp = f"{m.when.day:02d}-{MONTHS[m.when.month - 1]}-{m.when.year} {m.when:%H:%M:%S} +0000"
                    self.wfile.write(
                        f'* {n} FETCH (UID {m.uid} INTERNALDATE "{stamp}" BODY[]<0> {{{len(m.raw)}}}\r\n'.encode() + m.raw + b")\r\n"
                    )
                self.send(f"{tag} OK done")
            elif verb == "LOGOUT":
                self.send("* BYE bye")
                self.send(f"{tag} OK done")
                return
            else:
                self.send(f"{tag} BAD not supported")


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(box: Mailbox):
    """Start the server. Returns (port, stop)."""
    server = _Server(("127.0.0.1", 0), _Handler)
    server.box = box
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop() -> None:
        server.shutdown()
        server.server_close()  # the listening socket too, or it stays open until the test run ends
        thread.join(timeout=5)

    return server.server_address[1], stop

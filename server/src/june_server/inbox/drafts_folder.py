"""Putting a draft in the owner's own Drafts folder, and taking it back out (contract 0.11, "Your Drafts folder").

June's mail reader (``imap.py``) can only look: it opens folders read-only and has no way to change anything. This is
the one other thing June does to a mailbox, and it is kept apart from the reader on purpose, with two moves only:

- ``file_draft``: add one message, flagged ``\\Draft``, to the account's Drafts folder (IMAP ``APPEND``). Nothing is
  sent. Saving again takes the earlier copy out first, if it is still there.
- ``take_back``: find a copy June made by its ``Message-ID`` and delete that one message, if it is still there.
  The owner's own drafts, and anything they changed in their mail app, are never touched, and June doesn't read
  the folder back.

Only the gate carries these out (``gate.draft_to_mail`` and ``gate.draft_taken_back`` make the hands). ``MailWriter``
is what the rest of the server asks for; ``ImapDrafts`` is the real one, and a test uses a fake. A real account needs
an app password that may write (the same one the reader uses) and, on Gmail, IMAP turned on.
"""

from __future__ import annotations

import imaplib
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import format_datetime
from typing import Protocol

from .. import clock
from .accounts import Account, MailAccounts
from .imap import MailError, tls_connection

# Folder names that mean "Drafts" when the server doesn't flag one.
DRAFTS_NAMES = {"drafts", "draft", "[gmail]/drafts", "[google mail]/drafts", "inbox.drafts", "drafts messages"}
MESSAGE_ID_DOMAIN = "draft.june.invalid"  # ``.invalid`` never resolves: nothing can reply to it by accident


@dataclass(frozen=True)
class Copy:
    """Where a saved draft is, enough to find and remove it again. Holds no password and no text."""

    account: str  # Account.id
    folder: str
    message_id: str


class MailWriter(Protocol):
    """What the server asks of a mailbox for drafts."""

    def accounts(self) -> list[str]: ...

    def file_draft(self, draft_id: str, to: list[str], subject: str, text: str, *, account: str | None = None, replace: Copy | None = None) -> Copy: ...

    def take_back(self, copy: Copy) -> bool: ...


def message_id(draft_id: str) -> str:
    """A fresh Message-ID for a copy: a new one each time, so an old copy is never mistaken for the new one."""
    return f"<{draft_id}.{secrets.token_hex(6)}@{MESSAGE_ID_DOMAIN}>"


def build(account: Account | None, to: list[str], subject: str, text: str, ident: str) -> bytes:
    """The draft as a message. ``From`` is the account's address when its user name is one; no ``Bcc``, no
    attachments, no tracking, and a ``X-June-Draft`` header saying what it is."""
    message = EmailMessage()
    if account is not None and "@" in account.user:
        message["From"] = account.user
    if to:
        message["To"] = ", ".join(to)
    message["Subject"] = subject
    message["Date"] = format_datetime(clock.now())
    message["Message-ID"] = ident
    message["X-June-Draft"] = "yes"
    message.set_content(text)
    return bytes(message)


class ImapDrafts:
    """The real writer: IMAP over TLS, as the reader signs in (``Account``), with ``APPEND`` and one-message delete."""

    def __init__(self, accounts: MailAccounts, connect: Callable[[str, int], imaplib.IMAP4] = tls_connection) -> None:
        self._accounts = accounts
        self._connect = connect

    def accounts(self) -> list[str]:
        return [account.id for account in self._accounts.all()]

    def _account(self, wanted: str | None) -> Account:
        found = self._accounts.all()
        chosen = next((a for a in found if a.id == wanted), None) if wanted else None
        chosen = chosen or (found[0] if found else None)
        if chosen is None:
            raise MailError("No mail account is connected, so there is nowhere to save the draft.")
        return chosen

    def _client(self, account: Account) -> imaplib.IMAP4:
        try:
            client = self._connect(account.host, account.port)
        except (OSError, imaplib.IMAP4.error) as problem:
            raise MailError(f"Could not reach {account.name}.") from problem
        try:
            client.login(account.user, account.password)
        except imaplib.IMAP4.error as problem:
            _close(client)
            raise MailError(f"Could not sign in to {account.name}. Check the app password.", "sign_in") from problem
        return client

    @staticmethod
    def drafts_folder(client: imaplib.IMAP4) -> str:
        status, lines = client.list()
        if status != "OK":
            raise MailError("The mail server did not list its folders.")
        named = ""
        for line in lines or []:
            if not isinstance(line, bytes):
                continue
            match = re.match(rb'\((?P<flags>[^)]*)\)\s+(?:"(?P<sep>[^"]*)"|NIL)\s+(?P<name>.+)$', line)
            if not match:
                continue
            name = match["name"].decode("utf-8", "replace").strip()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            if b"\\drafts" in match["flags"].lower():
                return name
            if not named and name.lower() in DRAFTS_NAMES:
                named = name
        if not named:
            raise MailError("This mail account has no Drafts folder to save into.")
        return named

    def file_draft(self, draft_id: str, to: list[str], subject: str, text: str, *, account: str | None = None, replace: Copy | None = None) -> Copy:
        chosen = self._account(account)
        client = self._client(chosen)
        try:
            folder = self.drafts_folder(client)
            if replace is not None and replace.account == chosen.id:
                self._delete(client, replace.folder, replace.message_id)
            ident = message_id(draft_id)
            raw = build(chosen, to, subject, text, ident)
            status, _ = client.append(_quote(folder), "(\\Draft \\Seen)", imaplib.Time2Internaldate(time.time()), raw)
            if status != "OK":
                raise MailError("The mail server did not take the draft.")
            return Copy(chosen.id, folder, ident)
        except imaplib.IMAP4.error as problem:
            raise MailError("The mail server refused the draft.") from problem
        finally:
            _close(client)

    def take_back(self, copy: Copy) -> bool:
        chosen = next((a for a in self._accounts.all() if a.id == copy.account), None)
        if chosen is None:
            return False
        client = self._client(chosen)
        try:
            return self._delete(client, copy.folder, copy.message_id)
        except imaplib.IMAP4.error as problem:
            raise MailError("The mail server refused to remove the draft.") from problem
        finally:
            _close(client)

    @staticmethod
    def _delete(client: imaplib.IMAP4, folder: str, ident: str) -> bool:
        """Delete the one message with this Message-ID, if it is there. Returns whether it was."""
        status, _ = client.select(_quote(folder))
        if status != "OK":
            return False
        status, data = client.uid("SEARCH", None, "HEADER", "Message-ID", _quote(ident))
        uids = (data[0] or b"").split() if status == "OK" and data else []
        if not uids:
            return False
        for uid in uids:
            client.uid("STORE", uid.decode(), "+FLAGS", "(\\Deleted)")
        if "UIDPLUS" in getattr(client, "capabilities", ()):
            client.uid("EXPUNGE", ",".join(u.decode() for u in uids))  # only these: never what the owner marked themselves
        return True


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _close(client: imaplib.IMAP4) -> None:
    try:
        client.logout()
    except Exception:  # already gone
        pass

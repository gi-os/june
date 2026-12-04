"""Putting a draft in the owner's own Drafts folder, and taking it back out (contract 0.11, "Your Drafts folder").

June's mail reader (``imap.py``) can only look: it opens folders read-only and has no way to change anything. This is
the one other thing June does to a mailbox, and it is kept apart from the reader on purpose, with two moves only:

- ``file_draft``: add one message, flagged ``\\Draft``, to the account's Drafts folder (IMAP ``APPEND``). Nothing is
  sent. Saving again takes the earlier copy out first, if it is still there.
- ``remove_copy``: find a copy June made by its ``Message-ID`` and delete that one message, if it is still there.
  The owner's own drafts, and anything they changed in their mail app, are never touched, and June doesn't read
  the folder back.

Only the gate carries these out (``gate.draft_to_mail`` and ``gate.draft_taken_back`` make the hands). ``MailWriter``
is what the rest of the server asks for; ``ImapDrafts`` is the real one, and a test uses a fake. A real account needs
an app password that may write (the same one the reader uses) and, on Gmail, IMAP turned on.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import logging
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

log = logging.getLogger("june.drafts")

# Folder names that mean "Drafts" when the server doesn't flag one.
DRAFTS_NAMES = {"drafts", "draft", "[gmail]/drafts", "[google mail]/drafts", "inbox.drafts", "drafts messages"}
MESSAGE_ID_DOMAIN = "draft.june.invalid"  # ``.invalid`` never resolves: nothing can reply to it by accident


@dataclass(frozen=True)
class Copy:
    """Where a saved draft is, enough to find and remove it again. Holds no password and no text."""

    account: str  # Account.id
    folder: str
    message_id: str
    digest: str = ""  # a fingerprint of the words June put in, to tell a copy the owner has since edited from hers


class MailWriter(Protocol):
    """What the server asks of a mailbox for drafts."""

    def accounts(self) -> list[str]: ...

    def file_draft(
        self, draft_id: str, to: list[str], subject: str, text: str, *, account: str | None = None, replace: Copy | None = None,
        reply: str | None = None,
    ) -> Copy: ...

    def remove_copy(self, copy: Copy) -> str: ...


def fingerprint(text: str) -> str:
    """The words of a draft with its white space made plain, as a short hash: a mail app may re-wrap or re-encode a body."""
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:32]


def message_id(draft_id: str) -> str:
    """A fresh Message-ID for a copy: a new one each time, so an old copy is never mistaken for the new one."""
    return f"<{draft_id}.{secrets.token_hex(6)}@{MESSAGE_ID_DOMAIN}>"


def build(account: Account | None, to: list[str], subject: str, text: str, ident: str, reply: str | None = None) -> bytes:
    """The draft as a message. ``From`` is the account's address when its user name is one; no ``Bcc``, no
    attachments, no tracking, and a ``X-June-Draft`` header saying what it is. ``reply`` is the Message-ID of the mail it
    answers: ``In-Reply-To`` and ``References`` name it, so their mail app puts the draft under that mail."""
    message = EmailMessage()
    if account is not None and "@" in account.user:
        message["From"] = account.user
    if to:
        message["To"] = ", ".join(to)
    message["Subject"] = subject
    message["Date"] = format_datetime(clock.now())
    message["Message-ID"] = ident
    if reply:
        message["In-Reply-To"] = reply
        message["References"] = reply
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

    def file_draft(
        self, draft_id: str, to: list[str], subject: str, text: str, *, account: str | None = None, replace: Copy | None = None,
        reply: str | None = None,
    ) -> Copy:
        chosen = self._account(replace.account if replace is not None else account)
        client = self._client(chosen)
        try:
            folder = self.drafts_folder(client)
            ident = message_id(draft_id)
            raw = build(chosen, to, subject, text, ident, reply)
            status, _ = client.append(_quote(folder), "(\\Draft \\Seen)", imaplib.Time2Internaldate(time.time()), raw)
            if status != "OK":
                raise MailError("The mail server did not take the draft.")
            # The new copy is in: only now does the old one go, so a refusal never leaves the owner with neither. If the
            # old one can't be removed, both stay rather than losing either.
            if replace is not None and replace.account == chosen.id:
                try:
                    self._delete(client, replace.folder, replace.message_id, replace.digest)
                except (MailError, imaplib.IMAP4.error):
                    log.info("The earlier copy of a draft could not be removed")
            return Copy(chosen.id, folder, ident, fingerprint(text))
        except imaplib.IMAP4.error as problem:
            raise MailError("The mail server refused the draft.") from problem
        finally:
            _close(client)

    def remove_copy(self, copy: Copy) -> str:
        """Take June's copy out. ``removed``, ``gone`` (it was already not there) or ``changed`` (the owner edited it in
        their mail app, so June leaves it). A mailbox that refuses, or can't be searched, raises ``MailError``: the copy
        may still be there, so June keeps pointing at it."""
        chosen = next((a for a in self._accounts.all() if a.id == copy.account), None)
        if chosen is None:
            raise MailError("That mail account isn't connected any more, so the copy can't be removed from here.")
        client = self._client(chosen)
        try:
            return self._delete(client, copy.folder, copy.message_id, copy.digest)
        except imaplib.IMAP4.error as problem:
            raise MailError("The mail server refused to remove the draft.") from problem
        finally:
            _close(client)

    @staticmethod
    def _delete(client: imaplib.IMAP4, folder: str, ident: str, digest: str = "") -> str:
        """Delete the one message with this Message-ID, if it is there and still has the words June put in. Returns
        ``removed``, ``gone`` or ``changed``. Raises ``MailError`` when the server refuses a step: an answer other than
        "nothing there" must never read as "gone"."""
        status, _ = client.select(_quote(folder))
        if status != "OK":
            raise MailError("The mail server would not open the Drafts folder.")
        status, data = client.uid("SEARCH", None, "HEADER", "Message-ID", _quote(ident))
        if status != "OK":
            raise MailError("The mail server could not search the Drafts folder.")
        uids = (data[0] or b"").split() if data else []
        if not uids:
            return "gone"
        if digest and not all(_same_words(client, uid.decode(), digest) for uid in uids):
            return "changed"  # a mail app can keep the Message-ID through an edit: that message is the owner's now
        for uid in uids:
            status, _ = client.uid("STORE", uid.decode(), "+FLAGS", "(\\Deleted)")
            if status != "OK":
                raise MailError("The mail server would not remove the draft.")
        if "UIDPLUS" in getattr(client, "capabilities", ()):
            client.uid("EXPUNGE", ",".join(u.decode() for u in uids))  # only these: never what the owner marked themselves
        return "removed"


def _same_words(client: imaplib.IMAP4, uid: str, digest: str) -> bool:
    """Whether the message still says what June put in it. A message that can't be read counts as changed."""
    status, data = client.uid("FETCH", uid, "(BODY.PEEK[])")
    if status != "OK":
        raise MailError("The mail server could not read the draft.")
    raw = next((part[1] for part in data or [] if isinstance(part, tuple) and isinstance(part[1], bytes)), b"")
    try:
        body = email.message_from_bytes(raw, policy=email.policy.default).get_body(preferencelist=("plain",))
        return body is not None and fingerprint(body.get_content()) == digest
    except (LookupError, ValueError):
        return False


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _close(client: imaplib.IMAP4) -> None:
    try:
        client.logout()
    except Exception:  # already gone
        pass

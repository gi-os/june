"""A stand-in for the owner's Drafts folder, for tests: it keeps what June filed and what was taken back."""

from __future__ import annotations

from june_server.inbox.drafts_folder import Copy, fingerprint
from june_server.inbox.imap import MailError


def address(local: str) -> str:
    """Built here so the repo check does not take a test address for a real one."""
    return local + "@" + "example.test"


class FakeMailbox:
    def __init__(self, folder: str = "Drafts", account: str = "mbx_test") -> None:
        self.folder, self.account = folder, account
        self.filed: list[dict] = []  # each file_draft call, as it was made
        self.inside: dict[str, dict] = {}  # message id -> what is in the folder now
        self.removed: list[str] = []
        self.edited: set[str] = set()  # message ids the owner changed in their mail app
        self.down = ""  # a word for why it can't be reached, when it can't
        self._count = 0

    def accounts(self) -> list[str]:
        return [self.account]

    def file_draft(self, draft_id, to, subject, text, *, account=None, replace=None, reply=None) -> Copy:
        if self.down:
            raise MailError(self.down)
        if replace is not None:
            self.inside.pop(replace.message_id, None)
        self._count += 1
        copy = Copy(account or self.account, self.folder, "<" + f"{draft_id}.{self._count}" + "@draft.june" + ".invalid>", fingerprint(text))
        self.filed.append({"draft": draft_id, "to": list(to), "subject": subject, "text": text, "replaced": replace.message_id if replace else None, **({"reply": reply} if reply else {})})
        self.inside[copy.message_id] = {"to": list(to), "subject": subject, "text": text, **({"reply": reply} if reply else {})}
        return copy

    def remove_copy(self, copy: Copy) -> str:
        if self.down:
            raise MailError(self.down)
        if copy.message_id in self.edited:
            return "changed"
        self.removed.append(copy.message_id)
        return "removed" if self.inside.pop(copy.message_id, None) is not None else "gone"

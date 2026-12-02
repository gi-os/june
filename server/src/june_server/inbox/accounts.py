"""Mail accounts and the one-time links that add them.

The accounts, with their app passwords, are in ``<data_dir>/secrets/mail.json``: the folder is
mode 700 and the file mode 600, written in a way that never shows the file wider than that.
The password is read only to sign in. It is never logged, never in a response, and not in
what ``repr`` shows. Disconnecting mail deletes the file.

A link that opens the sign-in page works for a few minutes and only with the token in it. The
token is in the part of the address after ``#``, so it never reaches a log, and it is
replaced each time it is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

PRESETS = {
    "gmail": ("Gmail", "imap.gmail.com", 993),
    "icloud": ("iCloud", "imap.mail.me.com", 993),
    "fastmail": ("Fastmail", "imap.fastmail.com", 993),
}
LINK_MINUTES = 15
MOST_TRIES = 5


@dataclass(frozen=True)
class Account:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    label: str = ""

    @property
    def id(self) -> str:
        return "mbx_" + hashlib.sha256(f"{self.host.lower()}:{self.user.lower()}".encode()).hexdigest()[:10]

    @property
    def name(self) -> str:
        """What to call it on screen: the provider's name, or the host. Never the address or the password."""
        return self.label or self.host

    def __str__(self) -> str:
        return f"Account({self.id}, {self.host})"


class MailAccounts:
    def __init__(self, data_dir: Path) -> None:
        self.folder = data_dir / "secrets"
        self.path = self.folder / "mail.json"
        self._lock = threading.Lock()

    def all(self) -> list[Account]:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        found = []
        for record in saved.get("accounts", []) if isinstance(saved, dict) else []:
            try:
                found.append(
                    Account(
                        host=str(record["host"]),
                        port=int(record.get("port", 993)),
                        user=str(record["user"]),
                        password=str(record["password"]),
                        label=str(record.get("label", "")),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        return found

    def add(self, account: Account) -> None:
        """Keep an account, replacing one for the same host and user."""
        with self._lock:
            kept = [a for a in self.all() if a.id != account.id] + [account]
            self._write(kept)

    def remove_all(self) -> None:
        with self._lock:
            self.path.unlink(missing_ok=True)

    def _write(self, accounts: list[Account]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.folder, 0o700)
        body = json.dumps(
            {
                "accounts": [
                    {"host": a.host, "port": a.port, "user": a.user, "password": a.password, "label": a.label}
                    for a in accounts
                ]
            },
            indent=1,
        )
        scratch = self.path.with_suffix(".tmp")
        # Created mode 600 from the start, so the password is never in a file others can read.
        descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.chmod(scratch, 0o600)
        scratch.replace(self.path)


class Links:
    """Tokens for the sign-in page. In memory only: after a restart you ask for a new link."""

    def __init__(self, now=time.monotonic) -> None:
        self._now = now
        self._tokens: dict[str, tuple[float, int]] = {}  # token -> (expires, tries)
        self._lock = threading.Lock()

    def mint(self) -> str:
        with self._lock:
            self._sweep()
            token = secrets.token_urlsafe(32)
            self._tokens[token] = (self._now() + LINK_MINUTES * 60, 0)
            return token

    def _sweep(self) -> None:
        now = self._now()
        for token in [t for t, (expires, _) in self._tokens.items() if expires <= now]:
            del self._tokens[token]

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self._lock:
            self._sweep()
            found = next((t for t in self._tokens if secrets.compare_digest(t, token)), None)
            return found is not None

    def active(self) -> bool:
        """Is any link still good? The phone shows mail as connecting while one is."""
        with self._lock:
            self._sweep()
            return bool(self._tokens)

    def clear(self) -> None:
        with self._lock:
            self._tokens.clear()

    def failed(self, token: str) -> None:
        """A try that did not work. After a few, the token is gone."""
        with self._lock:
            for known in list(self._tokens):
                if secrets.compare_digest(known, token):
                    expires, tries = self._tokens[known]
                    if tries + 1 >= MOST_TRIES:
                        del self._tokens[known]
                    else:
                        self._tokens[known] = (expires, tries + 1)

    def spend(self, token: str) -> str | None:
        """The token worked: it is used up, and a new one comes back for adding another account.
        None if the link was taken back (or ran out) in the meantime."""
        with self._lock:
            self._sweep()
            found = [known for known in self._tokens if secrets.compare_digest(known, token)]
            if not found:
                return None
            for known in found:
                del self._tokens[known]
            fresh = secrets.token_urlsafe(32)
            self._tokens[fresh] = (self._now() + LINK_MINUTES * 60, 0)
            return fresh

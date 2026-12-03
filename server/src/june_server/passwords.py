"""Sign-ins with Bitwarden, without June's model ever seeing a password.

June looks up which accounts the vault has for a site (names only), asks you
on an approval card, and only then reads the password, in this process, to
fill it straight into the page. The password is never logged, never put in a
prompt or a chat message, and never kept after the fill.

The vault is unlocked by you, on the home server, with Bitwarden's command-line
tool; the session key it prints goes in a file only your user can read:

    bw unlock --raw > ~/june-data/secrets/bw_session && chmod 600 ~/june-data/secrets/bw_session

Without that file (or without ``bw``), sign-ins say they aren't set up.

With Keys on (``[zones] keys_socket``, see ``server/docs/zones.md``), the vault and its session are not in
this process at all: ``open_vault`` gives a ``KeysVault`` with the same calls, which asks Keys, and Keys
gives a password or a card only for a fill the gate approved (``GateRecord``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from june_keys.client import KeysClient, KeysError

SYNC_EVERY = 3600.0
CARD_ITEM = 3  # Bitwarden's item type for a payment card


def _host(uri: str) -> str:
    uri = str(uri or "").strip()
    if uri and "://" not in uri:
        uri = "https://" + uri
    return (urlsplit(uri).hostname or "").lower().removeprefix("www.")


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    username: str


@dataclass(frozen=True)
class Card:
    """A card saved in the vault, as June may know it: never the number, only its last four digits."""

    id: str
    name: str
    brand: str
    last4: str

    @property
    def shown(self) -> str:
        return f"{self.brand or 'Card'} ending {self.last4}"


class PasswordsUnavailable(Exception):
    """Bitwarden isn't set up or locked; the message says which, for the model."""


@dataclass(frozen=True)
class GateRecord:
    """The gate's check that let a fill happen: its line in the audit log (``Decision.id``), the approval,
    the page it was approved for, and the amount for a card. Keys checks it; the vault in this process
    has nothing to check it against and leaves it."""

    seq: int
    approval: str = ""
    site: str = ""
    cost: str = ""

    def sent(self) -> dict:
        return {"seq": self.seq, "approval": self.approval}


class Bitwarden:
    def __init__(self, session_file: Path, program: str = "bw") -> None:
        self.session_file = session_file
        self.program = shutil.which(program) or shutil.which(program, path="/opt/homebrew/bin:/usr/local/bin")
        self._synced = 0.0

    def _session(self) -> str:
        if not self.program:
            raise PasswordsUnavailable("Bitwarden's command-line tool isn't installed on the home server.")
        try:
            if self.session_file.stat().st_mode & 0o077:
                raise PasswordsUnavailable("The Bitwarden session file can be read by other users. Make it private (chmod 600).")
            session = self.session_file.read_text().strip()
        except OSError:
            raise PasswordsUnavailable("Bitwarden is locked. Unlock it on the home server.") from None
        if not session:
            raise PasswordsUnavailable("Bitwarden is locked. Unlock it on the home server.")
        return session

    def _run(self, *args: str) -> str:
        env = {**os.environ, "BW_SESSION": self._session(), "BITWARDENCLI_APPDATA_DIR": os.environ.get("BITWARDENCLI_APPDATA_DIR", "")}
        env = {k: v for k, v in env.items() if v}
        done = subprocess.run([self.program, *args, "--nointeraction"], env=env, capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            # Never pass on what bw printed: it can echo what it was asked for.
            raise PasswordsUnavailable("Bitwarden didn't answer. It may be locked again.")
        return done.stdout

    def _sync(self) -> None:
        if time.monotonic() - self._synced > SYNC_EVERY:
            try:
                self._run("sync")
                self._synced = time.monotonic()
            except PasswordsUnavailable:
                pass  # an old copy of the vault is still worth trying

    def accounts(self, site: str) -> list[Account]:
        """The vault's logins for a sign-in page, by its origin and path (never its query, which can hold
        tokens): names and user names only. Bitwarden applies each login's own match rule."""
        self._sync()
        items = json.loads(self._run("list", "items", "--url", site) or "[]")
        page = _host(site)
        found = []
        for item in items:
            login = item.get("login") or {}
            # Only logins saved for this very site: Bitwarden's default rule would also offer one saved
            # for a parent domain on any of its subdomains, which someone else may run.
            if not any(_host(entry.get("uri", "")) == page for entry in login.get("uris") or []):
                continue
            found.append(Account(id=str(item.get("id", "")), name=str(item.get("name", ""))[:80], username=str(login.get("username") or "")[:120]))
        return [account for account in found if account.id]

    def cards(self) -> list[Card]:
        """The vault's saved cards: names, brands and last four digits only."""
        self._sync()
        found = []
        for item in json.loads(self._run("list", "items") or "[]"):
            if item.get("type") != CARD_ITEM:
                continue
            card = item.get("card") or {}
            digits = "".join(ch for ch in str(card.get("number") or "") if ch.isdigit())
            if len(digits) < 12 or not item.get("id"):
                continue
            found.append(Card(id=str(item["id"]), name=str(item.get("name", ""))[:60], brand=str(card.get("brand") or "")[:20], last4=digits[-4:]))
        return found

    def card(self, item_id: str, record: GateRecord | None = None) -> dict:
        """The card itself, for filling a checkout: number, name, exp_month, exp_year, code.
        Callers fill it into the page and drop it; it never goes to a model or a log."""
        card = (json.loads(self._run("get", "item", item_id) or "{}")).get("card") or {}
        number = "".join(ch for ch in str(card.get("number") or "") if ch.isdigit())
        if len(number) < 12:
            raise PasswordsUnavailable("That card has no number saved.")
        return {
            "number": number,
            "name": str(card.get("cardholderName") or ""),
            "exp_month": str(card.get("expMonth") or "").strip(),
            "exp_year": str(card.get("expYear") or "").strip(),
            "code": str(card.get("code") or "").strip(),
        }

    def password(self, account_id: str, record: GateRecord | None = None) -> str:
        """The password itself, for filling. Callers fill it and drop it."""
        item = json.loads(self._run("get", "item", account_id) or "{}")
        password = ((item.get("login") or {}).get("password")) or ""
        if not password:
            raise PasswordsUnavailable("That login has no password saved.")
        return password


class KeysVault:
    """The vault through Keys, with the calls ``Bitwarden`` has. A password or a card needs the gate's record."""

    def __init__(self, client: KeysClient) -> None:
        self.client = client

    def _ask(self, call, *args):
        try:
            return call(*args)
        except KeysError as problem:
            raise PasswordsUnavailable(str(problem)) from None

    def accounts(self, site: str) -> list[Account]:
        found = self._ask(self.client.accounts, site)
        return [Account(id=str(a.get("id", "")), name=str(a.get("name", ""))[:80], username=str(a.get("username") or "")[:120]) for a in found if a.get("id")]

    def cards(self) -> list[Card]:
        found = self._ask(self.client.cards)
        return [Card(id=str(c.get("id", "")), name=str(c.get("name", ""))[:60], brand=str(c.get("brand") or "")[:20], last4=str(c.get("last4") or "")[-4:]) for c in found if c.get("id")]

    def password(self, account_id: str, record: GateRecord | None = None) -> str:
        password = self._ask(self.client.password, account_id, record.site if record else "", record.sent() if record else None)
        if not password:
            raise PasswordsUnavailable("That login has no password saved.")
        return password

    def card(self, item_id: str, record: GateRecord | None = None) -> dict:
        details = self._ask(self.client.card, item_id, record.site if record else "", record.cost if record else "", record.sent() if record else None)
        if len("".join(ch for ch in str(details.get("number") or "") if ch.isdigit())) < 12:
            raise PasswordsUnavailable("That card has no number saved.")
        return details


def open_vault(settings) -> Bitwarden | KeysVault:
    """The vault June's sign-ins and checkouts use, chosen at start-up: Keys when ``[zones] keys_socket`` is
    set, else Bitwarden in this process with the session in ``<data_dir>/secrets/bw_session``."""
    from .zones import load

    zones = load(settings)
    if zones.keys_socket is not None:
        return KeysVault(KeysClient(zones.keys_socket))
    return Bitwarden(settings.server.data_dir / "secrets" / "bw_session")

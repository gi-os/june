"""Keys' side of Outlook (issue 391): the work account's tokens live here, and Core never holds them.

Core starts the sign-in and keeps the PKCE verifier until the code comes back. Then it hands Keys the code and the
verifier, and Keys trades them at Microsoft and checks the answer (``june_keys.microsoft.refuses``). From then on Core
asks Keys for Graph reads (``GET`` on the read paths only), and Keys puts the token on, refreshing it when it has less
than five minutes left.

Keys' part of the rule in ``june_server.outlook.service`` (what happens in which order), with the epoch Core sends:

- **Held and aside.** The tokens Graph reads use are *held* (``secrets/outlook.json``). A trade's tokens are put
  *aside* (``secrets/outlook.aside.json``) with the trade's epoch, and become held only when Core *commits* that epoch,
  which Core does only while the epoch is still its current one. A sign-in Core drops is *discarded* from aside, so it
  never replaces the tokens in use.
- **Never backwards.** A trade or commit under an older epoch than what Keys holds or has aside is refused: an old
  sign-in can't replace a newer one.
- **A clear carries the epoch of the disconnect that asked for it,** and removes what Keys holds or has aside at that
  epoch or older, never anything newer. A disconnect that reaches Keys late removes the stale tokens it was meant for
  and leaves a later sign-in alone.
- One lock covers trading, committing, discarding, refreshing and clearing.
- Which account it is, and whether the owner approved it, is Core's to decide (the pin is the client id, the tenant and
  ``sub``, and ``sub`` differs per client id). Keys checks the answer against the pin Core sends, and doesn't compare
  accounts itself.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .microsoft import MicrosoftError, code_form, post_token, refresh_form, refuses

REFRESH_BEFORE = 300.0
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_EPOCH_MOST = 2**63


def _epoch(body: dict | None) -> int:
    value = (body or {}).get("epoch")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < _EPOCH_MOST:
        raise MicrosoftError("refused", "request")
    return value


def _at(kept: dict | None) -> int:
    """The epoch tokens were kept under (0 for any kept before epochs: older than every sign-in)."""
    value = (kept or {}).get("epoch")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class OutlookTokens:
    def __init__(self, secrets: Path, connect: Callable, now: Callable[[], float] = time.time) -> None:
        self.path = secrets / "outlook.json"  # held: what Graph reads use
        self.aside = secrets / "outlook.aside.json"  # a trade waiting for Core's commit
        self.connect = connect  # a connection to a Microsoft host (``Keys.upstream``)
        self._now = now
        self._lock = threading.Lock()

    @staticmethod
    def _read(path: Path) -> dict | None:
        try:
            kept = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        return kept if isinstance(kept, dict) and kept.get("refresh_token") and kept.get("client_id") else None

    def _load(self) -> dict | None:
        return self._read(self.path)

    @staticmethod
    def _write(path: Path, kept: dict) -> None:
        temporary = path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(kept, handle)
        os.replace(temporary, path)

    def _save(self, kept: dict) -> None:
        self._write(self.path, kept)

    def _newest(self) -> int:
        return max(_at(self._load()), _at(self._read(self.aside)))

    def signed_in(self) -> bool:
        return self._load() is not None

    # --- a sign-in: trade, then commit (or discard) ---

    def trade(self, body: dict) -> dict:
        """Trade a sign-in's code and put the tokens aside. ``body``: ``client_id``, ``authority`` (a tenant id, or empty
        for the first sign-in), ``code``, ``verifier``, ``epoch`` (the one Core started the sign-in under), and what the
        answer must match: ``tenant`` (the config's) and ``pin`` ([tenant, user])."""
        client_id, authority = str(body.get("client_id") or "").lower(), str(body.get("authority") or "").lower()
        code, verifier = body.get("code"), body.get("verifier")
        tenant, pin, epoch = str(body.get("tenant") or "").lower(), body.get("pin"), _epoch(body)
        if not _ID.fullmatch(client_id) or (authority and not _ID.fullmatch(authority)) or (tenant and not _ID.fullmatch(tenant)):
            raise MicrosoftError("refused", "request")
        if not isinstance(code, str) or not code or len(code) > 4096 or not isinstance(verifier, str) or not 43 <= len(verifier) <= 128:
            raise MicrosoftError("refused", "request")
        if pin is not None and not (isinstance(pin, list) and len(pin) == 2 and all(isinstance(p, str) and p for p in pin)):
            raise MicrosoftError("refused", "request")
        with self._lock:
            if self._newest() > epoch:
                raise MicrosoftError("refused", "stale")  # a newer sign-in is here: an older one never replaces it
            found = post_token(code_form(client_id, code, verifier), authority or None, self.connect)
            if why := refuses(found, client_id, tenant=tenant, pin=tuple(pin) if pin else None, first=True):
                raise MicrosoftError("refused", why)
            self._write(self.aside, {
                "client_id": client_id, "refresh_token": found.refresh_token, "access_token": found.access_token,
                "expires_at": self._now() + found.expires_in, "tenant": found.tenant, "user": found.user, "epoch": epoch,
            })
        return {"tenant": found.tenant, "user": found.user}

    def commit(self, body: dict) -> bool:
        """Core took the sign-in at this epoch: its tokens become the ones in use. False, and nothing changes, when they
        aren't aside any more (a disconnect's clear came first) or something newer is held."""
        epoch = _epoch(body)
        with self._lock:
            aside = self._read(self.aside)
            if aside is None or _at(aside) != epoch or _at(self._load()) > epoch:
                return False
            os.replace(self.aside, self.path)
            return True

    def discard(self, body: dict) -> bool:
        """Core dropped the sign-in at this epoch: its tokens, if still aside, go. What is held is never touched."""
        epoch = _epoch(body)
        with self._lock:
            if _at(self._read(self.aside)) != epoch:
                return False
            self.aside.unlink(missing_ok=True)
            return True

    def clear(self, body: dict) -> bool:
        """A disconnect at this epoch: what is held or aside at that epoch or older goes, never anything newer. Says
        whether anything went."""
        epoch = _epoch(body)
        gone = False
        with self._lock:
            for path in (self.path, self.aside):
                try:
                    kept = json.loads(path.read_text())
                except (OSError, ValueError):
                    continue
                if _at(kept if isinstance(kept, dict) else None) <= epoch:
                    path.unlink(missing_ok=True)
                    gone = True
        return gone

    # --- the token in use ---

    def token(self, fresh: bool = False) -> str:
        """A working access token for Graph, refreshed when it has less than five minutes left (or ``fresh``: Graph
        turned the last one down). One refresh at a time; the rotated refresh token is saved before the access token is used."""
        with self._lock:
            kept = self._load()
            if kept is None:
                raise MicrosoftError("sign_in", "signed_out")
            if kept.get("dead"):
                raise MicrosoftError("sign_in", "signed_out")  # Microsoft said so already: only a new sign-in helps
            if not fresh and kept.get("access_token") and float(kept.get("expires_at") or 0) - self._now() > REFRESH_BEFORE:
                return str(kept["access_token"])
            try:
                found = post_token(refresh_form(kept["client_id"], kept["refresh_token"]), kept["tenant"], self.connect)
            except MicrosoftError as problem:
                if problem.kind != "later":
                    self._save({**kept, "access_token": "", "expires_at": 0, "dead": True})
                raise
            if why := refuses(found, kept["client_id"], pin=(kept["tenant"], kept["user"]), first=False):
                self._save({**kept, "access_token": "", "expires_at": 0, "dead": True})
                raise MicrosoftError("refused", why)
            self._save({
                **kept, "refresh_token": found.refresh_token or kept["refresh_token"], "access_token": found.access_token,
                "expires_at": self._now() + found.expires_in,
            })
            return found.access_token

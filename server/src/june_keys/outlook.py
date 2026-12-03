"""Keys' side of Outlook (issue 391): the work account's tokens live here, and Core never holds them.

Core starts the sign-in and keeps the PKCE verifier until the code comes back. Then it hands Keys the code and the
verifier, and Keys trades them at Microsoft, checks the answer (``june_keys.microsoft.refuses``) and keeps the tokens
in its own ``secrets/outlook.json``. From then on Core asks Keys for Graph reads (``GET`` on the read paths only), and
Keys puts the token on, refreshing it when it has less than five minutes left.

One lock covers trading, refreshing and clearing, so a disconnect that comes while Microsoft answers is done after the
answer is saved, never before: the tokens can't come back once cleared. Each trade carries the sign-in id Core gave it,
and a clear can name one: then only that sign-in's tokens go, so a late clean-up for an old sign-in never deletes a
newer one. A trade never replaces another account's tokens: that account has to be cleared first.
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
_SIGN_IN = re.compile(r"[0-9a-f]{16}")


class OutlookTokens:
    def __init__(self, secrets: Path, connect: Callable, now: Callable[[], float] = time.time) -> None:
        self.path = secrets / "outlook.json"
        self.connect = connect  # a connection to a Microsoft host (``Keys.upstream``)
        self._now = now
        self._lock = threading.Lock()

    def _load(self) -> dict | None:
        try:
            kept = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        return kept if isinstance(kept, dict) and kept.get("refresh_token") and kept.get("client_id") else None

    def _save(self, kept: dict) -> None:
        temporary = self.path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(kept, handle)
        os.replace(temporary, self.path)

    def signed_in(self) -> bool:
        return self._load() is not None

    def trade(self, body: dict) -> dict:
        """Trade a sign-in's code. ``body``: ``client_id``, ``authority`` (a tenant id, or empty for the first sign-in),
        ``code``, ``verifier``, ``sign_in`` (Core's id for this sign-in), and what the answer must match: ``tenant``
        (the config's) and ``pin`` ([tenant, user]). The account whose tokens Keys holds now must match too."""
        client_id, authority = str(body.get("client_id") or "").lower(), str(body.get("authority") or "").lower()
        code, verifier = body.get("code"), body.get("verifier")
        tenant, pin, sign_in = str(body.get("tenant") or "").lower(), body.get("pin"), str(body.get("sign_in") or "")
        if not _SIGN_IN.fullmatch(sign_in):
            raise MicrosoftError("refused", "request")
        if not _ID.fullmatch(client_id) or (authority and not _ID.fullmatch(authority)) or (tenant and not _ID.fullmatch(tenant)):
            raise MicrosoftError("refused", "request")
        if not isinstance(code, str) or not code or len(code) > 4096 or not isinstance(verifier, str) or not 43 <= len(verifier) <= 128:
            raise MicrosoftError("refused", "request")
        if pin is not None and not (isinstance(pin, list) and len(pin) == 2 and all(isinstance(p, str) and p for p in pin)):
            raise MicrosoftError("refused", "request")
        with self._lock:
            found = post_token(code_form(client_id, code, verifier), authority or None, self.connect)
            if why := refuses(found, client_id, tenant=tenant, pin=tuple(pin) if pin else None, first=True):
                raise MicrosoftError("refused", why)
            held = self._load()
            if held is not None and (held.get("tenant"), held.get("user")) != (found.tenant, found.user):
                raise MicrosoftError("refused", "account")  # another account's tokens are here: never replaced, only cleared
            self._save({
                "client_id": client_id, "refresh_token": found.refresh_token, "access_token": found.access_token,
                "expires_at": self._now() + found.expires_in, "tenant": found.tenant, "user": found.user, "sign_in": sign_in,
            })
        return {"tenant": found.tenant, "user": found.user}

    def clear(self, body: dict | None = None) -> bool:
        """Delete the tokens: all of them, or with ``sign_in`` in ``body`` only that sign-in's. Says whether it deleted any."""
        wanted = (body or {}).get("sign_in")
        with self._lock:
            held = self._load()
            if held is None or (wanted is not None and held.get("sign_in") != wanted):
                return False
            self.path.unlink(missing_ok=True)
            return True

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

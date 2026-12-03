"""Core's side of Keys: the same few requests, over the socket. Standard library only."""

from __future__ import annotations

import http.client
from pathlib import Path
from typing import Any

from . import wire


class KeysError(Exception):
    """Keys said no, or didn't answer. The message is plain and never holds a secret."""

    def __init__(self, message: str, status: int = 0, kind: str = "", code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind  # for Outlook: sign_in, later or refused (see june_keys.microsoft)
        self.code = code


class KeysClient:
    def __init__(self, socket_path: str | Path, timeout: float = 60.0) -> None:
        self.socket = Path(socket_path)
        self.timeout = timeout

    def _ask(self, method: str, route: str, body: dict | None = None) -> tuple[Any, int | None]:
        try:
            status, value, uid = wire.call(self.socket, method, route, body, self.timeout)
        except wire.Unreachable:
            raise KeysError("June's keys don't answer. Check that the Keys service runs on the home server.") from None
        if status != 200:
            said = value if isinstance(value, dict) else {}
            raise KeysError(str(said.get("error") or "June's keys said no."), status, str(said.get("kind") or ""), str(said.get("code") or ""))
        return value, uid

    def status(self) -> tuple[dict, int | None]:
        """What Keys has set up, and the user id it runs as."""
        value, uid = self._ask("GET", "/status")
        return (value if isinstance(value, dict) else {}), uid

    def accounts(self, site: str) -> list[dict]:
        value, _ = self._ask("POST", "/accounts", {"site": site})
        return list(value.get("accounts") or [])

    def cards(self) -> list[dict]:
        value, _ = self._ask("POST", "/cards", {})
        return list(value.get("cards") or [])

    def password(self, account: str, site: str, record: dict | None) -> str:
        value, _ = self._ask("POST", "/login", {"site": site, "account": account, "record": record})
        return str(value.get("password") or "")

    def card(self, card: str, origin: str, cost: str, record: dict | None) -> dict:
        value, _ = self._ask("POST", "/card", {"card": card, "origin": origin, "cost": cost, "record": record})
        found = value.get("card")
        return found if isinstance(found, dict) else {}

    def forward(self, name: str, method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, bytes]:
        """One request through Keys to the service a named key is for. For a quick check; Claude itself
        goes through ``claude.py``, which streams."""
        import json

        connection = wire.UnixConnection(self.socket, self.timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            sent = {"content-type": "application/json", **(headers or {})} if data is not None else dict(headers or {})
            connection.request(method, f"/forward/{name}{path}", body=data, headers=sent)
            response = connection.getresponse()
            return response.status, response.read(1_000_000)
        except OSError:
            raise KeysError("June's keys don't answer. Check that the Keys service runs on the home server.") from None
        finally:
            connection.close()

    # --- Outlook (june_keys.outlook): Keys holds the tokens, Core never sees them ---

    def outlook_trade(
        self, client_id: str, authority: str | None, code: str, verifier: str, tenant: str, pin: tuple[str, str] | None, epoch: int,
    ) -> dict:
        """Hand Keys a sign-in's code and PKCE verifier, with the epoch it started under. Answers the tenant and user it signed in as."""
        value, _ = self._ask("POST", "/outlook/trade", {
            "client_id": client_id, "authority": authority or "", "code": code, "verifier": verifier, "tenant": tenant,
            "pin": list(pin) if pin else None, "epoch": epoch,
        })
        return value if isinstance(value, dict) else {}

    def outlook_check(self) -> None:
        """That Keys has a working token (refreshed if it had to be). Never the token."""
        self._ask("POST", "/outlook/check", {})

    def outlook_commit(self, epoch: int) -> bool:
        """Put the tokens traded at ``epoch`` in use. False when they aren't aside any more (a disconnect came first)."""
        value, _ = self._ask("POST", "/outlook/commit", {"epoch": epoch})
        return bool(isinstance(value, dict) and value.get("committed"))

    def outlook_discard(self, epoch: int) -> bool:
        """Drop the tokens traded at ``epoch``, if still aside. Tokens in use are never touched."""
        value, _ = self._ask("POST", "/outlook/discard", {"epoch": epoch})
        return bool(isinstance(value, dict) and value.get("discarded"))

    def outlook_clear(self, epoch: int) -> bool:
        """A disconnect at ``epoch``: Keys removes what it holds at that epoch or older, never anything newer."""
        value, _ = self._ask("POST", "/outlook/clear", {"epoch": epoch})
        return bool(isinstance(value, dict) and value.get("cleared"))

    def outlook_get(self, target: str, headers: dict | None = None, most: int = 8_000_000) -> tuple[int, dict, bytes]:
        """One Graph read through Keys: (status, the answer's headers, at most ``most`` bytes of its body)."""
        import json

        connection = wire.UnixConnection(self.socket, self.timeout)
        try:
            connection.request("GET", "/outlook/graph" + target, headers={**(headers or {}), "x-june-most": str(most)})
            response = connection.getresponse()
            kept = {name.lower(): value for name, value in response.getheaders()}
            raw = response.read(most)
            if response.status >= 400 and kept.get("content-type", "").startswith("application/json"):
                try:
                    said = json.loads(raw)
                except ValueError:
                    said = None
                if isinstance(said, dict) and said.get("kind") in ("sign_in", "later", "refused"):  # Keys' own answer, not Graph's
                    raise KeysError(str(said.get("error") or "June's keys said no."), response.status, said["kind"], str(said.get("code") or ""))
            return response.status, kept, raw
        except (OSError, http.client.HTTPException):
            raise KeysError("June's keys don't answer. Check that the Keys service runs on the home server.") from None
        finally:
            connection.close()

"""Core's side of Keys: the same few requests, over the socket. Standard library only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import wire


class KeysError(Exception):
    """Keys said no, or didn't answer. The message is plain and never holds a secret."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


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
            said = value.get("error") if isinstance(value, dict) else None
            raise KeysError(str(said or "June's keys said no."), status)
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

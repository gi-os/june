"""Where the account's tokens are kept: ``<data_dir>/secrets/outlook.json``, with June's other secrets.

The folder is 700 and the file 600, written whole (``mcp_signin.write_private``). On the home server ``secrets/`` is
the folder kept out of backups. A refresh token for a work mailbox is the most valuable thing on that machine, so it
is never logged, never in a response and never in ``repr``. When Keys is on, the tokens are in Keys instead
(``june_keys.outlook``), and the two token fields here stay empty.

What is kept besides the tokens: the client id they were given to (tokens for another client are never used), the
pinned tenant and user (their ids stay in this file), which sign-in this is, and whether the owner approved it.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..mcp_signin import write_private


@dataclass(frozen=True)
class Saved:
    refresh_token: str = field(repr=False)
    access_token: str = field(repr=False)
    expires_at: float  # wall-clock seconds
    tenant: str = field(repr=False)
    user: str = field(repr=False)
    sign_in: str
    approved: bool = False
    label: str = ""
    covers: int = 0  # what the owner's OK was for (``service.COVERS``): 0 is 0.7.0's, to stay signed in and read nothing


class Vault:
    def __init__(self, path: Path, client_id: str) -> None:
        self.path = path
        self.client_id = client_id

    def load(self) -> Saved | None:
        try:
            kept = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(kept, dict) or kept.get("client_id") != self.client_id:
            return None  # given to another client (or not June's): never used
        try:
            return Saved(
                refresh_token=str(kept["refresh_token"]), access_token=str(kept.get("access_token") or ""),
                expires_at=float(kept.get("expires_at") or 0), tenant=str(kept["tenant"]), user=str(kept["user"]),
                sign_in=str(kept["sign_in"]), approved=kept.get("approved") is True, label=str(kept.get("label") or "")[:40],
                covers=kept["covers"] if type(kept.get("covers")) is int else 0,
            )
        except (KeyError, TypeError, ValueError):
            return None

    def save(self, saved: Saved) -> None:
        write_private(self.path, json.dumps({
            "client_id": self.client_id, "refresh_token": saved.refresh_token, "access_token": saved.access_token,
            "expires_at": saved.expires_at, "tenant": saved.tenant, "user": saved.user, "sign_in": saved.sign_in,
            "approved": saved.approved, "label": saved.label, "covers": saved.covers,
        }))

    def update(self, **changes) -> Saved | None:
        saved = self.load()
        if saved is None:
            return None
        saved = replace(saved, **changes)
        self.save(saved)
        return saved

    @staticmethod
    def new_sign_in() -> str:
        return secrets.token_hex(8)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)

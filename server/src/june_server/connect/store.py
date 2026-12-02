"""What Claude may do here: the apps that registered, the connections you approved, and their tokens.

Only a hash of each token is kept, like device tokens, in ``<data_dir>/connect/access.json``
(never committed, readable only by the server's user). The file is read again whenever it
changes on disk, so ``june-server connections revoke`` takes effect in a running server at once.

A connection is one approval on your phone. Revoking it ends its access token and its
refresh token together. Every change is read, made and written under a lock that holds across
processes, so a server write can never put back a connection that was just revoked.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from mcp.server.auth.provider import AccessToken, RefreshToken
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

try:  # one writer across processes too, where the system can lock a file
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

log = logging.getLogger("june.connect")

ACCESS_SECONDS = 60 * 60
REFRESH_SECONDS = 60 * 60 * 24 * 60
SCOPE = "june"


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Connections:
    def __init__(self, folder: Path, now: Callable[[], float] = time.time) -> None:
        self._path = folder / "access.json"
        self._now = now
        self._lock = threading.RLock()
        self._seen: int | None = None
        self._data: dict = {}
        self._load()

    # --- the file ---

    def _load(self) -> None:
        self._data = {"clients": {}, "connections": {}, "access": {}, "refresh": {}}
        try:
            self._seen = self._path.stat().st_mtime_ns
            saved = json.loads(self._path.read_text())
            if not isinstance(saved, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            self._seen = None
            return
        except (OSError, ValueError):
            # Unreadable: nothing is trusted, and the next save starts a clean file.
            log.warning("%s cannot be read, so no Claude connection is trusted. Connect again.", self._path)
            return
        for key in self._data:
            if isinstance(saved.get(key), dict):
                self._data[key] = saved[key]

    def _fresh(self) -> None:
        try:
            changed = self._path.stat().st_mtime_ns != self._seen
        except FileNotFoundError:
            changed = self._seen is not None
        if changed:
            self._load()

    def _save(self) -> None:
        now = self._now()
        for kind in ("access", "refresh"):
            self._data[kind] = {key: item for key, item in self._data[kind].items() if item["expires_at"] > now}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        scratch = self._path.with_suffix(".tmp")
        scratch.write_text(json.dumps(self._data, indent=1))
        os.chmod(scratch, 0o600)
        scratch.replace(self._path)
        self._seen = self._path.stat().st_mtime_ns

    @contextmanager
    def _changing(self) -> Iterator[None]:
        """Start a change: lock out other threads and other processes, and read the file as it is now."""
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._path.with_suffix(".lock"), "w") as lock:
                if fcntl:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                self._fresh()
                yield

    # --- apps that registered ---

    def add_client(self, info: OAuthClientInformationFull) -> None:
        with self._changing():
            self._data["clients"][info.client_id] = info.model_dump(mode="json", exclude_none=True)
            self._save()

    def client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._lock:
            self._fresh()
            saved = self._data["clients"].get(client_id)
            return OAuthClientInformationFull.model_validate(saved) if saved else None

    def client_count(self) -> int:
        with self._lock:
            self._fresh()
            return len(self._data["clients"])

    def forget_idle_clients(self, older_than: float) -> None:
        """Drop apps that registered but never got an approval, once they are old enough."""
        with self._changing():
            used = {link["client_id"] for link in self._data["connections"].values()}
            old = self._now() - older_than
            idle = [
                client_id
                for client_id, saved in self._data["clients"].items()
                if client_id not in used and saved.get("client_id_issued_at", 0) < old
            ]
            for client_id in idle:
                del self._data["clients"][client_id]
            if idle:
                self._save()

    # --- connections and tokens ---

    def connect(self, client_id: str, name: str) -> str:
        """A new connection, once you have approved it."""
        with self._changing():
            connection_id = "con_" + secrets.token_hex(4)
            self._data["connections"][connection_id] = {"client_id": client_id, "name": name, "created": int(self._now())}
            self._save()
            return connection_id

    def issue(self, connection_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        """A new access token and refresh token for a connection. ``KeyError`` if it was revoked."""
        with self._changing():
            if connection_id not in self._data["connections"]:
                raise KeyError(connection_id)  # revoked while this was under way
            access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            now = self._now()
            self._data["access"][digest(access)] = {
                "connection": connection_id,
                "scopes": scopes,
                "resource": resource,
                "expires_at": int(now) + ACCESS_SECONDS,
            }
            self._data["refresh"][digest(refresh)] = {
                "connection": connection_id,
                "scopes": scopes,
                "resource": resource,
                "expires_at": int(now) + REFRESH_SECONDS,
            }
            self._save()
            return OAuthToken(access_token=access, expires_in=ACCESS_SECONDS, scope=" ".join(scopes), refresh_token=refresh)

    def access(self, token: str) -> AccessToken | None:
        with self._lock:
            self._fresh()
            found = self._data["access"].get(digest(token))
            link = self._data["connections"].get(found["connection"]) if found else None
            if not found or not link or found["expires_at"] <= self._now():
                return None
            return AccessToken(
                token="",  # the token itself is never kept, not even in memory after this call
                client_id=link["client_id"],
                scopes=found["scopes"],
                expires_at=found["expires_at"],
                resource=found["resource"],
                subject=found["connection"],
                claims={"name": link["name"]},
            )

    def refresh(self, token: str) -> RefreshToken | None:
        with self._lock:
            self._fresh()
            found = self._data["refresh"].get(digest(token))
            link = self._data["connections"].get(found["connection"]) if found else None
            if not found or not link or found["expires_at"] <= self._now():
                return None
            return RefreshToken(
                token=token,
                client_id=link["client_id"],
                scopes=found["scopes"],
                expires_at=found["expires_at"],
                resource=found["resource"],
                subject=found["connection"],
            )

    def drop_refresh(self, token: str) -> None:
        with self._changing():
            if self._data["refresh"].pop(digest(token), None) is not None:
                self._save()

    def revoke(self, connection_id: str) -> bool:
        """End a connection and every token it holds. They stop working at once."""
        with self._changing():
            if self._data["connections"].pop(connection_id, None) is None:
                return False
            for kind in ("access", "refresh"):
                self._data[kind] = {k: v for k, v in self._data[kind].items() if v["connection"] != connection_id}
            self._save()
            return True

    def connections(self) -> list[dict]:
        """For the owner: each connection's id, name and when it was approved. Never a token."""
        with self._lock:
            self._fresh()
            return [{"id": key, **link} for key, link in self._data["connections"].items()]

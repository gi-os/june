"""What Claude may do here: the apps that registered, the connections you approved, and their tokens.

Only a hash of each token is kept, like device tokens, in ``<data_dir>/connect/access.json``
(never committed, readable only by the server's user). The file is read again whenever it
changes on disk, so ``june-server connections revoke`` takes effect in a running server at once.

A connection is one approval on your phone. It is a device in the contract's sense (0.10: scope
``mcp``, ``via: "sign_in"``), so its id starts with ``dev_`` and ``Devices`` lists and removes it
with the phones. Revoking it ends its access token and its
refresh token together. Every change is read, made and written under a lock that holds across
processes, so a server write can never put back a connection that was just revoked.

Adding an app is closed unless you open it, the way pairing is. ``june connections open`` writes
``<data_dir>/connect/registration.json`` with an end time, ten minutes away. While it is open a new
app may register and start a sign-in; it closes again when it runs out, when ``june connections
close`` is run, or as soon as an app that had no connection is connected. An app that already has a
connection can sign in again while it is closed, and doing so while it is open leaves it open.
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
from urllib.parse import urlsplit

from mcp.server.auth.provider import AccessToken, RefreshToken
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

try:  # one writer across processes too, where the system can lock a file
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

from ..home import write_private

log = logging.getLogger("june.connect")

ACCESS_SECONDS = 60 * 60
# Each refresh gives a new refresh token with a fresh lifetime, and an app refreshes every hour it is in use, so this
# is how long a connection may sit unused. Two weeks lets a weekly user carry on without a new approval, and means a
# copied refresh token is good for two weeks at most, not two months. Past it, the app asks for a new approval.
REFRESH_SECONDS = 60 * 60 * 24 * 14
REGISTRATION_SECONDS = 10 * 60  # how long `june connections open` lets a new app in
REGISTRATION_FILE = "registration.json"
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

    # --- the window for adding an app, written by `june connections open` and read by the server ---

    def open_registration(self, seconds: int = REGISTRATION_SECONDS) -> float:
        """Let new apps register for ``seconds``, replacing any window that is open. Returns when it closes."""
        until = self._now() + seconds
        write_private(self._path.parent / REGISTRATION_FILE, json.dumps({"until": until}))
        return until

    def close_registration(self) -> None:
        (self._path.parent / REGISTRATION_FILE).unlink(missing_ok=True)

    def registration_until(self) -> float | None:
        """When the open window closes, or None when adding an app is closed."""
        try:
            until = float(json.loads((self._path.parent / REGISTRATION_FILE).read_text())["until"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return until if self._now() < until else None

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

    def has_connection(self, client_id: str) -> bool:
        """True if you approved this app and have not ended that connection."""
        with self._lock:
            self._fresh()
            return any(link["client_id"] == client_id for link in self._data["connections"].values())

    def as_devices(self) -> None:
        """Connections made before they were devices had ids starting ``con_``: give them ``dev_`` ids."""
        if not self._path.exists():
            return
        with self._changing():
            old = [key for key in self._data["connections"] if key.startswith("con_")]
            renamed = {key: "dev_" + key.removeprefix("con_") for key in old}
            for key, new in renamed.items():
                self._data["connections"][new] = self._data["connections"].pop(key)
            for kind in ("access", "refresh"):
                for item in self._data[kind].values():
                    item["connection"] = renamed.get(item["connection"], item["connection"])
            if renamed:
                self._save()

    def cap_refresh(self, seconds: int = REFRESH_SECONDS) -> None:
        """No refresh token lasts longer than ``seconds`` from now: tokens made under a longer lifetime are cut down."""
        if not self._path.exists():
            return
        with self._changing():
            latest = int(self._now()) + seconds
            longer = [item for item in self._data["refresh"].values() if item["expires_at"] > latest]
            for item in longer:
                item["expires_at"] = latest
            if longer:
                self._save()

    def forget_idle_clients(self, older_than: float) -> None:
        """Drop apps that registered but never got an approval, once they are old enough."""
        if not self._path.exists():
            return  # nothing registered yet: no file, and no lock file, is made for nothing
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
        """A new connection, once you have approved it. An app that had none uses up the window for adding one;
        an app signing in again leaves it as it is."""
        with self._changing():
            new = not any(link["client_id"] == client_id for link in self._data["connections"].values())
            connection_id = "dev_" + secrets.token_hex(4)  # a device, listed and removed with the phones
            self._data["connections"][connection_id] = {"client_id": client_id, "name": name, "created": int(self._now())}
            self._save()
            if new:
                self.close_registration()
        return connection_id

    def issue(self, connection_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        """A new access token and refresh token for a connection. ``KeyError`` if it was revoked."""
        with self._changing():
            if connection_id not in self._data["connections"]:
                raise KeyError(connection_id)  # revoked while this was under way
            access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            now = self._now()
            self._data["connections"][connection_id]["last_used"] = int(now)  # an app in use refreshes every hour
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
        """For the owner: each connection's id, name, when it was approved and last used, and the origins its
        sign-in may return to (``https://claude.ai``). Never a token."""
        with self._lock:
            self._fresh()
            found = []
            for key, link in self._data["connections"].items():
                client = self._data["clients"].get(link["client_id"]) or {}
                origins = list(dict.fromkeys(_origin(str(uri)) for uri in client.get("redirect_uris") or []))
                found.append({"id": key, **link, "returns_to": origins})
            return found


def _origin(uri: str) -> str:
    """Where a redirect address returns to, without its path: ``https://claude.ai``, ``http://localhost:3118``."""
    parts = urlsplit(uri)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}" if parts.netloc else f"{parts.scheme}:"

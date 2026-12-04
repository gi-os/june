"""The web client's sign-ins and challenges (contract 0.11, Web client, The session).

A browser holds no device token. It holds a cookie, ``__Host-june``, and the server keeps only a hash of it, in
``<data_dir>/web/sessions.json``, with the device it belongs to, when it signed in and when it was last used. A
session ends 30 days after sign-in, after 7 days unused, when the browser signs out, and at once when its device is
unpaired (the device is looked up on every request, so even ``june devices revoke`` from a terminal ends it).

Challenges live in memory only: 32 random bytes, good once, for 5 minutes. A restart drops them, and the browser
asks for a new one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..errors import ApiError
from ..home import write_private
from .webauthn import new_challenge

log = logging.getLogger("june.web")

COOKIE = "__Host-june"
LIFETIME = 30 * 24 * 3600  # from sign-in
IDLE = 7 * 24 * 3600  # unused
USED_EVERY = 5 * 60  # `used` is written at most this often per session
CHALLENGE_SECONDS = 5 * 60
MOST_CHALLENGES = 200  # sign-in challenges anyone may ask for: the oldest go first
MOST_SESSIONS = 200


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Sessions:
    def __init__(self, data_dir: Path, epoch: Callable[[], float] = time.time) -> None:
        self._dir = data_dir / "web"
        self._path = self._dir / "sessions.json"
        self._user_path = self._dir / "user.json"
        self._epoch = epoch
        self._lock = threading.RLock()
        self._sessions: dict[str, dict] = {}
        self._unsaved = False  # a change the file doesn't have yet (a write failed)
        self._challenges: dict[tuple[str, str], tuple[str | None, float]] = {}  # (purpose, value) -> (device, until)
        try:
            found = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(found, dict):
                self._sessions = {key: value for key, value in found.items() if isinstance(value, dict)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.warning("%s can't be read. Every browser signs in again.", self._path)

    def _save(self) -> None:
        write_private(self._path, json.dumps(self._sessions, indent=2))
        self._unsaved = False

    # -- sessions --

    def start(self, device_id: str) -> str:
        """A new sign-in for this device. Returns the cookie's value; only its hash is kept."""
        value = secrets.token_urlsafe(32)
        now = self._epoch()
        with self._lock:
            self._tidy(now)
            while len(self._sessions) >= MOST_SESSIONS:
                oldest = min(self._sessions, key=lambda key: self._sessions[key].get("started", 0))
                del self._sessions[oldest]
            self._sessions[_digest(value)] = {"device_id": device_id, "started": now, "used": now}
            self._save()
        return value

    def digests_of(self, device_id: str) -> list[str]:
        """The hashes of the cookies this device's browser signed in with, to remember them when it is removed."""
        with self._lock:
            return [key for key, found in self._sessions.items() if found.get("device_id") == device_id]

    def device_of(self, value: str | None) -> str | None:
        """The device a cookie belongs to, or None when it is unknown or ran out. Notes that it was used."""
        found = self.session(value)
        return found[0] if found else None

    def session(self, value: str | None) -> tuple[str, float] | None:
        """The device a cookie belongs to and when it signed in, or None when it is unknown or ran out."""
        if not value or len(value) > 200:
            return None
        key, now = _digest(value), self._epoch()
        with self._lock:
            found = self._sessions.get(key)
            if found is None:
                return None
            if now - float(found.get("started", 0)) >= LIFETIME or now - float(found.get("used", 0)) >= IDLE:
                del self._sessions[key]
                self._try_save()
                return None
            if now - float(found.get("used", 0)) >= USED_EVERY:
                found["used"] = now
                self._try_save()
            device_id = str(found.get("device_id") or "")
            return (device_id, float(found.get("started", 0))) if device_id else None

    def end(self, value: str | None) -> None:
        """Sign this browser out. It ends now; ``ApiError`` (503) if that couldn't be written down, since a copy of the
        cookie would work again after a restart. Trying again writes it."""
        if not value:
            return
        with self._lock:
            gone = self._sessions.pop(_digest(value), None) is not None
            if gone or self._unsaved:
                try:
                    self._save()
                except OSError:
                    self._unsaved = True
                    raise ApiError(503, "unavailable", "June couldn't save that you signed out. Try again.") from None

    def end_device(self, device_id: str) -> None:
        """Every sign-in of a device, gone (it was unpaired)."""
        with self._lock:
            gone = [key for key, value in self._sessions.items() if value.get("device_id") == device_id]
            for key in gone:
                del self._sessions[key]
            if gone:
                self._try_save()

    def _tidy(self, now: float) -> None:
        for key in [key for key, value in self._sessions.items()
                    if now - float(value.get("started", 0)) >= LIFETIME or now - float(value.get("used", 0)) >= IDLE]:
            del self._sessions[key]

    def _try_save(self) -> None:
        try:
            self._save()
        except OSError as problem:
            self._unsaved = True
            log.warning("Couldn't save the browser sign-ins: %s", problem.strerror)

    # -- challenges --

    def challenge(self, purpose: str, device_id: str | None = None) -> str:
        """A new challenge for ``purpose`` (``create`` or ``session``), for this device when it names one."""
        value, now = new_challenge(), self._epoch()
        with self._lock:
            for key in [key for key, (_, until) in self._challenges.items() if until <= now]:
                del self._challenges[key]
            while len(self._challenges) >= MOST_CHALLENGES:
                del self._challenges[next(iter(self._challenges))]
            self._challenges[(purpose, value)] = (device_id, now + CHALLENGE_SECONDS)
        return value

    def take(self, purpose: str, value: str | None, device_id: str | None = None) -> bool:
        """Use a challenge: True once, if it was made for this purpose and device and hasn't run out."""
        if not value:
            return False
        with self._lock:
            found = self._challenges.pop((purpose, value), None)
        if found is None:
            return False
        owner, until = found
        return owner == device_id and self._epoch() < until

    # -- you --

    def user_id(self) -> bytes:
        """The 16 random bytes this server keeps for you, the ``user.id`` of every passkey made for June here."""
        with self._lock:
            try:
                found = json.loads(self._user_path.read_text(encoding="utf-8"))
                kept = bytes.fromhex(found["user_id"])
                if len(kept) == 16:
                    return kept
            except (OSError, ValueError, KeyError, TypeError):
                pass
            made = secrets.token_bytes(16)
            write_private(self._user_path, json.dumps({"user_id": made.hex()}))
            return made

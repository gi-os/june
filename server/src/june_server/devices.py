"""Pairing and device tokens.

The server shows a six-digit code; the app sends it once to ``POST /v1/pair``
and gets a token back. Only a hash of each token is kept, in
``<data_dir>/devices.json`` (never committed), so a paired phone survives a
server restart. ``DELETE /v1/pair`` forgets the token that calls it.

Guessing is limited. After five wrong codes the server shows a new code and
pauses pairing, for a minute at first and longer each time it happens again.
With a fixed code (development only) there is no new code to show, so pairing
stays off until the server restarts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import clock
from .errors import ApiError
from .models import iso

log = logging.getLogger("june.pairing")

MAX_WRONG_CODES = 5
PAUSE_SECONDS = 60
MAX_PAUSE_SECONDS = 60 * 60


class DevicesFileError(Exception):
    """``devices.json`` exists but cannot be read."""


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _refused(message: str) -> ApiError:
    return ApiError(401, "invalid_code", message)


class Devices:
    def __init__(
        self,
        data_dir: Path,
        fixed_code: str | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._path = data_dir / "devices.json"
        self._fixed = fixed_code
        self._code = fixed_code or _new_code()
        self._now = now
        self._lock = threading.Lock()  # one pairing at a time: a code works once
        self._wrong = 0
        self._strikes = 0  # times in a row the limit was reached
        self._paused_until = 0.0
        self._off = False  # fixed code only: no pairing until restart
        self._devices: dict[str, dict] = {}
        # Called with the new code whenever it changes, so the pairing link can be printed again.
        self.on_new_code: Callable[[str], None] | None = None
        # Called with a token when it is revoked, so what is kept for that device (its push token) goes too.
        self.on_revoke: Callable[[str], None] | None = None
        if self._path.is_file():
            try:
                self._devices = json.loads(self._path.read_text())
                if not isinstance(self._devices, dict):
                    raise ValueError("not an object")
            except ValueError:
                raise DevicesFileError(
                    f"{self._path} is damaged. Fix it, or delete it and pair your devices again."
                ) from None

    @property
    def code(self) -> str:
        """The code to type into the app."""
        return self._code

    @property
    def fixed(self) -> bool:
        return self._fixed is not None

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        scratch = self._path.with_suffix(".tmp")
        scratch.write_text(json.dumps(self._devices, indent=2))
        os.chmod(scratch, 0o600)
        scratch.replace(self._path)

    def _announce(self) -> None:
        if self.on_new_code:
            self.on_new_code(self._code)

    def _too_many_wrong_codes(self) -> None:
        self._wrong = 0
        if self._fixed:
            self._off = True
            log.warning("Five wrong pairing codes. Pairing is off until the server restarts.")
            return
        self._strikes += 1
        pause = min(PAUSE_SECONDS * 2 ** (self._strikes - 1), MAX_PAUSE_SECONDS)
        self._paused_until = self._now() + pause
        self._code = _new_code()
        log.warning("Five wrong pairing codes. Pairing is paused for %d s. New code: %s", pause, self._code)
        self._announce()

    def pair(self, code: str, device_name: str) -> str:
        """Trade the pairing code for a new device token."""
        with self._lock:
            if self._off:
                raise _refused("Pairing is off after too many wrong codes. Restart the server.")
            if self._now() < self._paused_until:
                raise _refused("Too many wrong codes. Wait a little, then use the new code the server shows.")
            if not secrets.compare_digest(code.encode(), self._code.encode()):
                self._wrong += 1
                if self._wrong >= MAX_WRONG_CODES:
                    self._too_many_wrong_codes()
                raise _refused("That pairing code is not right")
            token = secrets.token_urlsafe(32)
            self._devices[_digest(token)] = {
                "device_name": device_name,
                "paired_at": iso(clock.now()),
            }
            self._save()
            self._wrong = 0
            self._strikes = 0
            if not self._fixed:
                self._code = _new_code()
                log.info("Paired. New pairing code for the next device: %s", self._code)
                self._announce()
            return token

    def revoke(self, token: str) -> None:
        """Forget a token. It stops working at once."""
        with self._lock:
            if self._devices.pop(_digest(token), None) is not None:
                self._save()
                if self.on_revoke:
                    self.on_revoke(token)

    def while_known(self, token: str, work: Callable[[], None]) -> bool:
        """Run ``work`` only if this device is still paired, with revoking held off meanwhile. A request that was
        allowed before the device was unpaired can't finish after it: either it runs before the revoke (which then
        undoes it, through ``on_revoke``) or it doesn't run. False means the device isn't paired any more."""
        with self._lock:
            if _digest(token) not in self._devices:
                return False
            work()
            return True

    def knows(self, token: str) -> bool:
        return _digest(token) in self._devices

    def name_of(self, token: str) -> str | None:
        """The name a token's device was paired with."""
        return (self._devices.get(_digest(token)) or {}).get("device_name")

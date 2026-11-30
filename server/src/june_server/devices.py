"""Pairing and device tokens.

The server shows a six-digit code; the app sends it once to ``POST /v1/pair``
and gets a token back. Only a hash of each token is kept, in
``<data_dir>/devices.json`` (never committed), so a paired phone survives a
server restart.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
from pathlib import Path

from . import clock
from .errors import ApiError
from .models import iso

log = logging.getLogger("june.pairing")

MAX_WRONG_CODES = 5


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Devices:
    def __init__(self, data_dir: Path, fixed_code: str | None = None) -> None:
        self._path = data_dir / "devices.json"
        self._fixed = fixed_code
        self._code = fixed_code or _new_code()
        self._wrong = 0
        self._devices: dict[str, dict] = {}
        if self._path.is_file():
            self._devices = json.loads(self._path.read_text())

    @property
    def code(self) -> str:
        """The code to type into the app."""
        return self._code

    def _rotate(self, why: str) -> None:
        if self._fixed:
            return
        self._code = _new_code()
        self._wrong = 0
        log.info("New pairing code (%s): %s", why, self._code)

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        scratch = self._path.with_suffix(".tmp")
        scratch.write_text(json.dumps(self._devices, indent=2))
        os.chmod(scratch, 0o600)
        scratch.replace(self._path)

    def pair(self, code: str, device_name: str) -> str:
        """Trade the pairing code for a new device token."""
        if not secrets.compare_digest(code.encode(), self._code.encode()):
            self._wrong += 1
            if self._wrong >= MAX_WRONG_CODES:
                self._rotate("too many wrong codes")
            raise ApiError(401, "invalid_code", "That pairing code is not right")
        token = secrets.token_urlsafe(32)
        self._devices[_digest(token)] = {
            "device_name": device_name,
            "paired_at": iso(clock.now()),
        }
        self._save()
        self._rotate("the last one was used")
        return token

    def knows(self, token: str) -> bool:
        return _digest(token) in self._devices

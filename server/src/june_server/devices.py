"""Pairing and device tokens.

Pairing is closed unless the owner opens it. ``june pair`` opens a window of
ten minutes: it makes a six-digit code, shows it on the terminal, and writes a
small file, ``<data_dir>/pairing.json``, with the end time and a hash of the
code. The running server reads that file when a phone tries to pair, so it
needs no restart and no message from the command. The code itself is never
logged. It sits in ``secrets/pairing_code`` only while the window is open.

A phone sends the code once to ``POST /v1/pair`` and gets a token back. Only a
hash of each token is kept, in ``<data_dir>/devices.json`` (never committed),
with an id, the device's name, when it paired and when it was last seen, so a
paired phone survives a server restart and the owner can list and remove it
(``june devices``). ``DELETE /v1/pair`` forgets the token that calls it.

Guessing is limited. Wrong codes are counted for each address: five from one
address pause that address, for a minute at first and longer each time it
happens again. They are also counted overall: twenty close the window, and the
owner opens a new one. So a stranger can't lock the owner out for long.
With a fixed code (development only) the window is always open, and twenty
wrong codes overall turn pairing off until the server restarts.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .errors import ApiError
from .home import PAIRING_CODE_FILE, write_private
from .models import iso

log = logging.getLogger("june.pairing")

WINDOW_FILE = "pairing.json"
WINDOW_SECONDS = 10 * 60  # how long `june pair` leaves pairing open
MAX_WRONG_PER_ADDRESS = 5
MAX_WRONG_IN_WINDOW = 20
PAUSE_SECONDS = 60
MAX_PAUSE_SECONDS = 60 * 60
LOCK_WAIT = 5.0  # seconds to wait for another process that is changing devices.json
LAST_SEEN_EVERY = 5 * 60  # `last_seen` is written at most this often per device
MAX_ADDRESSES = 1000  # how many addresses are remembered at once
MAX_NAME = 60  # longest device name kept

CLOSED = "Pairing is closed. On the machine that runs June, run june pair, then try again."
PAUSED = "Too many wrong codes from here. Wait a little, then try again."


class DevicesFileError(Exception):
    """``devices.json`` exists but cannot be read."""


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_name(name: object) -> str:
    """A device name that is safe to print on a terminal: no control characters, one line, not too long."""
    text = "".join(" " if unicodedata.category(char)[0] in "CZ" else char for char in str(name or ""))
    return " ".join(text.split())[:MAX_NAME]


def data_folder(view, explicit: Path | None = None) -> Path:
    """The data folder a command works on: ``explicit`` (``--data-dir``), else the one the settings name.

    A relative ``data_dir`` means the folder with ``config/`` in it, as for the background service and
    ``june setup``. A server started by hand from another folder keeps its data relative to that folder
    instead; point the command at it with ``--data-dir``. The server prints its data folder when it starts.
    """
    return explicit.expanduser().absolute() if explicit else view.data_dir


def _refused(message: str) -> ApiError:
    return ApiError(401, "invalid_code", message)


# --- the pairing window, written by `june pair` and read by the server -------------------------------------------


@dataclass(frozen=True)
class Window:
    code: str
    until: float  # seconds since 1970


def open_window(data_dir: Path, seconds: int = WINDOW_SECONDS, epoch: Callable[[], float] = time.time) -> Window:
    """Open pairing for ``seconds`` with a new code, replacing any window that is open. No server is needed."""
    window = Window(_new_code(), epoch() + seconds)
    # The code file first: a window never exists without its code being readable by the owner.
    write_private(data_dir / PAIRING_CODE_FILE, window.code + "\n")
    write_private(data_dir / WINDOW_FILE, json.dumps({"until": window.until, "code_sha256": _digest(window.code)}))
    return window


def close_window(data_dir: Path) -> None:
    """Close pairing and remove the code from disk."""
    (data_dir / WINDOW_FILE).unlink(missing_ok=True)
    (data_dir / PAIRING_CODE_FILE).unlink(missing_ok=True)


def window_hash(data_dir: Path, epoch: Callable[[], float] = time.time) -> str | None:
    """The hash of the code a phone may use now, or None when no window is open."""
    try:
        found = json.loads((data_dir / WINDOW_FILE).read_text())
        until, code_hash = float(found["until"]), str(found["code_sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return code_hash if epoch() < until else None


class _Address:
    """What the server remembers about one address that sent wrong codes."""

    def __init__(self) -> None:
        self.wrong = 0
        self.strikes = 0  # times in a row the limit was reached
        self.paused_until = 0.0


class Devices:
    def __init__(
        self,
        data_dir: Path,
        fixed_code: str | None = None,
        now: Callable[[], float] = time.monotonic,
        epoch: Callable[[], float] = time.time,
    ) -> None:
        self._dir = data_dir
        self._path = data_dir / "devices.json"
        self._fixed = fixed_code
        self._now = now  # for pauses
        self._epoch = epoch  # for the window, which another process writes, and for last_seen
        self._lock = threading.RLock()  # one pairing at a time: a code works once
        self._addresses: dict[str, _Address] = {}
        self._window_wrong = 0
        self._window_seen: str | None = None  # the window the overall count belongs to
        self._off = False  # fixed code only: no pairing until restart
        self._devices: dict[str, dict] = {}
        # Called with a token when it is revoked, so what is kept for that device (its push token) goes too.
        self.on_revoke: Callable[[str], None] | None = None
        self._stamp: tuple[int, int] | None = None  # how devices.json looked when it was read
        if self._path.is_file():
            try:
                self._devices = self._read()
            except ValueError:
                raise DevicesFileError(
                    f"{self._path} is damaged. Fix it, or delete it and pair your devices again."
                ) from None
            self._stamp = self._stat()

    @property
    def fixed(self) -> bool:
        """Whether a fixed code (development only) is in use. Then pairing is always open."""
        return self._fixed is not None

    # -- the file --

    def _stat(self) -> tuple[int, int] | None:
        try:
            info = self._path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _read(self) -> dict[str, dict]:
        found = json.loads(self._path.read_text())
        if not isinstance(found, dict):
            raise ValueError("not an object")
        for digest, record in found.items():
            if not isinstance(record, dict):
                raise ValueError("not an object")
            record.setdefault("id", f"dev_{digest[:8]}")  # an id for a phone paired before ids existed
        return found

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        """Hold the lock for changing ``devices.json``, in this process and in others (``june devices revoke``),
        and start from what is on disk, so one process never saves over another's change."""
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            handle = os.open(self._dir / "devices.lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                deadline = time.monotonic() + LOCK_WAIT
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("devices.json is in use by another process") from None
                        time.sleep(0.05)
                try:
                    self._reload(force=True)
                    yield
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)
            finally:
                os.close(handle)

    def _reload(self, force: bool = False) -> None:
        """Pick up a change made by ``june devices revoke`` while the server runs."""
        stamp = self._stat()
        if stamp == self._stamp and not force:
            return
        try:
            self._devices = self._read() if stamp else {}
        except (OSError, ValueError):
            return  # keep what is known; the file is probably being replaced
        self._stamp = stamp

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        scratch = self._path.with_suffix(".tmp")
        scratch.write_text(json.dumps(self._devices, indent=2))
        os.chmod(scratch, 0o600)
        scratch.replace(self._path)
        self._stamp = self._stat()

    # -- the window --

    def _open_hash(self) -> str | None:
        """The hash of the code that works now, or None when pairing is closed."""
        if self._fixed is not None:
            return _digest(self._fixed)
        found = window_hash(self._dir, self._epoch)
        if found is None:
            self.tidy()
        return found

    def tidy(self) -> None:
        """Remove a window that has run out, and with it the code file."""
        try:
            found = json.loads((self._dir / WINDOW_FILE).read_text())
            expired = self._epoch() >= float(found["until"])
        except (OSError, ValueError, KeyError, TypeError):
            expired = not (self._dir / WINDOW_FILE).exists()
        if expired:
            close_window(self._dir)

    # -- wrong codes --

    def _address(self, key: str) -> _Address:
        if key not in self._addresses and len(self._addresses) >= MAX_ADDRESSES:
            now = self._now()
            for old in [k for k, v in self._addresses.items() if v.paused_until <= now and v.strikes == 0]:
                del self._addresses[old]
            while len(self._addresses) >= MAX_ADDRESSES:
                del self._addresses[next(iter(self._addresses))]  # the oldest
        return self._addresses.setdefault(key, _Address())

    def _wrong_code(self, address: _Address, window: str) -> None:
        address.wrong += 1
        if address.wrong >= MAX_WRONG_PER_ADDRESS:
            address.wrong = 0
            address.strikes += 1
            pause = min(PAUSE_SECONDS * 2 ** (address.strikes - 1), MAX_PAUSE_SECONDS)
            address.paused_until = self._now() + pause
            log.warning("Five wrong pairing codes from one address. It is paused for %d s.", pause)
        if window != self._window_seen:
            self._window_seen, self._window_wrong = window, 0
        self._window_wrong += 1
        if self._window_wrong >= MAX_WRONG_IN_WINDOW:
            self._window_wrong = 0
            if self._fixed is not None:
                self._off = True
                log.warning("Too many wrong pairing codes. Pairing is off until the server restarts.")
            else:
                close_window(self._dir)
                log.warning("Too many wrong pairing codes. Pairing is closed. Run june pair to open it again.")

    # -- pairing --

    def pair(self, code: str, device_name: str, address: str = "") -> str:
        """Trade the pairing code for a new device token. ``address`` is where the request came from."""
        with self._changing():
            window = self._open_hash()
            if window is None:
                raise _refused(CLOSED)
            if self._off:
                raise _refused("Pairing is off after too many wrong codes. Restart the server.")
            source = self._address(address or "unknown")
            if self._now() < source.paused_until:
                raise _refused(PAUSED)
            if not secrets.compare_digest(_digest(code), window):
                self._wrong_code(source, window)
                raise _refused("That pairing code is not right")
            token = secrets.token_urlsafe(32)
            stamp = iso(self._moment())
            self._devices[_digest(token)] = {
                "id": f"dev_{secrets.token_hex(4)}",
                "device_name": clean_name(device_name) or "Phone",
                "paired_at": stamp,
                "last_seen": stamp,
            }
            self._save()
            self._addresses.pop(address or "unknown", None)
            self._window_wrong = 0
            if self._fixed is None:
                close_window(self._dir)  # one code pairs one device; the owner opens pairing again for the next
            log.info("A device paired.%s", "" if self._fixed else " Pairing is closed again.")
            return token

    # -- devices --

    def _moment(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self._epoch()).astimezone()

    def revoke(self, token: str) -> None:
        """Forget a token. It stops working at once."""
        with self._changing():
            if self._devices.pop(_digest(token), None) is not None:
                self._save()
                if self.on_revoke:
                    self.on_revoke(token)

    def while_known(self, token: str, work: Callable[[], None]) -> bool:
        """Run ``work`` only if this device is still paired, with revoking held off meanwhile (here and in other
        processes). A request that was allowed before the device was unpaired can't finish after it: either it runs
        before the revoke (which then undoes it, through ``on_revoke``) or it doesn't run. False means the device
        isn't paired any more."""
        with self._changing():
            if _digest(token) not in self._devices:
                return False
            work()
            return True

    def digest_of(self, device_id: str) -> str | None:
        """A device's key in devices.json (the hash of its token) from its ``dev_…`` id, or None."""
        with self._lock:
            self._reload()
            return next((digest for digest, record in self._devices.items() if record.get("id") == device_id), None)

    def paired(self, owner: str) -> bool:
        """Whether a device, by the hash of its token (as devices.json keeps it), is still paired. Looks at the file,
        so a phone removed with ``june devices revoke`` while the server runs counts as gone."""
        with self._lock:
            self._reload()
            return owner in self._devices

    def knows(self, token: str) -> bool:
        digest = _digest(token)
        self._reload()
        record = self._devices.get(digest)
        if record is None:
            return False
        self._seen(digest, record)
        return True

    def _seen(self, digest: str, record: dict) -> None:
        """Note that this device was used, at most every few minutes."""
        try:
            last = dt.datetime.fromisoformat(str(record.get("last_seen"))).timestamp()
        except ValueError:
            last = 0.0
        if self._epoch() - last < LAST_SEEN_EVERY:
            return
        try:
            with self._changing():
                current = self._devices.get(digest)
                if current is None:
                    return  # removed meanwhile, here or by `june devices revoke`: do not bring it back
                current["last_seen"] = iso(self._moment())
                self._save()
        except OSError:
            log.warning("Could not save when a device was last seen.")  # best effort: never fail the request

    def name_of(self, token: str) -> str | None:
        """The name a token's device was paired with."""
        return (self._devices.get(_digest(token)) or {}).get("device_name")

    def listing(self) -> list[dict]:
        """The paired devices, oldest first: id, name, paired_at and last_seen. Never a token or its hash."""
        with self._lock:
            self._reload()
            found = [
                {
                    "id": record["id"],
                    "device_name": clean_name(record.get("device_name")),
                    "paired_at": record.get("paired_at") or "",
                    "last_seen": record.get("last_seen") or "",
                }
                for record in self._devices.values()
            ]
        return sorted(found, key=lambda item: item["paired_at"])

    def revoke_id(self, device_id: str) -> dict | None:
        """Remove the device with this id. Its token stops working at once. None if there is no such device."""
        with self._changing():
            for digest, record in self._devices.items():
                if record["id"] == device_id:
                    del self._devices[digest]
                    self._save()
                    return {**record, "device_name": clean_name(record.get("device_name"))}
        return None

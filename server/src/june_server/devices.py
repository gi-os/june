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

Since contract 0.10 a device also has a scope (``app``, ``mcp`` or ``read``) and, when its app
makes them, two public keys (``tap`` and ``auth``) that sign its approvals. A new ``app`` device
can approve at once only if no device signs yet; otherwise it waits until one that does lets it in
(``signing.py`` makes that ``device.add`` proposal), whether or not it sent keys. A device without keys approves
unsigned until signed only is on; the rules are in ``signing.py``.

Since contract 0.11 a browser can be a device too (``client`` ``web``). It gets no token: the server makes one and
throws it away, so only a hash nobody can use is kept, and the browser holds a session cookie instead
(``web/sessions.py``). Its key is a passkey (``passkey``: the credential id, the COSE public key, the sign count, the
AAGUID). It never approves unsigned, and approves only once it has a passkey and, if a device that signs was already
paired, once that device lets it in. A passkey whose sign count went backwards may have been copied: it is
``stopped`` and approves nothing again.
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

from . import clock, intents
from .errors import ApiError
from .home import PAIRING_CODE_FILE, write_private
from .models import iso
from .saving import NotSaved, Saver, cause, words
from .signing import WAITING, Moving, check_code

log = logging.getLogger("june.pairing")

WINDOW_FILE = "pairing.json"
WINDOW_SECONDS = 10 * 60  # how long `june pair` leaves pairing open
# How long after pairing a browser may make its passkey. Until then its cookie stands in for the code, so it is good
# for no longer than the code was: a copy of it taken later can't make a passkey of its own (contract 0.11).
ENROLL_SECONDS = WINDOW_SECONDS
TOO_LATE = "This browser paired too long ago to make its passkey now. Unpair it and pair it again."
MAX_WRONG_PER_ADDRESS = 5
MAX_WRONG_IN_WINDOW = 20
PAUSE_SECONDS = 60
MAX_PAUSE_SECONDS = 60 * 60
LOCK_WAIT = 5.0  # seconds to wait for another process that is changing devices.json
LAST_SEEN_EVERY = 5 * 60  # `last_seen` is written at most this often per device
MAX_ADDRESSES = 1000  # how many addresses are remembered at once
MAX_NAME = 60  # longest device name kept
WAIT = dt.timedelta(hours=1)  # how long a new device waits for its owner's OK (contract: Waiting for approval)
MOST_WAITING = 3  # how many devices wait at once
MOST_ENDED = 50  # how many removed devices are remembered, to tell them what happened
TOO_MANY_WAITING = "Three devices are already waiting for approval. Approve or remove one first."
LET_IN_FIELDS = ("let_in", "held", "wait_until", "waiting_on", "waiting_since", "approved_at")  # what approving a device changes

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


class RemovalNotSaved(NotSaved):
    """A device was removed in memory (its token is refused, what it held has ended) but the file could not be written.
    It is a ``NotSaved``, as every change that takes power away and could not be written is: ``kept`` is true. The words are
    the saver's own, the same as for every other change that is not saved yet: June saves it herself as soon as there is room,
    so there is nothing to do but free some space (removing it again would only find it gone)."""

    def __init__(self, problem: NotSaved | None = None) -> None:
        super().__init__(
            problem.message if problem is not None else "June couldn't save that. It is on now, but a restart would undo it. June keeps trying.",
            kept=True, why=problem.why if problem is not None else "",
        )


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


def scope_of(record: dict) -> str:
    """A device's scope. Tokens from before 0.10 are ``app``."""
    return record.get("scope") or "app"


def is_web(record: dict | None) -> bool:
    """Whether this device is a browser (the web client, contract 0.11)."""
    return bool(record) and record.get("client") == "web"


def is_held(record: dict | None) -> bool:
    """Whether this device's token is switched off until its owner approves it: the device is *waiting*. It is so from
    pairing, while a phone that signs is paired, whatever the device is. (An app device paired under the earlier rule
    and never let in has no ``held`` mark; it was waiting then, and is now.)"""
    if not record:
        return False
    if "held" in record:
        return bool(record["held"])
    return scope_of(record) == "app" and not record.get("let_in", True)


def wait_ends(record: dict | None) -> dt.datetime | None:
    """When the hour of a device that waits is over, or None for one that doesn't wait. It is one hour from pairing."""
    if not is_held(record):
        return None
    try:
        if record.get("wait_until"):
            return dt.datetime.fromisoformat(str(record["wait_until"]))
        return dt.datetime.fromisoformat(str(record.get("waiting_since") or record.get("paired_at"))) + WAIT
    except ValueError:
        return clock.now()  # a time that can't be read: its hour is over


def signs(record: dict | None) -> bool:
    """Whether the server has this device's keys: for a browser, a passkey that wasn't stopped."""
    if is_web(record):
        passkey = record.get("passkey") or {}
        return bool(passkey.get("public_key")) and not passkey.get("stopped")
    return bool(record) and bool((record.get("keys") or {}).get("auth")) and bool((record.get("keys") or {}).get("tap"))


def proof(record: dict | None) -> dict | None:
    """What the owner is shown when a device is let in: its keys, or a browser's passkey fingerprint. Letting it in
    holds only while this is unchanged."""
    if not record:
        return None
    if is_web(record):
        passkey = record.get("passkey") or {}
        return {"passkey": passkey["fingerprint"]} if passkey.get("fingerprint") else None
    return dict(record["keys"]) if record.get("keys") else None


def _code_for(record: dict, digest: str | None = None) -> str | None:
    """The check code a device shows and its owner compares: made from its own key (see ``signing.check_code``), or, for
    a device with no keys, from its token (``digest``)."""
    if is_web(record):
        found = (record.get("passkey") or {}).get("fingerprint")
    elif record.get("keys"):
        found = intents.fingerprint(record["keys"]["auth"])
    else:
        found = digest
    return check_code(found) if found else None


def _public(record: dict) -> dict:
    """What the rest of the server sees of a device: never its token's hash."""
    ends = wait_ends(record)
    return {
        "id": record["id"],
        "device_name": clean_name(record.get("device_name")),
        "paired_at": record.get("paired_at") or "",
        "last_seen": record.get("last_seen") or "",
        "scope": scope_of(record),
        "keys": dict(record["keys"]) if record.get("keys") else None,
        "let_in": bool(record.get("let_in", True)),  # a device paired before this field existed was let in
        "waiting_on": record.get("waiting_on"),
        "waiting_since": record.get("waiting_since"),  # when it began to wait for a device that signs to let it in
        "client": record.get("client"),  # None: an iPhone (or a program); "web": a browser
        "passkey": dict(record["passkey"]) if record.get("passkey") else None,
        "sessions_after": record.get("sessions_after"),
        "held": is_held(record),  # waiting for its owner's OK: its token opens nothing but its own status
        "wait_until": iso(ends) if ends is not None else None,
        "reached": record.get("reached") or "",  # how it reached June, worked out by the server (waiting.reached_by)
        "check_code": record.get("check_code"),
        "approved_at": record.get("approved_at"),
    }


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
        self.saver = Saver(data_dir)  # saving.py: the server gives every store the same one
        self._addresses: dict[str, _Address] = {}
        self._window_wrong = 0
        self._window_seen: str | None = None  # the window the overall count belongs to
        self._off = False  # fixed code only: no pairing until restart
        self._devices: dict[str, dict] = {}
        # Called with a token when it is revoked, so what is kept for that device (its push token) goes too.
        self.on_revoke: Callable[[str], None] | None = None
        # Called with a device's id once it is removed, however that happened (here, by id, or by `june devices revoke`
        # while the server runs): what it held (streams, grants, sign-ins) ends there, in one place.
        self.on_removed: Callable[[str, str], None] | None = None
        # Called with a device that waits whenever its token is used. True when that device had run out of time and was
        # removed (the answer is then "it wasn't approved"): a wait nobody answered ends the device, whenever something
        # looks, not only when a sweep does.
        self.check_waiting: Callable[[dict], bool] | None = None
        # Called with what happened to a device that waits ("waiting", "approved", "denied", "expired"), the device as
        # ``record`` gives it, and who did it ("" or a words for the owner, such as "the terminal"): for the gate's log.
        self.on_event: Callable[[str, dict, str], None] | None = None
        # The hashes of a browser's sign-ins (its cookies), by device id: a browser has no token to remember it by.
        self.cookies_of: Callable[[str], list[str]] | None = None
        # The hash of the token (or cookie) of a device that was removed without being approved -> what happened to it.
        self._not_approved: dict[str, dict] = self._read_not_approved()
        self._not_approved_stamp = self._stamp_of(self._not_approved_path())
        # Told of each new device, each one let in and each removal, for the gate's log: (kind, the device's id, words
        # about it, who did it, and the id of the device that did it, if one did). Set to ``Sentinel.admin``.
        self.note: Callable[[str, str, str, str, str], None] | None = None
        self._stamp: tuple[int, int] | None = None  # how devices.json looked when it was read
        self._unsaved: set[str] = set()  # removed here, but the file still has them (it could not be written): never read back
        if self._path.is_file():
            try:
                self._devices = self._read()
            except ValueError:
                raise DevicesFileError(
                    f"{self._path} is damaged. Fix it, or delete it and pair your devices again."
                ) from None
            self._stamp = self._stat()
        # Who may still approve unsigned: the devices this server had when it moved to 0.10, marked once.
        self.moving = Moving(data_dir, [record["id"] for record in self._devices.values()])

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
            found = self._read() if stamp else {}
        except (OSError, ValueError):
            return  # keep what is known; the file is probably being replaced
        found = {digest: record for digest, record in found.items() if digest not in self._unsaved}
        gone = [record for digest, record in self._devices.items() if digest not in found and record.get("id")]
        self._devices, self._stamp = found, stamp
        for record in gone:  # removed by another process
            self._gone(record)

    def _gone(self, record: dict) -> None:
        """A device was removed: tell whoever holds something for it. Never fails a removal."""
        device_id = record.get("id", "")
        if self.on_removed is not None and device_id:
            try:
                self.on_removed(device_id, clean_name(record.get("device_name")) or "a device")
            except Exception:  # noqa: BLE001 - the device is already gone from the file; the rest is the second line's job
                log.exception("Could not end everything a removed device held")

    def _save(self, takes: bool = True) -> None:
        """Write the devices (saving.py), ``NotSaved`` (a 503) when they can't be. The default is that the change is in effect
        already and only takes power away (a phone removed): it stays, and is tried again. Pairing and letting a device in give
        power: ``takes=False``, and nothing is kept if they can't be written."""
        self.saver.write(self._path, json.dumps(self._devices, indent=2), takes=takes, again=self._write_again)
        self._stamp = self._stat()
        self._unsaved.clear()  # what was written is what is in memory, the removed ones left out

    def _write_again(self) -> None:
        """The saver's retry for devices.json. What waits is what is unsaved here (``_unsaved``, the removals), never a copy
        of the file made then: another process (``june devices revoke``) may have changed it since. So the file is read as it
        is now, under the lock every change takes, the unsaved removals are taken out of it, and that is written."""
        with self._changing():  # reads the file, and drops what is unsaved from what it read
            self._save()  # raises NotSaved again while there is no room; the saver keeps waiting

    def _save_removal(self, digest: str) -> NotSaved | None:
        """Save after a removal. If it can't be written the device stays removed in memory and is never read back from
        the file, and what went wrong comes back (the saver's own words). None when it was saved."""
        try:
            self._save()
            return None
        except (OSError, NotSaved) as problem:  # the saver turns a failed write into NotSaved: it is the one that comes here
            self._unsaved.add(digest)
            log.warning("Could not save a device's removal (%s)", getattr(problem, "why", "") or getattr(problem, "strerror", "") or type(problem).__name__)
            if isinstance(problem, NotSaved):
                return problem
            return NotSaved(words(problem, takes=True), kept=True, why=cause(problem))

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

    def _noted(self, kind: str, record: dict, by: str, actor: str = "", how: str = "") -> None:
        """Tell ``note`` what happened to a device, in words that hold its name and scope and never a key or a token.
        What happened stands even if the line in the log can't be written."""
        if self.note is None:
            return
        words = f"{clean_name(record.get('device_name')) or 'A device'}, {record.get('scope') or 'app'}" + (f", {how}" if how else "")
        try:
            self.note(kind, str(record.get("id") or ""), words, by, actor)
        except Exception as problem:
            log.warning("Couldn't write down a device change: %s", type(problem).__name__)

    def pair(
        self, code: str, device_name: str, address: str = "", *, scope: str = "app", keys: dict | None = None,
        client: str = "ios", reached: str = "",
    ) -> str:
        """Trade the pairing code for a new device token. ``address`` is where the request came from, ``reached`` how
        (``waiting.reached_by``), for the owner to read.

        ``keys`` are the device's two public keys. While a device that signs is paired, a new device of any kind *waits*
        (``held``): its token opens nothing but its own status until the owner approves it, and it is removed an hour after
        it paired if nobody does. At most ``MOST_WAITING`` wait at once, and a pairing that would make one more is refused
        before the code is used up. With no device that signs yet the code is the proof, as it always was. A browser
        (``client`` ``web``) has no keys: the caller throws its token away and gives it a session instead."""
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
            waits = bool(self._signers())  # the pairing code is the proof only while no device signs
            if waits and self._waiting() >= MOST_WAITING:
                raise ApiError(409, "conflict", TOO_MANY_WAITING)  # before the code is used up: it works for the next
            token = secrets.token_urlsafe(32)
            stamp = iso(self._moment())
            record = {
                "id": f"dev_{secrets.token_hex(4)}",
                "device_name": clean_name(device_name) or "Phone",
                "paired_at": stamp,
                "last_seen": stamp,
                "scope": scope,
            }
            if keys and client != "web":
                record["keys"] = {"tap": keys["tap"], "auth": keys["auth"]}
            if client == "web":
                record["client"] = "web"
            if reached:
                record["reached"] = reached
            record["check_code"] = _code_for(record, _digest(token))  # None for a browser until it has its passkey
            # An app device that is let in can approve things: only while no device signs. Waiting is another thing: it is
            # the whole device, whatever its scope.
            record["let_in"] = scope == "app" and not waits
            record["held"] = waits  # written for every new device: a record without it was paired before this existed
            if waits:
                record["wait_until"] = iso(clock.now() + WAIT)
            if scope == "app":
                # The first one decides whether signed only starts on. Written first: if it can't be, nothing is paired.
                self.moving.app_paired(record["id"], signs=bool(record.get("keys")))
            self._devices[_digest(token)] = record
            try:
                self._save(takes=False)
            except (OSError, NotSaved):  # a device that couldn't be written down is not paired
                self._devices.pop(_digest(token), None)
                if scope == "app":
                    self.moving.pairing_failed(record["id"])
                raise
            self._addresses.pop(address or "unknown", None)
            self._window_wrong = 0
            how = "sent keys" if record.get("keys") else "sent no keys"
            if scope == "app":
                how += ", can approve now" if record["let_in"] else ", waits to be let in"
            self._noted("device_added", record, "pairing", how=how)
            if self._fixed is None:
                close_window(self._dir)  # one code pairs one device; the owner opens pairing again for the next
            log.info("A device paired.%s", "" if self._fixed else " Pairing is closed again.")
            if waits:
                self._event("waiting", _public(record))
            return token

    def _waiting(self) -> int:
        """How many devices wait now (their hour is not over)."""
        now = clock.now()
        return sum(1 for record in self._devices.values() if is_held(record) and now < wait_ends(record))

    def _event(self, name: str, record: dict, by: str = "") -> None:
        """Tell the gate's log what happened to a device that waits. Never fails what happened."""
        if self.on_event is not None:
            try:
                self.on_event(name, record, by)
            except Exception:  # noqa: BLE001 - the log must never undo or block an approval or a removal
                log.exception("Could not write down what happened to a device that waits")

    # -- devices --

    def _moment(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self._epoch()).astimezone()

    def revoke(self, token: str) -> None:
        """Forget a token. It stops working at once."""
        with self._changing():
            record = self._devices.pop(_digest(token), None)
            unsaved = None
            if record is not None:
                unsaved = self._save_removal(_digest(token))
                saved = unsaved is None
                try:
                    if self.on_revoke:
                        self.on_revoke(token)
                finally:  # it is removed in effect whether or not it could be written yet (saving.py): the log says so either way
                    how = "forgot itself" if saved else "forgot itself, not saved yet"  # and says which, so nobody takes it for settled
                    self._noted("device_removed", record, clean_name(record.get("device_name")) or "itself", record["id"], how)
        if record is not None:
            self._gone(record)
            if unsaved is not None:
                raise RemovalNotSaved(unsaved)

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

    def signs_by_digest(self, owner: str) -> bool:
        """Whether a device, by the hash of its token (as devices.json keeps it), signs its approvals."""
        with self._lock:
            self._reload()
            return signs(self._devices.get(owner))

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
        waiting = is_held(record) or (scope_of(record) == "app" and not record.get("let_in", True))
        if waiting and self.check_waiting is not None and self.check_waiting(_public(record)):
            return False  # its wait ran out: it is removed now
        self._seen(digest, record)
        return True

    # -- devices that wait for their owner's OK, and what they are told --

    def standing_of(self, record: dict) -> str | None:
        """What a device is to its owner right now, for ``record`` as ``record()`` gives it: ``"waiting"`` (its token opens
        nothing but its own status), ``"ended"`` (it ran out of time just now and was removed), or None (it is in). A device
        that is in but asked to approve things, and waits for that, also runs out (a day): it is removed here as well."""
        asks = record["held"] or (record["scope"] == "app" and not record["let_in"])
        if not asks:
            return None
        if self.check_waiting is not None and self.check_waiting(record):
            return "ended"
        return "waiting" if record["held"] else None

    def standing(self, token: str) -> str | None:
        """``standing_of`` for a token: also ``"ended"`` for the token of a device that was removed without being approved
        (turned down, or its wait ran out), which is remembered for a while. None for a device that is in, or no device."""
        record = self.record(token)
        if record is None:
            return "ended" if self.ended(token) is not None else None
        return self.standing_of(record)

    def is_waiting(self, token: str) -> bool:
        return self.standing(token) == "waiting"

    # -- devices that were removed without being approved --

    def _not_approved_path(self) -> Path:
        return self._dir / "not-approved.json"

    @staticmethod
    def _stamp_of(path: Path) -> tuple[int, int] | None:
        try:
            info = path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _read_not_approved(self) -> dict[str, dict]:
        try:
            found = json.loads(self._not_approved_path().read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(found, dict):
            return {}
        kept = {}
        for digest, entry in found.items():
            if isinstance(entry, dict):
                kept[str(digest)] = {"state": str(entry.get("state") or "expired"), "at": str(entry.get("at") or ""), "name": str(entry.get("name") or "")}
            else:  # kept as only the time, before the state was
                kept[str(digest)] = {"state": "expired", "at": str(entry), "name": ""}
        return kept

    def remember_not_approved(self, credentials: list[str], state: str, name: str) -> None:
        """Keep what happened to a device that was removed without being approved (``"denied"`` or ``"expired"``), under the
        hash of its token and of each cookie its browser held, so it can be told when it comes back (``ended``). The last
        ``MOST_ENDED`` devices are kept. Best effort: a removal never fails over this."""
        with self._lock:
            entry = {"state": state, "at": iso(self._moment()), "name": clean_name(name)}
            for digest in credentials:
                self._not_approved.pop(digest, None)
                self._not_approved[digest] = entry
            while len(self._not_approved) > MOST_ENDED:
                del self._not_approved[next(iter(self._not_approved))]
            try:
                self._dir.mkdir(parents=True, exist_ok=True)
                scratch = self._not_approved_path().with_suffix(".tmp")
                scratch.write_text(json.dumps(self._not_approved))
                os.chmod(scratch, 0o600)
                scratch.replace(self._not_approved_path())
                self._not_approved_stamp = self._stamp_of(self._not_approved_path())
            except OSError:
                log.warning("Could not save which devices were removed without being approved.")

    def ended(self, value: str | None) -> dict | None:
        """What happened to the device that held this token (or this cookie) and was removed without being approved:
        ``{"state": "denied" | "expired", "at", "name"}``, or None. Looks at the file too: ``june devices revoke`` writes it."""
        if not value:
            return None
        with self._lock:
            stamp = self._stamp_of(self._not_approved_path())
            if stamp != self._not_approved_stamp:
                self._not_approved, self._not_approved_stamp = self._read_not_approved(), stamp
            found = self._not_approved.get(_digest(value))
            return dict(found) if found else None

    def was_not_approved(self, token: str | None) -> bool:
        """Whether this token belonged to a device that was removed without being approved."""
        return self.ended(token) is not None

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
                self._save(takes=False)  # nothing in it to keep and try again
        except (OSError, NotSaved):
            log.warning("Could not save when a device was last seen.")  # best effort: never fail the request

    def key_of(self, token: str) -> str | None:
        """A paired device's key: the same SHA-256 of its token that devices.json keeps. The token itself is never kept."""
        key = _digest(token)
        return key if key in self._devices else None

    def has_key(self, key: str) -> bool:
        return key in self._devices

    def name_of(self, token: str) -> str | None:
        """The name a token's device was paired with."""
        return (self._devices.get(_digest(token)) or {}).get("device_name")

    # -- scopes and keys (contract 0.10) --

    def record(self, token: str | None) -> dict | None:
        """A copy of the token's device: id, name, scope, keys and whether it was let in. None if unknown."""
        if not token:
            return None
        with self._lock:
            self._reload()
            found = self._devices.get(_digest(token))
            return _public(found) if found is not None else None

    def id_of(self, token: str) -> str | None:
        return (self.record(token) or {}).get("id")

    def scope_of(self, token: str) -> str | None:
        found = self.record(token)
        return found["scope"] if found else None

    def takes_mcp(self, token: str) -> bool:
        """Whether this token may use ``/mcp``: an ``mcp`` token, or an ``app`` token without keys while signed only
        is off (a coding tool paired the old way). A phone that signs, and a ``read`` token, can't."""
        found = self.record(token)
        if found is None:
            return False
        if found["scope"] == "mcp":
            return True
        return found["scope"] == "app" and not found.get("keys") and not is_web(found) and not self.moving.signed_only

    def by_id(self, device_id: str) -> dict | None:
        with self._lock:
            self._reload()
            found = next((record for record in self._devices.values() if record["id"] == device_id), None)
            return _public(found) if found is not None else None

    def records(self) -> list[dict]:
        """Every paired device, oldest first, as ``record`` gives it."""
        with self._lock:
            self._reload()
            found = [_public(record) for record in self._devices.values()]
        return sorted(found, key=lambda item: item["paired_at"])

    def _signers(self) -> list[dict]:
        return [record for record in self._devices.values() if scope_of(record) == "app" and signs(record) and record.get("let_in", True)]

    def signers(self) -> list[dict]:
        """The ``app`` devices that sign and were let in: the ones that can let a new device in."""
        with self._lock:
            self._reload()
            return [_public(record) for record in self._signers()]

    def set_keys(self, token: str, keys: dict) -> dict:
        """Keys for a device that has none (``PUT /devices/keys``). Taken at once when no device signs yet;
        otherwise the device waits to be let in. Keys are never replaced: pairing again is the way."""
        with self._changing():
            found = self._devices.get(_digest(token))
            if found is None:
                raise ApiError(401, "unauthorized", "Missing or unknown device token")
            if is_held(found):
                raise ApiError(403, "not_approved", WAITING)  # a device that waits keeps the keys it paired with
            if is_web(found):
                raise ApiError(409, "conflict", "A browser's passkey is its key.")
            if found.get("keys"):
                raise ApiError(409, "conflict", "This device already has keys. To change them, pair it again.")
            others_sign = bool(self._signers())  # before its own keys are set, or it would count itself
            found["keys"] = {"tap": keys["tap"], "auth": keys["auth"]}
            found["let_in"] = scope_of(found) == "app" and not others_sign  # it is in; whether it may approve is what waits
            found["held"] = False
            found["check_code"] = _code_for(found, _digest(token))
            self._begin_wait(found)
            self._save()
            return _public(found)

    def _begin_wait(self, found: dict) -> None:
        """A device that is not let in waits from now, for a request that has not been made yet. One that is let in waits
        for nothing. (A request that was replaced is not the one it waits on any more: it never counts as run out.) A
        device that waits as a whole keeps the hour it began with."""
        found.pop("waiting_on", None)
        if found.get("held"):
            return
        if scope_of(found) == "app" and not found.get("let_in"):
            found["waiting_since"] = iso(self._moment())
        else:
            found.pop("waiting_since", None)

    def let_in(self, device_id: str, keys: dict | None = None, by: str = "", actor: str = "", signed_with: str = "") -> bool:
        """The owner approved a new device: its token works now, and an ``app`` device may approve. ``keys`` are what was
        shown when it was approved (``proof``: its keys, a browser's passkey fingerprint, or None). ``by``, ``actor`` and
        ``signed_with`` are the name and id of the device that said so and the key it signed with, for the log. False if
        the device is gone, its hour is over, or that isn't so any more."""
        with self._changing():
            for record in self._devices.values():
                if record["id"] == device_id:
                    if proof(record) != (keys or None):
                        return False
                    ends = wait_ends(record)
                    if ends is not None and clock.now() >= ends:
                        return False  # its hour is over: the next look removes it
                    was_held = is_held(record)
                    kept = {key: record[key] for key in LET_IN_FIELDS if key in record}  # to put back if it can't be written
                    record["let_in"] = True
                    for key in ("held", "wait_until", "waiting_on", "waiting_since"):
                        record.pop(key, None)
                    if was_held:
                        record["approved_at"] = iso(clock.now())
                    try:
                        self._save(takes=False)  # switches it on and lets it approve: written first, and not done if it can't be
                    except (OSError, NotSaved):
                        for key in LET_IN_FIELDS:
                            record.pop(key, None)
                        record.update(kept)
                        raise
                    if was_held:
                        said = f"{by} ({signed_with} key)" if by and signed_with and signed_with != "none" else by
                        self._event("approved", _public(record), said)
                    self._noted("device_let_in", record, by or "approval", actor, "can approve now")  # a line only for what was saved
                    return True
        return False

    def approve_here(self, device_id: str, by: str = "terminal") -> dict | None:
        """The owner approves a device that waits, at the server's terminal (``june devices approve <id>``). What it
        needs is what the phone's request does: the device's own key is fixed, and a browser has one only once it has made
        its passkey, so one that hasn't can't be approved yet. Returns the device, or None if there is no such device.
        ``409`` when it isn't waiting, has no check code yet, or its hour is over."""
        with self._changing():
            found = self._by_id(device_id)
            if found is None:
                return None
            if not is_held(found):
                raise ApiError(409, "conflict", "That device isn't waiting for approval.")
            ends = wait_ends(found)
            if ends is not None and clock.now() >= ends:
                raise ApiError(409, "conflict", "Its hour ran out, so it will be removed. It has to pair again.")
            if not found.get("check_code"):
                raise ApiError(409, "conflict", "This browser has not made its passkey yet. Try again once it has.")
            seen = proof(found)
        if not self.let_in(device_id, seen, by):
            raise ApiError(409, "conflict", "The device changed. Look at it again.")
        return self.by_id(device_id)

    def wait_on(self, device_id: str, proposal_id: str) -> None:
        """Note the ``device.add`` proposal a device waits on, for ``GET /devices``."""
        with self._changing():
            for record in self._devices.values():
                if record["id"] == device_id:
                    record["waiting_on"] = proposal_id
                    self._save()
                    return

    def can_approve(self, record: dict | None) -> bool:
        """Whether a device can approve now: an ``app`` device that was let in, and either signs or, without keys,
        while signed only is off. A browser never approves unsigned: it needs its passkey."""
        if not record or scope_of(record) != "app" or not record.get("let_in", True):
            return False
        if is_web(record):
            return signs(record)
        return signs(record) or self.moving.may_approve_unsigned(record["id"])

    def unsigned_approvers(self) -> int:
        """How many ``app`` devices can approve without a signature now (the gate's ``unsigned_approvers``).
        A browser never counts: it approves only with its passkey."""
        return sum(1 for record in self.records() if self.can_approve(record) and not signs(record) and not is_web(record))

    # -- browsers (contract 0.11, Web client) --

    def _by_id(self, device_id: str) -> dict | None:
        return next((record for record in self._devices.values() if record["id"] == device_id), None)

    def may_enroll(self, record: dict) -> bool:
        """Whether a browser may still make its passkey: no more than ``ENROLL_SECONDS`` after it paired."""
        try:
            paired = dt.datetime.fromisoformat(str(record.get("paired_at"))).timestamp()
        except ValueError:
            return False
        return self._epoch() - paired <= ENROLL_SECONDS

    def set_passkey(self, device_id: str, passkey: dict) -> dict:
        """A browser's one passkey. Like keys sent with ``PUT /devices/keys``: it may approve at once only when no other
        device signs; otherwise it waits to be let in. A second passkey, or one another browser has, is ``409``, and
        so is one made more than ``ENROLL_SECONDS`` after pairing."""
        with self._changing():
            found = self._by_id(device_id)
            if found is None or not is_web(found):
                raise ApiError(401, "unauthorized", "Sign in again")
            if found.get("passkey"):
                raise ApiError(409, "conflict", "This browser already has a passkey.")
            if not self.may_enroll(found):
                raise ApiError(409, "conflict", TOO_LATE)
            if any((record.get("passkey") or {}).get("credential_id") == passkey["credential_id"] for record in self._devices.values()):
                raise ApiError(409, "conflict", "That passkey is already in use. Sign in with it instead.")
            others_sign = bool(self._signers())  # before its own passkey is set, or it would count itself
            if scope_of(found) == "app":
                # The first app device on a setup turns signed only on once it can sign (as a phone with keys does).
                self.moving.passkey_made(device_id)
            found["passkey"] = dict(passkey)
            found["check_code"] = _code_for(found)
            if not is_held(found):  # a browser that paired while a device signed already waits, for its whole hour
                found["let_in"] = scope_of(found) == "app" and not others_sign
                found["held"] = False
            self._begin_wait(found)
            self._save()
            return _public(found)

    def by_passkey(self, credential_id: str) -> dict | None:
        """The browser this passkey belongs to, if any."""
        with self._lock:
            self._reload()
            found = next(
                (record for record in self._devices.values()
                 if is_web(record) and (record.get("passkey") or {}).get("credential_id") == credential_id),
                None,
            )
            return _public(found) if found is not None else None

    def passkey_used(self, device_id: str, count: int) -> bool:
        """Keep a passkey's new sign count. False, and nothing kept, if it isn't above the one kept (unless both are 0,
        as synced passkeys send): checked again here, under the lock, so two answers at once can't both pass."""
        with self._changing():
            found = self._by_id(device_id)
            passkey = (found or {}).get("passkey")
            if not passkey or passkey.get("stopped"):
                return False
            stored = int(passkey.get("sign_count") or 0)
            if (stored != 0 or count != 0) and count <= stored:
                return False
            if count != stored:
                passkey["sign_count"] = count
                self._save()
            return True

    def stop_passkey(self, device_id: str) -> dict | None:
        """This browser's passkey may have been copied: it approves nothing again, and doesn't sign in. Pairing again
        is the way back. Returns the device, or None if it's gone."""
        with self._changing():
            found = self._by_id(device_id)
            if found is None or not found.get("passkey"):
                return None
            found["passkey"]["stopped"] = True
            # Its sign-ins end with the same write: none comes back after a restart, even if the sessions file
            # couldn't be saved.
            found["sessions_after"] = self._epoch()
            self._save()
            return _public(found)

    def seen_id(self, device_id: str) -> None:
        """Note that a browser was used (it has no token to look it up by)."""
        with self._lock:
            digest = next((key for key, record in self._devices.items() if record["id"] == device_id), None)
            record = self._devices.get(digest) if digest else None
        if digest and record is not None:
            self._seen(digest, record)

    def listing(self) -> list[dict]:
        """The paired devices, oldest first: id, name, paired_at and last_seen. Never a token or its hash.
        Apps that signed in over MCP are devices too (contract 0.10): they also have ``scope`` ``mcp``,
        ``via`` ``sign_in`` and ``returns_to``, the origin their sign-in returns to."""
        with self._lock:
            self._reload()
            found = [
                {
                    "id": record["id"],
                    "device_name": clean_name(record.get("device_name")),
                    "paired_at": record.get("paired_at") or "",
                    "last_seen": record.get("last_seen") or "",
                    "waiting_until": _public(record)["wait_until"],  # None for a device that is in
                    "check_code": record.get("check_code"),
                }
                for record in self._devices.values()
            ]
        found += self._sign_ins()
        return sorted(found, key=lambda item: item["paired_at"])

    def revoke_id(self, device_id: str, because: str | None = None, by: str = "", actor: str = "", once: bool = False) -> dict | None:
        """Remove the device with this id. Its token stops working at once. None if there is no such device.
        For an app that signed in, that ends its connection: its access and refresh tokens.

        A device that was waiting, or one removed ``because`` its request ran out (``"expired"``), is remembered, so it is
        told what happened when it comes back: ``"denied"`` unless ``because`` says otherwise. ``by`` and ``actor`` are the
        name and id of what removed it (a device, ``terminal``), for the log. ``once``: nothing will try again (a command
        that ends), so a removal that could not be saved is not one, and the log line says the device is still paired."""
        with self._changing():
            for digest, record in self._devices.items():
                if record["id"] == device_id:
                    was_held = is_held(record)
                    del self._devices[digest]
                    unsaved = self._save_removal(digest)
                    # removed in effect, written or not yet (saving.py): in the log either way, and the line says which
                    how = "" if unsaved is None else ("could not be saved, so it is still paired" if once else "not saved yet")
                    self._noted("device_removed", record, by or "server", actor, how)
                    removed = {**record, "device_name": clean_name(record.get("device_name"))}
                    break
            else:
                removed = None
            if removed is not None and (was_held or because) and not (once and unsaved is not None):
                # (not for a removal a command could not save: that is not one, the device is still paired and still waits)
                state = because or "denied"
                cookies = self.cookies_of(device_id) if self.cookies_of is not None else []
                self.remember_not_approved([digest, *cookies], state, removed["device_name"])
                if was_held:
                    self._event(state, _public(removed), "the device itself" if actor and actor == device_id else by)
        if removed is not None:
            self._gone(removed)
            if unsaved is not None:
                raise RemovalNotSaved(unsaved)
            return removed
        app = next((item for item in self._sign_ins() if item["id"] == device_id), None)
        if app is not None and self._connections().revoke(device_id):
            self._noted("device_removed", app, by or "server", actor, "an app that signed in")
            return app
        return None

    # -- apps that signed in over MCP: kept by the connect store, listed and removed here --

    def _connections(self):
        from .connect.store import Connections  # late: the connect package imports the whole server

        return Connections(self._dir / "connect", now=self._epoch)

    def _sign_ins(self) -> list[dict]:
        if not (self._dir / "connect" / "access.json").is_file():
            return []
        stamp = lambda seconds: iso(dt.datetime.fromtimestamp(seconds)) if seconds else ""  # noqa: E731
        return [
            {
                "id": link["id"],
                "device_name": clean_name(link.get("name")) or "An app",
                "paired_at": stamp(link.get("created")),
                "last_seen": stamp(link.get("last_used")),
                "scope": "mcp",
                "via": "sign_in",
                "returns_to": ", ".join(link.get("returns_to") or []),  # every origin it registered, most often one
            }
            for link in self._connections().connections()
        ]

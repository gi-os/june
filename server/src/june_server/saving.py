"""Saving what the owner changed, even when the disk is full (issue 549).

A change that was not saved must never look done: a restart undoes it, and for a change that makes June safer that is the
wrong way round. Two rules and a reserve, in one place, for every store that writes such a change.

**A change that takes power away** (a pause, a stricter setting, a "never send", a grant ended) is applied in memory first
and then written. If the write fails it stays applied, the answer is a 503 that says in plain words it is not saved and a
restart would undo it, and the server keeps trying (on a timer, and after any later write that works) until it is saved.
It says when it is. Never a 200, never a 500.

**A change that gives power away** (a phone paired, a looser setting, a new grant) is written first, and applied only
if the write worked. If it fails nothing changed, and the 503 says so.

**A reserve.** The data folder holds a file of about a megabyte (``.reserve``) that nothing reads. When a write that
takes power away fails for lack of space, the reserve is deleted and the write is tried again, and the disk problem is
raised (``Saver.problem``: the gate's ``problem``, a card on Today and ``june doctor`` say so). So the first try works in
nearly every real case. When there is room again the reserve comes back and the problem goes. The reserve is a file in the
folder, so the command line (``june pause``) and the server share it.

Use it::

    store.apply(change)                          # takes power away: in memory first
    saver.write(path, text, takes=True)          # raises NotSaved (503): the change stays, and is retried

    saver.write(path, text, takes=False)         # gives power: written first, raises NotSaved: nothing changed
    store.apply(change)
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from .errors import ApiError

log = logging.getLogger("june.saving")

RESERVE = ".reserve"
RESERVE_BYTES = 1 << 20
SPACE = (errno.ENOSPC, errno.EDQUOT)  # no room left on the disk, or in the account's share of it
ROOM_FOR_RESERVE = 4  # the reserve is made again once there are this many times its size free


class NotSaved(ApiError, ValueError):
    """A change could not be written. ``kept`` says whether it is in effect all the same (it took power away), and ``why``
    is the reason in a few words ("the disk is full"). It is a 503 for a route, and a ``ValueError`` for the command line,
    which prints its words."""

    def __init__(self, message: str, kept: bool, why: str = "") -> None:
        ApiError.__init__(self, 503, "unavailable", message)
        self.kept = kept
        self.why = why


def _is_space(problem: OSError) -> bool:
    return problem.errno in SPACE


def cause(problem: OSError) -> str:
    """Why a write failed, in a few plain words, never with the path."""
    if _is_space(problem):
        return "the disk is full"
    return " ".join(str(problem.strerror or "it could not be written").split())[:80]


def words(problem: OSError, takes: bool) -> str:
    """What the owner reads when a write failed, in a few plain words, without the path."""
    if _is_space(problem):
        if takes:
            return "June couldn't save that because the disk is full. It is on now, but a restart would undo it. Free some space on the server's disk and June saves it."
        return "June couldn't save that because the disk is full, so nothing changed. Free some space on the server's disk and try again."
    why = " ".join(str(problem.strerror or "it could not be written").split())[:80]
    if takes:
        return f"June couldn't save that ({why}). It is on now, but a restart would undo it. June keeps trying."
    return f"June couldn't save that ({why}), so nothing changed. Check the server's data folder and try again."


def free_space(folder: Path) -> int:
    probe = folder
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def put(path: Path, text: str, mode: int = 0o600) -> None:
    """Write ``text`` to ``path`` in one piece, so that it is never half there and never readable by others, not even for
    a moment. The file is on the disk (not only in the system's memory) before it replaces the old one."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, scratch = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), mode)
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


_write_bytes: Callable[[int, memoryview], int] = os.write  # how the bytes of a line go out: a test stands in for the disk with its own


def append_line(path: Path, line: str, mode: int = 0o600) -> None:
    """Add one line to a log, whole or not at all, and ``NotSaved`` (a 503 in words, ``kept`` false: nothing changed) when
    it can't be. A disk that takes only part of the line (a full one) is cut back to where the line began, so the log never
    holds half a line for the next one to be glued to. This is for what only gives something (a chat message): it never
    takes the reserve, which is kept for a change that takes power away."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, mode)
    except OSError as problem:
        raise NotSaved(words(problem, takes=False), kept=False, why=cause(problem)) from None
    try:
        size = os.fstat(fd).st_size
        rest = memoryview(line.encode("utf-8"))
        try:
            while rest:
                written = _write_bytes(fd, rest)
                if not written:
                    raise OSError(errno.EIO, "short write")
                rest = rest[written:]
        except OSError:
            with contextlib.suppress(OSError):  # the next writer finds it as it is, and says why it can't write
                if os.fstat(fd).st_size > size:
                    os.ftruncate(fd, size)
            raise
    except OSError as problem:
        raise NotSaved(words(problem, takes=False), kept=False, why=cause(problem)) from None
    finally:
        os.close(fd)


FIX = "Free some space on the server's disk."


def disk_problem(folder: Path | None, free: Callable[[Path], int] | None = None, reserve: int = RESERVE_BYTES) -> tuple[str, bool] | None:
    """What is wrong with the room to save in ``folder``: (what, whether the disk is full), or None when there is room. The
    reserve being gone matters only when there is little room: the server makes it again at its next start, or as soon as
    there is room. The gate's ``problem`` and the card on Today say ``what`` and ``FIX`` as one sentence; ``june doctor`` shows
    the two halves apart."""
    if folder is None:
        return None
    try:
        has, room = (folder / RESERVE).exists(), (free or free_space)(folder)
    except OSError:
        return None
    if room < reserve:
        return "The server's disk is full, so June can't save what you change.", True
    if room < ROOM_FOR_RESERVE * reserve and (not has or room < 2 * reserve):
        return "The server's disk is nearly full, so June has no spare room to save the next change with.", False
    return None


class Saver:
    """The one way a change that matters is written. One per server, handed to each store (``store.saver = saver``);
    a store without one has a plain one that only turns a failed write into ``NotSaved``.

    A file that a second process can change too (devices.json, with ``june devices revoke``) must pass ``again`` to ``write``:
    what waits is then the store's own way of writing it from the file as it is when there is room, never an old copy of the
    text, which would go over what the other process wrote since.

    ``writer(path, text, mode)`` writes a file, and ``free(folder)`` says how much room there is: a test gives them its own."""

    def __init__(
        self, folder: Path | None = None, *, writer: Callable[[Path, str, int], None] | None = None,
        free: Callable[[Path], int] | None = None, reserve: int = RESERVE_BYTES,
    ) -> None:
        self.folder = Path(folder) if folder is not None else None
        # Looked up when used, so a test can stand in for the disk without handing every store its own writer.
        self._writer = writer or (lambda path, text, mode: put(path, text, mode))
        self._free = free or (lambda folder: free_space(folder))
        self._reserve = reserve
        self._lock = threading.RLock()
        self.pending: dict[Path, tuple[str, int]] = {}  # the newest text of each file that could not be written
        # For a file that another process can change too (devices.json): the store's own way to write it again, built from
        # the file as it is then. What waits is the store's unsaved change, not this text: a stale copy must never go over
        # what another process wrote since. ``retry`` calls it with no lock of this saver held, so the store takes its own first.
        self.again: dict[Path, Callable[[], None]] = {}
        # Told when what the owner should know changes, as ``(kind, words)``: ``waiting`` (a change is on but not saved),
        # ``full`` or ``nearly`` (the disk), and when it is over ``saved`` (what waited is on the disk now) or ``room``.
        # Set by the server.
        self.on_news: Callable[[str, str], None] | None = None
        self._told = ""
        self._kind = ""

    # --- the reserve ---

    @property
    def reserve_path(self) -> Path | None:
        return self.folder / RESERVE if self.folder is not None else None

    def start(self) -> None:
        """Make the reserve if it isn't there. Not enough room for it is the problem already."""
        with self._lock:
            self._restock()
        self._tell()

    def _restock(self) -> None:
        """Make the reserve again once there is room for it. Holding the lock."""
        path = self.reserve_path
        if path is None or path.exists():
            return
        try:
            if self._free(self.folder) < ROOM_FOR_RESERVE * self._reserve:
                return  # not yet: the problem stays
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(descriptor, bytes(self._reserve))  # zeros: written out, not left as a hole, so the room is really held
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)  # half a reserve holds nothing

    def _use_reserve(self) -> bool:
        """Give the reserve back to the disk. False if there was none."""
        path = self.reserve_path
        if path is None:
            return False
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def make_room(self) -> bool:
        """Give the reserve back to the disk, for a write that has to go through (a line of the gate's log). False if there was
        none. The disk problem is raised until there is room to make it again; the server's timer says so."""
        with self._lock:
            return self._use_reserve()

    # --- the write ---

    def write(
        self, path: Path, text: str, *, takes: bool, mode: int = 0o600, again: Callable[[], None] | None = None,
    ) -> None:
        """Write ``text`` to ``path``. ``takes``: the change takes power away and is already applied in memory, so a failure
        keeps it and is retried; otherwise it gives power and nothing has been applied yet, so a failure drops it. Raises
        ``NotSaved`` when it could not be written. ``again``: for a file another process changes too, the store's own way to
        write it later, instead of this text (it must read the file as it is then, under the store's own lock)."""
        path = Path(path)
        failed: NotSaved | None = None
        with self._lock:
            try:
                self._write(path, text, mode)
            except OSError as problem:
                if takes and _is_space(problem) and self._use_reserve():
                    # The first try works in nearly every real case: the megabyte held for this goes to it. The reserve
                    # being gone is the disk problem, until there is room to make it again.
                    try:
                        self._write(path, text, mode)
                        problem = None
                    except OSError as second:
                        problem = second
                if problem is not None:
                    failed = self._failed(path, text, mode, takes, problem)
                    if takes and again is not None:
                        self.again[path] = again  # a failed write that gives power (``takes=False``) leaves what waits as it was
                else:
                    self.pending.pop(path, None)  # the reserve made room, and this is the newest text of the file
                    self.again.pop(path, None)
            else:
                self.pending.pop(path, None)  # a newer write of this file replaces one that was waiting
                self.again.pop(path, None)
                self._after_success(path)
        self._tell()
        if failed is not None:
            raise failed

    def _write(self, path: Path, text: str, mode: int) -> None:
        self._writer(path, text, mode)

    def _failed(self, path: Path, text: str, mode: int, takes: bool, problem: OSError) -> NotSaved:
        if takes:
            self.pending[path] = (text, mode)  # until it is saved, or something newer is
            log.warning("Couldn't save %s (%s). It is applied, and kept to try again.", path.name, problem.strerror)
        else:
            log.warning("Couldn't save %s (%s). Nothing was changed.", path.name, problem.strerror)
        return NotSaved(words(problem, takes), kept=takes, why=cause(problem))

    def _after_success(self, written: Path | None) -> None:
        """A write worked, so there is room, or the folder is fine again: try what was waiting, and the reserve."""
        for path, (text, mode) in list(self.pending.items()):
            if path == written or path in self.again:  # the store writes its own again, in ``retry``
                continue
            try:
                self._write(path, text, mode)
            except OSError:
                continue
            del self.pending[path]
            log.info("Saved %s, which was waiting.", path.name)
        self._restock()

    def cancel(self, path: Path) -> None:
        """A change that was waiting to be saved is not wanted any more (the pause was lifted): forget it."""
        with self._lock:
            self.pending.pop(Path(path), None)
            self.again.pop(Path(path), None)
        self._tell()

    def retry(self) -> int:
        """Try again what could not be written, and make the reserve. The server calls it on a timer. How many are
        still waiting."""
        with self._lock:
            self._after_success(None)
            hand_back = [(path, work) for path, work in self.again.items() if path in self.pending]
        for path, work in hand_back:  # with no lock of ours held: the store takes its own, then writes through ``write``
            try:
                work()
            except NotSaved:
                pass  # still no room: it is waiting again
            except Exception:
                log.exception("Couldn't write %s again", path.name)
        with self._lock:
            waiting = len(self.pending)
        self._tell()
        return waiting

    # --- what the owner is told ---

    @property
    def problem(self) -> str:
        """What is wrong with saving, in words for the owner, or "". The gate's ``problem`` and ``june doctor`` say this.
        Read from the disk as it is now: changes that are waiting, the reserve gone, little room left."""
        with self._lock:
            return self._trouble()[1]

    def _trouble(self) -> tuple[str, str]:
        """What is wrong, as (``waiting``, ``full`` or ``nearly``) and the words, or ("", "") when nothing is. Holding the lock."""
        waiting = len(self.pending)
        if waiting:
            these = "These changes are" if waiting > 1 else "This change is"
            return "waiting", f"{these} not saved yet, because the disk is full or can't be written. {'They are' if waiting > 1 else 'It is'} on now, but a restart would undo {'them' if waiting > 1 else 'it'}. {FIX}"
        found = disk_problem(self.folder, self._free, self._reserve)
        return ("full" if found[1] else "nearly", f"{found[0]} {FIX}") if found else ("", "")

    def _tell(self) -> None:
        """Say so, once, when what is wrong changes. Outside the lock: what is told may touch other stores."""
        with self._lock:
            kind, now = self._trouble()
            was, self._kind = self._kind, kind
            changed, self._told = now != self._told, now
        if not changed or self.on_news is None:
            return
        try:
            if was == "waiting" and kind != "waiting":
                self.on_news("saved", "")  # what waited is on the disk now, whatever else is still wrong
            if kind:
                self.on_news(kind, now)
            elif was != "waiting":
                self.on_news("room", "")
        except Exception:
            log.exception("Couldn't tell you about a saving problem")

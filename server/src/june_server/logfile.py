"""Keeps the server's log from growing for ever.

In the background June's output (standard output and error) goes to one file, ``~/Library/Logs/june-server.log`` on a
Mac, and nothing ever shortened it. ``keep_log_small`` starts a thread that looks at the file once a minute. When it is
over ``MAX_BYTES`` it moves the file to ``june-server.log.1`` (the older ones one number up, the one past ``KEEP``
deleted) and points the server's output at a new file with the old name. So the log never takes much more than
``(KEEP + 1) * MAX_BYTES``.

It acts only when standard output or error is a file. A terminal, a pipe (Docker) and journald (a Linux service) have
nothing to move: Docker is asked to keep its own log short in ``deploy/compose.example.yaml``, and journald keeps its own.
"""

from __future__ import annotations

import logging
import os
import stat
import sys
import threading
import time
from pathlib import Path

__all__ = ["KEEP", "MAX_BYTES", "keep_log_small", "rotate"]

MAX_BYTES = 5 * 1024 * 1024  # a file is moved aside once it is bigger than this
KEEP = 3  # older files kept next to it: june-server.log.1 (the newest) to june-server.log.3
LOOK_EVERY = 60.0  # seconds between looks at its size

log = logging.getLogger("june.logfile")


def _path_of(fd: int) -> Path | None:
    """Where the file ``fd`` writes to is: macOS asks the system, Linux reads /proc. None when neither can say."""
    try:
        import fcntl

        raw = fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024)  # macOS
        return Path(os.fsdecode(raw.split(b"\0", 1)[0]))
    except (ImportError, AttributeError, OSError):
        pass
    try:
        return Path(os.readlink(f"/proc/self/fd/{fd}"))  # Linux
    except OSError:
        return None


def _is_file(fd: int) -> bool:
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        return False


def rotate(path: Path, keep: int = KEEP) -> None:
    """Move ``path`` to ``path.1``, each older file one number up, and let the one past ``keep`` go.

    With no ``path`` there is nothing to move, and the older files stay where they are."""
    if not path.exists():
        return
    for number in range(max(keep, 1), 0, -1):
        newer = path if number == 1 else path.with_name(f"{path.name}.{number - 1}")
        if newer.exists():
            os.replace(newer, path.with_name(f"{path.name}.{number}"))


def _look(max_bytes: int, keep: int, fds: tuple[int, ...]) -> list[Path]:
    """One look: every file ``fds`` write to that is over ``max_bytes`` is moved aside and replaced. Returns those files."""
    moved: list[Path] = []
    seen: set[tuple[int, int]] = set()
    for fd in fds:
        try:
            info = os.fstat(fd)
        except OSError:
            continue
        which = (info.st_dev, info.st_ino)
        if not stat.S_ISREG(info.st_mode) or which in seen:
            continue
        seen.add(which)
        if info.st_size <= max_bytes:
            continue
        path = _path_of(fd)
        try:
            if path is None or os.stat(path).st_ino != info.st_ino:
                continue  # deleted, or renamed by someone else: not ours to move
        except OSError:
            continue
        sys.stdout.flush()
        sys.stderr.flush()
        rotate(path, keep)
        new = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, stat.S_IMODE(info.st_mode))
        try:
            for other in fds:
                if _is_file(other) and (os.fstat(other).st_dev, os.fstat(other).st_ino) == which:
                    os.dup2(new, other)
        finally:
            os.close(new)
        moved.append(path)
    return moved


def keep_log_small(
    max_bytes: int = MAX_BYTES, keep: int = KEEP, every: float = LOOK_EVERY, fds: tuple[int, ...] = (1, 2)
) -> threading.Thread | None:
    """Start the thread that keeps the file the server writes to under ``max_bytes``, with ``keep`` older ones.

    Returns None, and starts nothing, when none of ``fds`` (standard output and error) is a file."""
    if not any(_is_file(fd) for fd in fds):
        return None

    def run() -> None:
        failed = ""
        while True:
            time.sleep(every)
            try:
                for path in _look(max_bytes, keep, fds):
                    log.info("Moved the log to %s.1 and started a new one", path.name)  # the first line of the new file
                failed = ""
            except Exception as problem:  # a full disk or a folder that can't be written is one bad look, not the end of them
                if str(problem) != failed:
                    log.warning("Couldn't move the log aside, so it keeps growing: %s", problem)
                failed = str(problem)

    thread = threading.Thread(target=run, name="june-log", daemon=True)
    thread.start()
    return thread

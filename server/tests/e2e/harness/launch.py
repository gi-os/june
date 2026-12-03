"""Start the server for an end-to-end test: ``june_server.cli.main``, with the clock movable when a test asks.

This file is run as a program (``python launch.py --config ... --port ...``), not imported. Without
``JUNE_E2E_CLOCK_FILE`` it does nothing but call the server's own entry point. With it, ``clock.now`` (the one
clock the server's code reads, 190-odd places) is moved by the number of seconds the file holds, the same thing
the unit tests do with ``monkeypatch.setattr(clock, "now", ...)``, but across a process boundary: the test writes
the file, the server's next ``clock.now()`` sees it. The wiki dates a new fact with its own clock
(``memory.store._now``), which is made to follow ``clock.now``, as ``conftest.pinned_day`` does.

Time that is not ``clock.now`` (monotonic timers, the pairing window, a model's own clock) does not move.
"""

from __future__ import annotations

import datetime as dt
import os
import signal
import sys
import threading
import time


def _offset_reader(path: str):
    """Seconds to add, re-read only when the file changes (a stat is cheap; ``clock.now`` is called a lot)."""
    seen: dict = {"stamp": None, "seconds": 0.0}

    def seconds() -> float:
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            return 0.0
        if stamp != seen["stamp"]:
            try:
                with open(path, encoding="utf-8") as handle:
                    seen["seconds"] = float(handle.read().strip() or 0)
            except (OSError, ValueError):
                seen["seconds"] = 0.0
            seen["stamp"] = stamp
        return seen["seconds"]

    return seconds


def move_clock(path: str) -> None:
    from june_server import clock
    from june_server.memory import store as memory_store

    real_now = clock.now
    seconds = _offset_reader(path)

    def now() -> dt.datetime:
        return real_now() + dt.timedelta(seconds=seconds())

    clock.now = now
    memory_store._now = lambda: clock.now()


def die_with_the_test() -> None:
    """A server left running by a test run that was killed (a time-out ends the whole run) must not stay: when the
    process that started this one is gone, stop, politely first and then for good."""
    parent = os.getppid()

    def watch() -> None:
        while True:
            time.sleep(1.0)
            if os.getppid() != parent:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(15.0)
                os._exit(1)

    threading.Thread(target=watch, daemon=True, name="e2e-parent-watch").start()


def main() -> None:
    die_with_the_test()
    clock_file = os.environ.get("JUNE_E2E_CLOCK_FILE")
    if clock_file:
        move_clock(clock_file)
    from june_server.cli import main as serve

    serve(sys.argv[1:])


if __name__ == "__main__":
    main()

"""How many files the server may have open at once."""

from __future__ import annotations

__all__ = ["LOW", "ROOM_FOR_FILES", "make_room_for_files"]

ROOM_FOR_FILES = 4096
LOW = 1024  # below this the server says so at start: it cannot raise its limit as far as it wants


def make_room_for_files(wanted: int = ROOM_FOR_FILES) -> int:
    """Raise this process's own open-file limit, as far as the machine allows, and say what it is now.

    A Mac gives a process 256 open files unless something asks for more, a background service included. June holds 13 to
    16 in ordinary use, but a busy hour (a phone polling, a stream open, mail, jobs, commands and model calls at once)
    can reach 256, and then the server answers "Internal Server Error" and cannot write its log, and a new connection
    is reset. The hard limit is usually far higher, or none, and a process may raise its soft limit up to it.

    Asking for less than the limit in force never lowers it. Where the limit cannot be raised (a hard limit that is
    low, or no ``resource`` module on this system), it is left as it is."""
    try:
        import resource
    except ImportError:  # not a Unix: nothing to raise
        return wanted
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
    if soft == resource.RLIM_INFINITY or soft >= target:
        return wanted if soft == resource.RLIM_INFINITY else soft
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError):
        return soft
    return target

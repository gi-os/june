"""The suite gives itself room for its open files (``conftest.make_room_for_files``)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

resource = pytest.importorskip("resource")  # Unix only

TESTS = Path(__file__).resolve().parent


def test_a_run_started_with_a_macs_default_of_256_files_gets_room():
    """In a child, so this run's own limit stays as it is: start at 256, load the suite's setup, read the limit."""
    code = (
        "import resource, sys\n"
        "soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
        "resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import conftest\n"
        "print(resource.getrlimit(resource.RLIMIT_NOFILE)[0], hard, conftest.ROOM_FOR_FILES)\n"
    )
    done = subprocess.run([sys.executable, "-c", code, str(TESTS)], capture_output=True, text=True, check=True)
    soft, hard, wanted = (int(part) for part in done.stdout.split())
    assert soft == (wanted if hard == resource.RLIM_INFINITY else min(wanted, hard))
    assert soft > 256


def test_a_limit_that_is_already_high_is_left_alone():
    from conftest import make_room_for_files

    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    assert make_room_for_files(wanted=16) in (soft, 16)  # asking for less never lowers it
    assert resource.getrlimit(resource.RLIMIT_NOFILE)[0] == soft

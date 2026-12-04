"""The suite and the server give themselves room for their open files (``june_server.limits``)."""

from __future__ import annotations

import os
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
        "from june_server.limits import ROOM_FOR_FILES\n"
        "print(resource.getrlimit(resource.RLIMIT_NOFILE)[0], hard, ROOM_FOR_FILES)\n"
    )
    done = subprocess.run([sys.executable, "-c", code, str(TESTS)], capture_output=True, text=True, check=True)
    soft, hard, wanted = (int(part) for part in done.stdout.split())
    assert soft == (wanted if hard == resource.RLIM_INFINITY else min(wanted, hard))
    assert soft > 256


def test_a_limit_that_is_already_high_is_left_alone():
    from june_server.limits import make_room_for_files

    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    assert make_room_for_files(wanted=16) in (soft, 16)  # asking for less never lowers it
    assert resource.getrlimit(resource.RLIMIT_NOFILE)[0] == soft


# A Mac gives a background service 256 open files (``ulimit -n`` in a terminal says the same). The server starts with
# `main`, so these run it in a child with its own limit lowered first, and a stand-in for uvicorn that says what the
# limit is when the server would start serving.
SERVE = (
    "import resource, sys\n"
    "from june_server import cli\n"
    "soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
    "low = int(sys.argv[2])\n"
    "resource.setrlimit(resource.RLIMIT_NOFILE, (low, low if sys.argv[3] == 'cap' else hard))\n"
    "class Standin:\n"
    "    def __init__(self, config, on_exit): pass\n"
    "    def run(self): print('SOFT', resource.getrlimit(resource.RLIMIT_NOFILE)[0], flush=True)\n"
    "cli.Server = Standin\n"
    "cli.main(['--config', sys.argv[1], '--port', '0'])\n"
)


def serve(tmp_path, low: int, hard: str) -> tuple[int, str]:
    """Start the server in a child whose open-file limit is ``low`` (and, with hard='cap', cannot be raised)."""
    config = tmp_path / "june.local.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    env = {**os.environ, "JUNE_HOME": str(tmp_path / "none")}
    done = subprocess.run(
        [sys.executable, "-c", SERVE, str(config), str(low), hard], capture_output=True, text=True, check=True, env=env, timeout=60
    )
    soft = next(line.split()[1] for line in done.stdout.splitlines() if line.startswith("SOFT "))
    return int(soft), done.stdout


def test_the_server_raises_its_own_limit_when_it_starts(tmp_path):
    from june_server.limits import ROOM_FOR_FILES

    soft, said = serve(tmp_path, low=256, hard="open")
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    assert soft == (ROOM_FOR_FILES if hard == resource.RLIM_INFINITY else min(ROOM_FOR_FILES, hard))
    assert soft > 256
    assert "open only" not in said  # there is nothing to warn about


def test_the_server_says_so_when_its_limit_cannot_be_raised(tmp_path):
    soft, said = serve(tmp_path, low=256, hard="cap")
    assert soft == 256
    assert "Note: this machine lets June open only 256 files at once" in said

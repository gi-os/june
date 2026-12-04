"""The server's log is kept to a size (``june_server.logfile``).

The parts that move descriptors run in a child: a launchd job's standard output and error are one file, and a test
must not point its own at something else."""

from __future__ import annotations

import subprocess
import sys

import pytest

from june_server import service
from june_server.logfile import KEEP, MAX_BYTES, rotate

pytest.importorskip("resource")  # Unix only: it moves file descriptors


def test_the_log_is_moved_aside_with_the_older_ones_one_number_up(tmp_path):
    log = tmp_path / "june-server.log"
    for name, text in {"june-server.log": "now", "june-server.log.1": "before", "june-server.log.2": "older", "june-server.log.3": "oldest"}.items():
        (tmp_path / name).write_text(text)
    rotate(log, keep=3)
    assert not log.exists()  # the server opens a new one
    assert [(tmp_path / f"june-server.log.{number}").read_text() for number in (1, 2, 3)] == ["now", "before", "older"]  # "oldest" went
    assert sorted(path.name for path in tmp_path.iterdir()) == ["june-server.log.1", "june-server.log.2", "june-server.log.3"]


def test_rotating_a_log_with_no_older_files_just_moves_it(tmp_path):
    log = tmp_path / "june-server.log"
    log.write_text("now")
    rotate(log, keep=3)
    assert (tmp_path / "june-server.log.1").read_text() == "now" and not log.exists()
    rotate(log, keep=3)  # nothing there: nothing happens
    assert sorted(path.name for path in tmp_path.iterdir()) == ["june-server.log.1"]


# The server's own output goes where launchd put it. This child is started like that (one file for both), writes more
# than the file may hold, and looks after each pair of lines the way the thread looks every minute.
FILL = (
    "import sys\n"
    "from june_server.logfile import _look\n"
    "for number in range(300):\n"
    "    print('line %03d ' % number + 'x' * 80, flush=True)\n"
    "    print('err  %03d ' % number + 'y' * 80, file=sys.stderr, flush=True)\n"
    "    _look(2000, 2, (1, 2))\n"
)


def test_the_output_moves_to_a_new_file_when_the_old_one_is_big(tmp_path):
    log = tmp_path / "june-server.log"
    with log.open("ab") as out:
        subprocess.run([sys.executable, "-c", FILL], stdout=out, stderr=out, check=True, timeout=120)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["june-server.log", "june-server.log.1", "june-server.log.2"]  # never a third
    texts = {path.name: path.read_text() for path in tmp_path.iterdir()}
    for name, text in texts.items():
        assert len(text) < 2000 + 2 * 90, name  # over the limit by at most what one look can miss
        assert all(line.startswith(("line ", "err  ")) and len(line) == 89 for line in text.splitlines()), name  # whole lines only
    everything = "".join(texts.values())
    assert "line 299" in everything and "err  299" in everything  # what was written last is kept, on standard output and error alike
    assert "line 000" not in everything  # and the oldest went


def test_a_log_file_keeps_the_mode_it_had(tmp_path):
    log = tmp_path / "june-server.log"
    log.touch(mode=0o600)
    log.chmod(0o600)
    with log.open("ab") as out:
        subprocess.run([sys.executable, "-c", FILL], stdout=out, stderr=out, check=True, timeout=120)
    assert {path.stat().st_mode & 0o777 for path in tmp_path.iterdir()} == {0o600}  # the log is private: so is every file of it


# The thread itself: it starts only when the output is a file, and then moves a big one aside by itself.
WATCH = (
    "import os, sys, time\n"
    "from june_server.logfile import keep_log_small\n"
    "thread = keep_log_small(max_bytes=1000, keep=2, every=0.05)\n"
    "if thread is None:\n"
    "    print('none')\n"
    "    raise SystemExit\n"
    "first = os.fstat(1).st_ino\n"
    "print('x' * 3000, flush=True)\n"
    "deadline = time.monotonic() + 60\n"
    "while time.monotonic() < deadline and os.fstat(1).st_ino == first:  # until the output points at a new file\n"
    "    time.sleep(0.05)\n"
    "print('after', flush=True)\n"
)


def test_the_thread_starts_only_when_the_output_is_a_file_and_moves_a_big_one_aside(tmp_path):
    piped = subprocess.run([sys.executable, "-c", WATCH], capture_output=True, text=True, check=True, timeout=120)
    assert piped.stdout.strip() == "none"  # a pipe (Docker) or a terminal: nothing to move
    log = tmp_path / "june-server.log"
    with log.open("ab") as out:
        subprocess.run([sys.executable, "-c", WATCH], stdout=out, stderr=out, check=True, timeout=120)
    assert (tmp_path / "june-server.log.1").read_text().startswith("x" * 3000)  # the big output went to the older file
    assert log.read_text().strip() == "after"  # and the next line to a new one


def test_june_logs_follows_the_file_by_name_so_it_goes_on_after_the_log_is_moved(tmp_path):
    command = service.LaunchAgent(tmp_path).log_command()
    assert command[0] == "tail" and "-F" in command and "-f" not in command


def test_the_limits_are_a_few_megabytes_and_a_few_files():
    assert 1 <= MAX_BYTES // 2**20 <= 20 and 1 <= KEEP <= 10

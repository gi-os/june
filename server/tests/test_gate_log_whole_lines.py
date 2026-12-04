"""The gate's log on a full disk: a line is written whole or not at all (issue 808).

A disk that takes only part of a line used to leave half a line in the log. The next line, from the server or from the terminal,
was written right after it on the same physical line, so neither could be read, ``verify`` said the log was broken from there on,
and the chain started again at 1. Now a write that goes halfway is cut back to where the line began, a line that says what already
happened is kept and written when there is room, and a half line that is found anyway (a power cut) is cut off, kept apart, and
said so in the log's next line and to the owner.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from june_server import sentinel as s
from june_server.saving import RESERVE
from june_server.sentinel import Sentinel, verify_file
from test_real_server import real_settings, start  # noqa: F401 (fixture)
from test_sentinel import Clock, lines, make


@pytest.fixture
def clock():
    return Clock()


class Disk:
    """A stand-in for the disk under the log. With ``room`` set it takes that many more bytes, then takes only part of a line (a
    short write) and then says there is no space left, as a full disk does. With ``room`` left as None it writes as usual."""

    def __init__(self) -> None:
        self.room: int | None = None

    def __call__(self, descriptor, data):
        if self.room is None:
            return os.write(descriptor, data)
        take = min(len(data), self.room)
        if take == 0:
            raise OSError(errno.ENOSPC, "No space left on device")
        written = os.write(descriptor, bytes(data[:take]))
        self.room -= written
        return written


@pytest.fixture
def disk(sentinel):
    stand_in = Disk()
    sentinel._write_bytes = stand_in
    return stand_in


@pytest.fixture
def sentinel(tmp_path, clock):
    return make(tmp_path, clock)


def audit(tmp_path) -> Path:
    return tmp_path / "audit.jsonl"


# --- a write that goes halfway is cut back --------------------------------------------------------------------------


def test_a_write_that_goes_halfway_is_cut_back_and_the_log_keeps_verifying(sentinel, disk, tmp_path):
    sentinel.check_now("command.run", "one")
    before = audit(tmp_path).read_bytes()
    disk.room = 40  # room for part of the next line, then none
    assert sentinel.check_now("command.run", "two").rule == "audit"  # a line that comes before an action: she does not act
    assert audit(tmp_path).read_bytes() == before  # no fragment is left
    disk.room = None
    assert not sentinel.check_now("command.run", "three").denied
    assert verify_file(audit(tmp_path)).ok and [entry["seq"] for entry in lines(audit(tmp_path))] == [1, 2]


def test_a_second_process_adds_its_line_on_a_clean_line_after_a_full_disk(sentinel, disk, tmp_path, clock):
    sentinel.check_now("command.run", "one")
    disk.room = 40
    sentinel.check_now("command.run", "two")
    terminal = make(tmp_path, clock, repair=False)  # the terminal, as a second process on the same file (june devices revoke)
    terminal.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")
    disk.room = None
    sentinel.admin("grant_end", "grant_1", "ended", by="June")  # and the server goes on after the terminal's line
    found = verify_file(audit(tmp_path))
    assert found.ok and found.lines == 3
    assert [(entry["seq"], entry["kind"]) for entry in lines(audit(tmp_path))] == [(1, "command.run"), (2, "device_removed"), (3, "grant_end")]


def test_the_reserve_is_given_to_the_line_when_the_disk_is_full(sentinel, tmp_path):
    sentinel.saver.start()
    reserve = tmp_path / RESERVE
    assert reserve.exists()

    def full_until_the_reserve_is_gone(descriptor, data):
        if reserve.exists():
            if getattr(full_until_the_reserve_is_gone, "tried", False):
                raise OSError(errno.ENOSPC, "No space left on device")
            full_until_the_reserve_is_gone.tried = True
            return os.write(descriptor, bytes(data[:30]))  # part of the line
        return os.write(descriptor, data)

    sentinel._write_bytes = full_until_the_reserve_is_gone
    sentinel.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")
    assert not reserve.exists()  # the megabyte kept for this went to it
    assert sentinel.waiting_lines() == 0
    assert verify_file(audit(tmp_path)).ok
    [entry] = lines(audit(tmp_path))
    assert entry["kind"] == "device_removed" and "late" not in entry  # written whole at once: nothing late about it


# --- a line that says what already happened is kept ---------------------------------------------------------------


def test_a_line_that_could_not_be_written_waits_and_is_written_in_order_with_the_time_it_happened(sentinel, disk, tmp_path, clock):
    sentinel.check_now("command.run", "one")
    before = audit(tmp_path).read_bytes()
    disk.room = 0
    sentinel.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")
    sentinel.record("command.run", "ls", "ok")
    assert sentinel.waiting_lines() == 2
    assert audit(tmp_path).read_bytes() == before  # nothing half written
    happened = clock.now().isoformat()
    clock.advance(600)
    disk.room = None
    sentinel.admin("grant_end", "grant_1", "ended", by="June")
    found = lines(audit(tmp_path))
    assert [entry["kind"] for entry in found] == ["command.run", "device_removed", "command.run", "grant_end"]
    assert [entry.get("late") for entry in found] == [None, True, True, None]
    assert found[1]["ts"] == found[2]["ts"] == happened and found[3]["ts"] != happened  # the time it happened, not the time it was written
    assert verify_file(audit(tmp_path)).ok and sentinel.waiting_lines() == 0


def test_the_servers_timer_writes_what_waits(sentinel, disk, tmp_path):
    disk.room = 0
    sentinel.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")
    assert sentinel.flush_waiting() == 1  # still no room: it waits
    disk.room = None
    assert sentinel.flush_waiting() == 0
    assert [entry["kind"] for entry in lines(audit(tmp_path))] == ["device_removed", "log_back"]  # and a line says it writes again
    assert verify_file(audit(tmp_path)).ok


def test_a_line_that_comes_before_an_action_is_never_kept(sentinel, disk, tmp_path):
    disk.room = 0
    assert sentinel.check_now("command.run", "rm things").rule == "audit"
    with pytest.raises(s.AuditError):
        sentinel.begin("command.run", "rm things")
    assert sentinel.waiting_lines() == 0  # the action did not run, so there is nothing to say later
    disk.room = None
    sentinel.admin("grant_end", "grant_1", "ended", by="June")
    assert [entry["kind"] for entry in lines(audit(tmp_path))] == ["grant_end"]


def test_when_too_many_lines_wait_the_log_says_how_many_it_lost_and_when(sentinel, disk, tmp_path, clock, monkeypatch):
    monkeypatch.setattr(s, "MOST_WAITING", 3)
    disk.room = 0
    for number in range(5):
        sentinel.admin("grant_end", f"grant_{number}", "ended", by="June")
        clock.advance(60)
    assert sentinel.waiting_lines() == 4  # three kept, and the gap that is not in the log yet
    disk.room = None
    assert sentinel.flush_waiting() == 0
    found = lines(audit(tmp_path))
    assert [entry["kind"] for entry in found] == ["log_gap", "grant_end", "grant_end", "grant_end", "log_back"]
    assert [entry.get("target") for entry in found[1:4]] == ["grant_2", "grant_3", "grant_4"]  # the newest are the ones kept, in order
    assert found[0]["detail"].startswith("2 lines could not be written between 2026-12-01T09:00:00+01:00 and 2026-12-01T09:01:00+01:00")
    assert verify_file(audit(tmp_path)).ok


# --- a half line that is found anyway -------------------------------------------------------------------------------


HALF = b'{"seq":2,"ev":"che'


def test_a_half_line_found_before_a_line_is_added_is_cut_off_kept_apart_and_said_so(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    with open(audit(tmp_path), "ab") as handle:
        handle.write(HALF)  # a power cut, or a writer that was killed
    terminal = make(tmp_path, clock, repair=False)  # a command that only looks leaves it
    assert audit(tmp_path).read_bytes().endswith(HALF)
    terminal.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")  # but one that writes may not glue to it
    found = lines(audit(tmp_path))
    assert [entry["kind"] for entry in found] == ["command.run", "audit_repaired", "device_removed"]
    assert "set aside" in found[1]["detail"] and f"({len(HALF)} bytes)" in found[1]["detail"]
    assert verify_file(audit(tmp_path)).ok
    assert (tmp_path / s.HALF_LINES).read_bytes() == HALF + b"\n"
    assert terminal.repairs == [(2, len(HALF))]


def test_a_half_line_cut_off_on_a_full_disk_still_gets_its_line_saying_so_before_the_next_one(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    with open(audit(tmp_path), "ab") as handle:
        handle.write(HALF)
    terminal = make(tmp_path, clock, repair=False)
    full = Disk()
    full.room = 0
    terminal._write_bytes = full
    terminal.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")  # the cut works on a full disk; the line can't be written
    assert audit(tmp_path).read_bytes().count(b"\n") == 1  # no half line is left
    assert terminal.waiting_lines() == 2  # the line saying it was cut is owed, and so is the removal
    full.room = None
    assert terminal.flush_waiting() == 0
    assert [entry["kind"] for entry in lines(audit(tmp_path))] == ["command.run", "audit_repaired", "device_removed", "log_back"]
    assert verify_file(audit(tmp_path)).ok and terminal.repairs == [(2, len(HALF))]


def test_a_half_line_cut_off_at_start_on_a_full_disk_is_owed_and_the_log_still_opens(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    with open(audit(tmp_path), "ab") as handle:
        handle.write(HALF)
    full = Disk()
    full.room = 0
    started = make(tmp_path, clock, write_bytes=full)  # the disk is still full when the server starts
    assert audit(tmp_path).read_bytes().count(b"\n") == 1  # the half line is cut off
    assert started.log_problem() == "" and started.waiting_lines() == 1  # the log is not "unable to open": the line saying so is owed
    full.room = None
    started._write_bytes = os.write
    assert started.flush_waiting() == 0
    assert [entry["kind"] for entry in lines(audit(tmp_path))] == ["command.run", "audit_repaired", "log_back"]
    assert verify_file(audit(tmp_path)).ok and started.repairs == [(2, len(HALF))]


def test_a_server_that_starts_on_half_a_line_cuts_it_off_and_keeps_it_apart(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    with open(audit(tmp_path), "ab") as handle:
        handle.write(HALF)
    again = make(tmp_path, clock)
    assert [entry["kind"] for entry in lines(audit(tmp_path))] == ["command.run", "audit_repaired"]
    assert (tmp_path / s.HALF_LINES).read_bytes() == HALF + b"\n" and again.repairs == [(2, len(HALF))]
    again.check_now("command.run", "two")
    assert verify_file(audit(tmp_path)).ok and verify_file(audit(tmp_path)).lines == 3


def test_a_half_line_that_cannot_be_kept_apart_is_still_cut_off_and_said_so(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    with open(audit(tmp_path), "ab") as handle:
        handle.write(HALF)
    (tmp_path / s.HALF_LINES).mkdir()  # nowhere to keep it (a full disk does the same)
    again = make(tmp_path, clock)
    assert [entry["kind"] for entry in lines(audit(tmp_path))] == ["command.run", "audit_repaired"]
    assert verify_file(audit(tmp_path)).ok and again.repairs


# --- a server tells its owner, once --------------------------------------------------------------------------------


def test_the_owner_is_told_once_of_a_half_line_cut_off_the_log(real_settings):
    data = real_settings.server.data_dir
    Sentinel(data).check_now("command.run", "one")
    with open(data / "audit.jsonl", "ab") as handle:
        handle.write(HALF)
    titles = "Set aside half a line of the log"

    def told(client):
        said = [item for item in client.get("/v1/activity").json()["items"] if item["title"] == titles]
        asked = [message for message in client.get("/v1/chat/messages").json() if message["text"].startswith("My log ended in half a line")]
        return len(said), len(asked)

    client = start(real_settings)
    try:
        assert verify_file(data / "audit.jsonl").ok
        assert [entry["kind"] for entry in lines(data / "audit.jsonl") if entry["kind"] == "audit_repaired"] == ["audit_repaired"]
        assert told(client) == (1, 1)
    finally:
        client.__exit__(None, None, None)
    again = start(real_settings)  # a second start finds nothing to cut and says nothing more
    try:
        assert told(again) == (1, 1)
        assert len([entry for entry in lines(data / "audit.jsonl") if entry["kind"] == "audit_repaired"]) == 1
    finally:
        again.__exit__(None, None, None)


# --- the real case: a volume that is full, and the terminal as the second process --------------------------------------

SERVER = textwrap.dedent(
    """
    import json, resource, signal, sys
    from pathlib import Path
    from june_server.sentinel import Sentinel

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # a file past its limit is an error to catch here, not the end of this process
    data = Path(sys.argv[1])
    server = Sentinel(data)
    for number in range(3):
        server.admin("grant_end", f"grant_{number}", "ended", by="June")
    log = data / "audit.jsonl"
    size = log.stat().st_size
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size + 50, hard))  # the disk takes 50 more bytes: part of a line, never all of it
    server.admin("grant_end", "grant_3", "ended", by="June")
    print(json.dumps({"size": size, "after": log.stat().st_size, "waiting": server.waiting_lines()}))
    """
)

TERMINAL = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from june_server.sentinel import Sentinel

    Sentinel(Path(sys.argv[1]), repair=False).admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")
    """
)


def run_python(code: str, data: Path) -> subprocess.CompletedProcess:
    here = Path(s.__file__).resolve().parent.parent  # the source this test is testing
    return subprocess.run(
        [sys.executable, "-c", code, str(data)], env={**os.environ, "PYTHONPATH": str(here)}, capture_output=True, text=True, check=True,
    )


def test_a_real_short_write_leaves_no_half_line_and_a_terminal_after_it_adds_a_readable_one(tmp_path):
    ran = json.loads(run_python(SERVER, tmp_path).stdout)
    # Where the system holds an appended line to the file size limit (Linux), the kernel takes part of the line, and it is cut
    # back and kept. Where it doesn't (macOS), the line goes in whole. Either way the log holds no half line.
    cut_back = ran["after"] == ran["size"]
    assert ran["waiting"] == (1 if cut_back else 0)
    assert verify_file(audit(tmp_path)).ok
    run_python(TERMINAL, tmp_path)  # the terminal, with room, on the same file
    found = verify_file(audit(tmp_path))
    grants = 3 if cut_back else 4
    assert found.ok and found.lines == grants + 1
    assert [entry["kind"] for entry in lines(audit(tmp_path))] == ["grant_end"] * grants + ["device_removed"]
    assert [entry["seq"] for entry in lines(audit(tmp_path))] == list(range(1, grants + 2))

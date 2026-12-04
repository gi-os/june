"""The gate's log says what happened to it while June wasn't looking (issues 709 and 808's follow-ups).

A log that is missing, shorter than it was, or ends in another line than the one June last wrote is said in the log's next line,
and to the owner once. Lines that could not be written when a process stopped are counted for the next start. A half line cut off
by the terminal is told to the owner by the server. The last line is also kept in a second place beside the log (``audit.state``),
which protects against what happens by accident, not against someone who can rewrite the folder.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

from june_server.sentinel import STATE_FILE, Sentinel, verify_file
from test_devices_command import command, setup_folder
from test_gate_log_whole_lines import HALF, Disk, audit, clock  # noqa: F401 (fixture)
from test_real_server import real_settings, start  # noqa: F401 (fixture)
from test_sentinel import lines, make
from june_server.devices import Devices


def write_three(tmp_path, clock) -> Sentinel:
    first = make(tmp_path, clock)
    for number in range(3):
        first.admin("grant_end", f"grant_{number}", "ended", by="June")
    return first


def state(tmp_path) -> dict:
    return json.loads((tmp_path / STATE_FILE).read_text())


# --- the last line, in a second place ---------------------------------------------------------------------------------


def test_the_last_line_is_kept_beside_the_log_and_follows_every_line(tmp_path, clock):
    first = write_three(tmp_path, clock)
    last = lines(audit(tmp_path))[-1]
    assert state(tmp_path)["seq"] == 3 and state(tmp_path)["hash"] == last["hash"]
    assert (tmp_path / STATE_FILE).stat().st_mode & 0o077 == 0  # the owner only, like the log
    first.admin("grant_end", "grant_3", "ended", by="June")
    assert state(tmp_path)["seq"] == 4


def test_a_log_that_is_missing_at_start_says_so_in_its_first_line_once(tmp_path, clock):
    write_three(tmp_path, clock)
    audit(tmp_path).unlink()
    again = make(tmp_path, clock)
    [entry] = lines(audit(tmp_path))
    assert entry["seq"] == 1 and entry["kind"] == "log_missing" and entry["detail"] == "the log before this one is missing: it ended at line 3"
    assert again.notes == [(1, "log_missing", entry["detail"])] and verify_file(audit(tmp_path)).ok
    make(tmp_path, clock)  # a third start has nothing more to say
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["log_missing"]


def test_a_log_that_is_shorter_than_it_was_says_so(tmp_path, clock):
    write_three(tmp_path, clock)
    kept = audit(tmp_path).read_text().splitlines()[:2]
    audit(tmp_path).write_text("\n".join(kept) + "\n")  # the end of it is gone
    make(tmp_path, clock)
    found = lines(audit(tmp_path))
    assert [item["kind"] for item in found] == ["grant_end", "grant_end", "log_shorter"]
    assert found[-1]["detail"] == "the log is shorter than it was: it ended at line 3, and now ends at line 2"
    assert verify_file(audit(tmp_path)).ok


def test_a_log_whose_last_line_is_not_the_one_remembered_says_so(tmp_path, clock):
    write_three(tmp_path, clock)
    other = tmp_path / "other"
    other.mkdir()
    second = make(other, clock)  # another chain of the same length
    for number in range(3):
        second.admin("grant_end", f"another_{number}", "ended", by="June")
    shutil.copy(other / "audit.jsonl", audit(tmp_path))  # swapped in, as it might be by hand or by a restored backup
    make(tmp_path, clock)
    found = lines(audit(tmp_path))
    assert found[-1]["kind"] == "log_changed" and found[-1]["detail"] == "the last line of the log, line 3, is not the one June last wrote"
    assert verify_file(audit(tmp_path)).ok


def test_a_state_file_that_cannot_be_read_is_ignored(tmp_path, clock):
    write_three(tmp_path, clock)
    (tmp_path / STATE_FILE).write_text("not json {")
    again = make(tmp_path, clock)
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["grant_end"] * 3 and again.notes == []
    again.admin("grant_end", "grant_3", "ended", by="June")
    assert state(tmp_path)["seq"] == 4  # and the next line puts it right


# --- lines that were owed when a process stopped -----------------------------------------------------------------------


def full(sentinel) -> Disk:
    disk = Disk()
    disk.room = 0
    sentinel._write_bytes = disk
    return disk


def test_lines_still_owed_when_a_process_stops_are_counted_at_the_next_start(tmp_path, clock):
    first = make(tmp_path, clock)
    first.admin("grant_end", "grant_0", "ended", by="June")
    full(first)
    first.admin("grant_end", "grant_1", "ended", by="June")
    first.admin("grant_end", "grant_2", "ended", by="June")
    [mine] = state(tmp_path)["owed"].values()
    assert mine["count"] is None  # a marker of this process's own, set when the first line was kept
    first.leave()  # the process ends with two still owed
    [mine] = state(tmp_path)["owed"].values()
    assert mine["count"] == 2
    again = make(tmp_path, clock)
    found = lines(audit(tmp_path))
    assert [item["kind"] for item in found] == ["grant_end", "log_gap"]
    assert found[-1]["detail"].startswith("2 lines could not be written when June last stopped, the first at ")
    assert again.notes[-1][1] == "log_gap" and verify_file(audit(tmp_path)).ok
    assert "owed" not in state(tmp_path)  # said once


def test_a_process_that_is_killed_with_lines_owed_leaves_a_marker_that_says_some_were(tmp_path, clock):
    first = make(tmp_path, clock)
    first.admin("grant_end", "grant_0", "ended", by="June")
    full(first)
    first.admin("grant_end", "grant_1", "ended", by="June")  # kept; and then the process is killed: nothing else runs
    again = make(tmp_path, clock)
    assert lines(audit(tmp_path))[-1]["detail"].startswith("an unknown number of lines could not be written when June last stopped, the first at ")
    assert verify_file(audit(tmp_path)).ok and again.notes[-1][1] == "log_gap"


def test_lines_that_were_written_after_all_clear_the_marker(tmp_path, clock):
    first = make(tmp_path, clock)
    disk = full(first)
    first.admin("grant_end", "grant_0", "ended", by="June")
    assert [item["since"] for item in state(tmp_path)["owed"].values()][0]
    disk.room = None
    assert first.flush_waiting() == 0
    assert "owed" not in state(tmp_path)
    first.leave()
    make(tmp_path, clock)
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["grant_end", "log_back"]  # no gap: nothing was lost


def test_a_cut_whose_line_died_with_the_process_is_written_at_the_next_start(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    with open(audit(tmp_path), "ab") as handle:
        handle.write(HALF)
    tight = Disk()
    tight.room = len(HALF) + 2  # room for the piece that is set aside, and no room for the line that says so
    started = make(tmp_path, clock, write_bytes=tight)
    assert started.waiting_lines() == 1 and (tmp_path / "audit.half-lines").read_bytes() == HALF + b"\n"
    # the process dies here, before there is room: nothing writes the line, and only the piece shows the cut
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["command.run"]
    again = make(tmp_path, clock)
    found = lines(audit(tmp_path))
    assert [item["kind"] for item in found] == ["command.run", "audit_repaired"] and f"({len(HALF)} bytes)" in found[-1]["detail"]
    assert again.repairs == [(2, len(HALF))] and verify_file(audit(tmp_path)).ok
    make(tmp_path, clock)  # counted now: a third start has nothing more to say
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["command.run", "audit_repaired"]


def test_the_count_a_command_leaves_is_not_wiped_by_the_running_server(tmp_path, clock):
    server = write_three(tmp_path, clock)
    terminal = make(tmp_path, clock, repair=False)
    full(terminal)
    terminal.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")  # no room: it can't be written
    assert terminal.waiting_lines() == 1
    terminal.leave()  # and the command ends, leaving the count
    server.admin("grant_end", "grant_3", "ended", by="June")  # the running server writes its next line
    make(tmp_path, clock)  # and then starts again
    found = lines(audit(tmp_path))
    assert found[-1]["kind"] == "log_gap" and found[-1]["detail"].startswith("a line could not be written when June last stopped")
    assert verify_file(audit(tmp_path)).ok and "owed" not in state(tmp_path)


def test_a_command_does_not_report_or_clear_a_running_servers_marker(tmp_path, clock):
    server = make(tmp_path, clock)
    server.admin("grant_end", "grant_0", "ended", by="June")
    disk = full(server)
    server.admin("grant_end", "grant_1", "ended", by="June")  # kept: the server's marker is set, and it is still running
    [theirs] = state(tmp_path)["owed"].values()
    terminal = make(tmp_path, clock, repair=False)
    terminal.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")  # with room: written
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["grant_end", "device_removed"]  # no log_gap: June has not stopped
    assert list(state(tmp_path)["owed"].values()) == [theirs]  # and the server's marker is as it was
    disk.room = None
    assert server.flush_waiting() == 0  # the server writes its own line late, and clears its own marker
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["grant_end", "device_removed", "grant_end", "log_back"]
    assert "owed" not in state(tmp_path)


def a_state_with_a_marker(tmp_path, clock, pid: int) -> None:
    write_three(tmp_path, clock)  # the state beside the log: the last line
    saved = state(tmp_path)
    saved["owed"] = {"other-1a2b3c": {"pid": pid, "since": "2026-12-01T09:00:00+01:00", "count": 2}}
    (tmp_path / STATE_FILE).write_text(json.dumps(saved))


def test_a_marker_of_a_process_that_is_running_is_left_alone_at_a_start(tmp_path, clock):
    a_state_with_a_marker(tmp_path, clock, os.getppid())  # a process that is running, and is not this one
    make(tmp_path, clock)
    assert [item["kind"] for item in lines(audit(tmp_path))] == ["grant_end"] * 3  # no gap: it has not stopped
    assert list(state(tmp_path)["owed"]) == ["other-1a2b3c"]  # and its marker is as it was


def test_a_marker_of_a_process_that_has_ended_is_reported_at_a_start_and_cleared(tmp_path, clock):
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait()
    a_state_with_a_marker(tmp_path, clock, ended.pid)
    make(tmp_path, clock)
    found = lines(audit(tmp_path))
    assert found[-1]["kind"] == "log_gap" and found[-1]["detail"].startswith("2 lines could not be written when June last stopped, the first at 2026-12-01")
    assert "owed" not in state(tmp_path)


def test_a_restart_under_the_same_process_number_reports_its_predecessors_marker(tmp_path, clock):
    """A server in a container has the same process number at every start. A marker under this process's own number, under
    another id, is the one it left before it was killed: nothing else can hold that number while this process runs."""
    first = make(tmp_path, clock)
    first.admin("grant_end", "grant_0", "ended", by="June")
    full(first)
    first.admin("grant_end", "grant_1", "ended", by="June")  # kept: its marker is set, and then it is killed
    [mine] = state(tmp_path)["owed"].values()
    assert mine["pid"] == os.getpid()
    make(tmp_path, clock)  # the restart: the same number, another id
    assert lines(audit(tmp_path))[-1]["kind"] == "log_gap" and "owed" not in state(tmp_path)


# --- a cut made by another process ------------------------------------------------------------------------------------


def test_a_cut_made_by_another_process_is_noted_when_this_one_next_writes(tmp_path, clock):
    server = make(tmp_path, clock)
    server.admin("grant_end", "grant_0", "ended", by="June")
    with open(audit(tmp_path), "ab") as handle:
        handle.write(HALF)
    terminal = make(tmp_path, clock, repair=False)
    terminal.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")  # cuts it, and says so
    assert [kind for _, kind, _ in terminal.notes] == ["audit_repaired"]
    assert server.notes == []  # the server has not looked yet
    server.admin("grant_end", "grant_1", "ended", by="June")
    assert [kind for _, kind, _ in server.notes] == ["audit_repaired"]
    assert verify_file(audit(tmp_path)).ok


def test_the_owner_hears_of_a_cut_the_terminal_made(real_settings):
    client = start(real_settings)
    try:
        data = real_settings.server.data_dir
        with open(data / "audit.jsonl", "ab") as handle:
            handle.write(HALF)
        Sentinel(data, repair=False).admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")  # the terminal cuts it
        client.app.state.sentinel.check_now("command.run", "ls")  # the server writes next: it sees what the terminal wrote
        client.app.state.june._tell_log()
        title = "Set aside half a line of the log"
        assert len([item for item in client.get("/v1/activity").json()["items"] if item["title"] == title]) == 1
        assert any(message["text"].startswith("My log ended in half a line") for message in client.get("/v1/chat/messages").json())
    finally:
        client.__exit__(None, None, None)


# --- a terminal command says when its own line could not be written ------------------------------------------------------


def test_a_removal_whose_line_in_the_log_could_not_be_written_says_so(tmp_path):
    config, registry = setup_folder(tmp_path)
    (tmp_path / "data" / "audit.jsonl").mkdir()  # the log can't be written
    phone = next(item for item in registry.listing() if item["device_name"] == "Sam's iPhone")
    code, out = command(config, "revoke", phone["id"])
    assert code == 0 and "Removed Sam's iPhone" in out
    assert out.splitlines()[-1] == "The log could not be written, so this removal is not in it."  # nothing will write it later
    assert [item["device_name"] for item in Devices(tmp_path / "data").listing()] == ["iPad"]


def test_a_removal_whose_line_in_the_log_was_written_says_nothing_more(tmp_path):
    config, registry = setup_folder(tmp_path)
    phone = next(item for item in registry.listing() if item["device_name"] == "Sam's iPhone")
    code, out = command(config, "revoke", phone["id"])
    assert code == 0 and len(out.splitlines()) == 1 and "log" not in out

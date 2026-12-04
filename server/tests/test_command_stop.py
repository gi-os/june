"""Stopping a task ends the command it is running: the command and what it started, after a short grace time, then a kill."""

import asyncio
import contextlib
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from june_server import gate, sandbox
from june_server.commands import Commands, StopHandle
from june_server.grants import Grants
from june_server.sentinel import Sentinel


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv(sandbox.OFF_VARIABLE, "off")  # these tests are about the process, not the sandbox around it
    workspace = tmp_path / "data" / "workspace"
    workspace.mkdir(parents=True)
    return Commands(workspace, data_dir=tmp_path / "data")


def alive(pid: int) -> bool:
    """Whether a process is still running (a zombie waiting to be collected is not)."""
    for _ in range(20):
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return False
        time.sleep(0.1)
    return True


def wait_for(path: Path, seconds: float = 10) -> str:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.02)
    raise AssertionError(f"{path.name} never came")


def run_in_thread(rig, line, stop):
    out = {}
    thread = threading.Thread(target=lambda: out.update(result=rig.run(line, shell=True, stop=stop)))
    thread.start()
    return thread, out


def test_stopping_ends_a_command_that_would_run_for_a_minute(rig):
    pids = rig.workspace / "pid"
    stop = StopHandle()
    thread, out = run_in_thread(rig, f"echo $$ > pid; sleep 60", stop)
    pid = int(wait_for(pids))
    began = time.monotonic()
    stop.stop()
    thread.join(10)
    assert not thread.is_alive() and time.monotonic() - began < 5
    assert out["result"][0] != 0 and not alive(pid)


def test_stopping_ends_what_the_command_started_too(rig):
    stop = StopHandle()
    thread, out = run_in_thread(rig, "sleep 60 & echo $! > child; echo $$ > pid; wait", stop)
    child, pid = int(wait_for(rig.workspace / "child")), int(wait_for(rig.workspace / "pid"))
    stop.stop()
    thread.join(10)
    assert not alive(pid) and not alive(child)


def test_a_command_that_ignores_the_polite_stop_is_killed_after_the_grace_time(rig):
    stop = StopHandle()
    thread, out = run_in_thread(rig, "trap '' TERM; echo $$ > pid; sleep 60 & wait", stop)  # TERM is ignored here and in its child
    pid = int(wait_for(rig.workspace / "pid"))
    began = time.monotonic()
    stop.stop()
    thread.join(15)
    took = time.monotonic() - began
    assert not thread.is_alive() and not alive(pid) and 1.5 < took < 8  # it was given the grace time first


def test_a_stop_that_comes_before_the_command_has_started_ends_it_as_it_starts(rig):
    stop = StopHandle()
    stop.stop()
    code, output = rig.run("echo hi > ran; sleep 60", shell=True, stop=stop)
    assert code != 0  # ended at once, not after a minute


def test_the_time_limit_ends_the_group_too(rig, monkeypatch):
    from june_server import commands

    monkeypatch.setattr(commands, "TIMEOUT_SECONDS", 1)
    code, output = rig.run("sleep 60 & echo $! > child; wait", shell=True)
    assert code == 124 and "stopped after 1 s" in output
    assert not alive(int(wait_for(rig.workspace / "child")))


def test_a_command_that_finishes_is_as_before(rig):
    assert rig.run("echo hello && echo there >&2", shell=True) == (0, "hello\nthere")
    assert rig.run("exit 3", shell=True)[0] == 3
    assert rig.run("echo hi", shell=True, stop=StopHandle()) == (0, "hi")


needs_sandbox = pytest.mark.skipif(sandbox.backend() is None, reason="needs macOS sandbox-exec or Linux bubblewrap that can start here")


@needs_sandbox
def test_a_sandboxed_command_is_ended_with_its_wrapper_and_children(tmp_path, monkeypatch):
    """Checked by what the command's child would do later, not by its pid: inside the sandbox it has a pid of its own (a pid
    namespace), which means nothing out here."""
    monkeypatch.delenv(sandbox.OFF_VARIABLE, raising=False)
    workspace = tmp_path / "data" / "workspace"
    workspace.mkdir(parents=True)
    commands = Commands(workspace, data_dir=tmp_path / "data")
    stop = StopHandle()
    thread, out = run_in_thread(commands, "echo up > up; (sleep 3; echo late > late) & wait", stop)
    wait_for(workspace / "up")
    stop.stop()
    thread.join(15)
    assert not thread.is_alive()
    time.sleep(4.5)  # long enough for the child, if it were still there, to write its file
    assert not (workspace / "late").exists()


def test_the_gate_waits_for_the_command_to_end_when_the_task_is_cancelled_and_records_it(tmp_path, rig):
    sentinel = Sentinel(tmp_path / "gate")
    door = gate.Gate(sentinel, Grants(tmp_path / "grants.json", just_do_it=sentinel.just_do_it, note=sentinel.admin))
    hand = gate.command(rig, "echo $$ > pid; sleep 60", shell=True)

    async def go():
        decision = await door.check("command.run", "sleep 60", "a long command")
        task = asyncio.create_task(door.do(decision, hand, target="sleep 60", approval="task"))
        await asyncio.to_thread(wait_for, rig.workspace / "pid")
        pid = int((rig.workspace / "pid").read_text())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not alive(pid)  # the cancellation only went on once the command was gone
        return pid

    asyncio.run(go())
    results = [line for line in sentinel.tail(20) if line.get("ev") == "result" and line.get("kind") == "command.run"]
    assert [line["result"] for line in results] == ["cancelled"]  # what the gate's log says about a command that was stopped


def test_a_second_cancel_while_waiting_still_leaves_no_command_running(tmp_path, rig):
    sentinel = Sentinel(tmp_path / "gate")
    door = gate.Gate(sentinel, Grants(tmp_path / "grants.json", just_do_it=sentinel.just_do_it, note=sentinel.admin))
    hand = gate.command(rig, "trap '' TERM; echo $$ > pid; sleep 60 & wait", shell=True)

    async def go():
        decision = await door.check("command.run", "x", "a long command")
        task = asyncio.create_task(door.do(decision, hand, target="x", approval="task"))
        await asyncio.to_thread(wait_for, rig.workspace / "pid")
        pid = int((rig.workspace / "pid").read_text())
        task.cancel()
        await asyncio.sleep(0.2)
        task.cancel()  # cancelled again while it waits for the grace time
        with contextlib.suppress(asyncio.CancelledError):
            await task
        end = time.monotonic() + 10
        while alive(pid) and time.monotonic() < end:
            await asyncio.sleep(0.1)  # the thread that ends it isn't the task's to drop
        return pid

    assert not alive(asyncio.run(go()))


def test_a_timed_out_command_that_left_a_pipe_open_does_not_hang_the_caller(rig, monkeypatch):
    from june_server import commands

    monkeypatch.setattr(commands, "TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(commands, "DRAIN_SECONDS", 1.0)
    began = time.monotonic()
    # A helper in a session of its own holds the output pipe past the group's end: the caller must still get its answer.
    code, output = rig.run("python3 -c \"import subprocess;subprocess.Popen(['sleep','20'],start_new_session=True)\"; sleep 60", shell=True)
    assert code == 124 and time.monotonic() - began < 8


def test_output_that_is_not_text_comes_back_as_text(rig):
    code, output = rig.run("printf 'a\\377b'", shell=True)
    assert code == 0 and output.startswith("a") and output.endswith("b")  # the bad byte is replaced, not an error


def test_a_timed_out_command_that_printed_bad_text_still_says_it_timed_out(rig, monkeypatch):
    from june_server import commands

    monkeypatch.setattr(commands, "TIMEOUT_SECONDS", 1)
    code, output = rig.run("printf 'a\\377b'; sleep 60", shell=True)
    assert code == 124 and "stopped after 1 s" in output


def test_stopping_the_server_ends_a_command_that_is_running(rig, settings):
    """A command is in a session of its own, so nothing ends it with the server unless the server does: stopping the server
    in the middle of one leaves nothing behind."""
    from fastapi.testclient import TestClient

    from june_server.app import create_app

    stop = StopHandle()
    thread, out = run_in_thread(rig, "sleep 60 & echo $! > child; echo $$ > pid; wait", stop)
    child, pid = int(wait_for(rig.workspace / "child")), int(wait_for(rig.workspace / "pid"))
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)):
        pass  # the server starts, then stops (its shutdown ends what is running)
    thread.join(10)
    assert not thread.is_alive()
    assert not alive(pid) and not alive(child)


def test_a_command_that_ended_is_not_kept_for_the_shutdown(rig):
    from june_server import commands

    rig.run("true", shell=True)
    assert not commands._RUNNING
    assert commands.stop_all() == 0


# --- a server that is killed outright ---

SERVER = """
import sys
from pathlib import Path
from june_server import commands

commands.SHELL = sys.argv[3]
workspace = Path(sys.argv[1])
commands.Commands(workspace, data_dir=workspace.parent).run(sys.argv[2], shell=True)
"""

# Each shell that is on this machine runs the wrapper: dash (Debian, Ubuntu) refuses some forms that bash (a Mac's sh) takes.
SHELLS = [path for path in ("/bin/sh", "/bin/dash", "/bin/bash") if os.path.exists(path)]


def run_a_server_that_runs(tmp_path, line, shell):
    """A stand-in for the server: its own process, running one command in the foreground, so the test can kill it by its number."""
    import sys

    workspace = tmp_path / "data" / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parent.parent / "src"
    env = {**os.environ, sandbox.OFF_VARIABLE: "off", "PYTHONPATH": str(source)}
    return subprocess.Popen([sys.executable, "-c", SERVER, str(workspace), line, shell], env=env), workspace


@pytest.mark.parametrize("shell", SHELLS)
def test_a_server_killed_outright_leaves_no_command_behind(tmp_path, shell):
    """The server is killed (SIGKILL, so it runs nothing) in the middle of a command: the command and what it started are gone."""
    import signal

    server, workspace = run_a_server_that_runs(tmp_path, "echo $$ > leader; (sleep 300 & echo $! > child; wait) & echo $! > middle; sleep 300", shell)
    try:
        leader, child, middle = (int(wait_for(workspace / name)) for name in ("leader", "child", "middle"))
        assert alive(leader) and alive(child)
        os.kill(server.pid, signal.SIGKILL)  # the process the test started, by its number
        server.wait(10)
        began = time.monotonic()
        assert not alive(leader) and not alive(child) and not alive(middle)  # nothing is left of it
        assert time.monotonic() - began < 8
    finally:
        if server.poll() is None:
            os.kill(server.pid, signal.SIGKILL)
            server.wait(10)
        for name in ("leader", "child", "middle"):  # whatever the test left, by the numbers it wrote
            number = workspace / name
            if number.exists() and number.read_text().strip().isdigit() and alive(int(number.read_text())):
                os.kill(int(number.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("shell", SHELLS)
def test_a_command_that_ended_normally_is_not_ended_by_its_watcher_and_leaves_none_behind(rig, shell, monkeypatch):
    monkeypatch.setattr("june_server.commands.SHELL", shell)
    """The watcher is told the command is over: it ends by itself, and nothing of it is left running."""
    before = subprocess.run(["ps", "-A", "-o", "command="], capture_output=True, text=True).stdout.count("june-watch")
    code, out = rig.run("echo hello", shell=True)
    assert (code, out) == (0, "hello")
    time.sleep(0.3)
    after = subprocess.run(["ps", "-A", "-o", "command="], capture_output=True, text=True).stdout.count("june-watch")
    assert after <= before


@pytest.mark.parametrize("shell", SHELLS)
def test_the_command_does_not_hold_the_watchers_pipe_and_still_reads_nothing_from_stdin(rig, shell, monkeypatch):
    monkeypatch.setattr("june_server.commands.SHELL", shell)
    code, out = rig.run("if [ -e /dev/fd/3 ]; then echo open; else echo closed; fi; cat; echo end", shell=True)
    assert (code, out) == (0, "closed\nend")  # descriptor 3 is not the command's, and its stdin is empty as before

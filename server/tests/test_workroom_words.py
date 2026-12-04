"""When the workroom can't run an approved command, the card says what went wrong in plain words (#590).

What a tool printed on its way down ("limactl failed: ... Boot scripts to be finished") is for the server's log, never for a
card or the chat."""

from __future__ import annotations

import asyncio
import logging
import sys

import pytest

from june_server import workroom
from june_server.commands import Commands
from june_server.rooms import COMMANDS
from june_server.workroom import COULD_NOT_START, STOPPED_MIDWAY, TOOK_TOO_LONG, Fake, Workroom, WorkroomError
from test_rooms import play, rig  # noqa: F401 (fixture)

TOOL_LINE = 'time="2026-12-03T17:36:49-05:00" level=info msg="( 7/7) Boot scripts to be finished"'


def card(commands: Commands, rooms, line: str) -> tuple[int, str]:
    async def scenario():
        try:
            return await commands.run_in_room(line)
        finally:
            await rooms.stop()

    return play(scenario)


def test_a_room_that_does_not_start_is_plain_words_on_the_card_and_the_tools_line_is_in_the_log(rig, caplog):
    class Broken(Fake):
        def start_command(self):
            return [sys.executable, "-c", f"import sys; sys.stderr.write({TOOL_LINE!r} + '\\n'); sys.exit(1)"]

    rooms = rig.rooms(backend=Broken(rig.root / "broken"))
    commands = Commands(rig.workspace, rooms=rooms)
    with caplog.at_level(logging.WARNING, logger="june.commands"):
        code, output = card(commands, rooms, "echo ran > ran.txt")
    assert (code, output) == (126, COULD_NOT_START)
    assert "Boot scripts" not in output and "level=info" not in output
    assert any("Boot scripts to be finished" in record.getMessage() for record in caplog.records)  # the log still has it
    assert not (rig.workspace / "ran.txt").exists()


def test_a_tool_that_fails_before_the_room_exists_is_the_same(rig, caplog):
    class Failing(Fake):
        async def prepare(self):
            await workroom._call([sys.executable, "-c", f"import sys; sys.stderr.write({TOOL_LINE!r} + '\\n'); sys.exit(1)"])

    rooms = rig.rooms(backend=Failing(rig.root / "failing"))
    commands = Commands(rig.workspace, rooms=rooms)
    with caplog.at_level(logging.WARNING, logger="june.commands"):
        code, output = card(commands, rooms, "echo ran > ran.txt")
    assert (code, output) == (126, COULD_NOT_START)
    assert any("Boot scripts to be finished" in record.getMessage() for record in caplog.records)


def test_a_tool_that_takes_too_long_says_so_in_plain_words():
    async def scenario():
        with pytest.raises(WorkroomError) as slow:
            await workroom._call([sys.executable, "-c", "import time; time.sleep(30)"], seconds=0.3)
        return slow.value

    problem = play(scenario)
    assert problem.plain == TOOK_TOO_LONG and "took too long" in str(problem)


def test_a_room_that_does_not_start_in_time_says_it_took_too_long(tmp_path):
    script = tmp_path / "slow.py"
    script.write_text(f"import sys, time; sys.stderr.write({TOOL_LINE!r} + '\\n'); sys.stderr.flush(); time.sleep(30)")

    class Slow(Fake):
        def start_command(self):
            return [sys.executable, str(script)]

    async def scenario():
        room = Workroom(Slow(tmp_path / "slow"))
        with pytest.raises(WorkroomError) as slow:
            await room.start(seconds=1.0)
        return slow.value

    problem = play(scenario)
    assert problem.plain == "The workroom took too long to start. Try again in a minute."
    assert "did not start in time" in str(problem)  # the log's words keep what the tool printed, when it printed any


def test_a_room_cut_off_while_a_command_runs_is_plain_words_on_the_card(rig):
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            running = asyncio.create_task(commands.run_in_room("sleep 20"))
            room = None
            for _ in range(400):
                await asyncio.sleep(0.05)
                room = rooms._rooms.get(COMMANDS)
                if room is not None and room.running and room._waiting:
                    break
            room._child.kill()  # cut off while something waits for the room
            return await asyncio.wait_for(running, 30)
        finally:
            await rooms.stop()

    code, output = play(scenario)
    assert (code, output) == (126, STOPPED_MIDWAY)


def test_an_error_with_no_tool_line_in_it_is_its_own_plain_words():
    assert WorkroomError("The workroom isn't running.").plain == "The workroom isn't running."
    assert WorkroomError("limactl failed: noise", "The workroom could not start. Try again in a minute.").plain.endswith("a minute.")

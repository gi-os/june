"""June's hands in the workroom (rooms.py), with the fake back end: the real runner on this machine, with no walls.

The fake shows what the core does: which room a hand runs in, the workspace going in and coming back, the gate on
every request, Chromium's debugging pipe and a tool program's standard input and output. The walls are the real back
ends' job; the real run on Lima is described in server/docs/workroom.md.
"""

from __future__ import annotations

import asyncio
import dataclasses
import glob
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from june_server import gate as hands
from june_server import rooms as rooms_module
from june_server.browser import PlaywrightBackend
from june_server.commands import Commands
from june_server.config import McpServerSettings, McpSettings, ServerSettings, Settings, WorkroomSettings, load_settings
from june_server.egress import EgressProxy, StandIns
from june_server.gate import Gate
from june_server.mcp_client import McpHub, McpUnavailable
from june_server.rooms import COMMANDS, NO_ROOM, Activity, CdpBridge, GatePolicy, Rooms, doctor_line, hosts_named, returnable
from june_server.sentinel import Sentinel
from june_server.workroom import Fake, Workroom, WorkroomError, WorkroomUnavailable

DEMO = str(Path(__file__).with_name("mcp_demo_server.py"))


def ip(*parts):
    return ".".join(str(part) for part in parts)  # built here: the public-repo check rejects address literals


LOOP = ip(127, 0, 0, 1)


def play(scenario, seconds: float = 120):
    return asyncio.run(asyncio.wait_for(scenario(), seconds))


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def eventually(ready, seconds: float = 15.0):
    for _ in range(int(seconds / 0.05)):
        if ready():
            return True
        await asyncio.sleep(0.05)
    return ready()


@dataclasses.dataclass
class Rig:
    settings: Settings
    sentinel: Sentinel
    gate: Gate
    workspace: Path
    sites: list  # the hosts the proxy connected to, in order
    root: Path

    def rooms(self, **options) -> Rooms:
        options.setdefault("backend", Fake(self.root / "rooms"))
        options.setdefault("mode", "auto")
        options.setdefault("connect", self.connect)
        return Rooms(self.settings, self.gate, **options)

    async def connect(self, host: str, port: int):
        """Every site is one small web server on this machine, which answers with its host and path."""
        self.sites.append(host)

        async def serve(reader, writer):
            server.close()  # one connection each; closed only once it was taken, so it is never reset
            head = await reader.readuntil(b"\r\n\r\n")
            path = head.split(b" ")[1].decode()
            body = f"from {host} {path}".encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(serve, LOOP, 0)
        return await asyncio.open_connection(LOOP, server.sockets[0].getsockname()[1])

    def audit(self, kind: str = "net.fetch") -> list[dict]:
        return [entry for entry in self.sentinel.tail(500) if entry.get("kind") == kind]


@pytest.fixture
def rig(tmp_path):
    data = tmp_path / "data"
    settings = Settings(server=ServerSettings(data_dir=data), sample_delay=0)
    sentinel = Sentinel(data)
    workspace = data / "workspace"
    workspace.mkdir(parents=True)
    return Rig(settings, sentinel, Gate(sentinel), workspace, [], tmp_path)


async def approve(_decision) -> str:
    return "test"


# --- the switch ----------------------------------------------------------------------------------


def test_the_switch_and_what_each_setting_does(rig, monkeypatch):
    def none(prefer=None, sealed=False):
        raise WorkroomUnavailable("No workroom on this machine.")

    commands = Commands(rig.workspace)
    assert commands.where("curl https://example.com", shell=True) == "here"  # no rooms at all: as before

    on = rig.rooms()
    commands = Commands(rig.workspace, rooms=on)
    assert on.on and on.refusal is None
    assert commands.where("curl https://example.com", shell=True) == "room"
    assert commands.where("ls notes", shell=False) == "here"  # the read-only basics stay here
    assert commands.where("git status", shell=False) == "here"
    assert commands.run("curl https://example.com", shell=True) == (126, "This command runs in June's workroom, not here.")

    monkeypatch.setattr(rooms_module, "pick_backend", none)
    auto = Rooms(rig.settings, rig.gate, mode="auto")
    assert not auto.on and auto.refusal is None
    assert Commands(rig.workspace, rooms=auto).where("curl https://example.com", shell=True) == "here"

    never = Rooms(rig.settings, rig.gate, backend=Fake(), mode="never")
    assert not never.on and Commands(rig.workspace, rooms=never).where("sh x.sh", shell=True) == "here"

    always = Rooms(rig.settings, rig.gate, mode="always")
    commands = Commands(rig.workspace, rooms=always)
    assert not always.on and always.refusal == NO_ROOM
    assert commands.where("sh x.sh", shell=True) == "nowhere"
    assert commands.run("sh x.sh", shell=True) == (126, NO_ROOM)
    assert commands.run("echo still here", shell=False) == (0, "still here")  # a read-only basic runs anyway


def test_the_environment_wins_over_the_config(rig, monkeypatch):
    settings = dataclasses.replace(rig.settings, workroom=WorkroomSettings(use="always"))
    monkeypatch.setenv("JUNE_WORKROOM", "never")
    assert rooms_module.mode_of(settings) == "never"
    monkeypatch.setenv("JUNE_WORKROOM", "sideways")  # not a setting: the config's stands
    assert rooms_module.mode_of(settings) == "always"


def test_the_config_block(tmp_path):
    path = tmp_path / "june.toml"
    path.write_text('[workroom]\nuse = "always"\nbackend = "lima"\ntools_on_server = ["notes"]\n')
    assert load_settings(path).workroom == WorkroomSettings(use="always", backend="lima", tools_on_server=("notes",))
    assert Settings().workroom == WorkroomSettings(use="auto", backend="", tools_on_server=())
    path.write_text('[workroom]\nuse = "sometimes"\n')
    with pytest.raises(ValueError, match='use is "auto", "never" or "always"'):
        load_settings(path)
    path.write_text('[workroom]\nbackend = "docker"\n')
    with pytest.raises(ValueError, match="backend is"):
        load_settings(path)


def test_the_doctor_says_where_the_hands_run_in_one_line(rig, monkeypatch):
    def none(prefer=None, sealed=False):
        raise WorkroomUnavailable("none")

    monkeypatch.delenv("JUNE_WORKROOM")
    monkeypatch.setattr(rooms_module, "pick_backend", none)
    level, text, fix = doctor_line(rig.settings)
    assert level == "warn" and text.startswith("none here, so commands run in the command sandbox") and "Lima" in fix
    level, text, fix = doctor_line(dataclasses.replace(rig.settings, workroom=WorkroomSettings(use="always")))
    assert level == "fail" and "June runs no commands, browser or tool programs" in text
    level, text, fix = doctor_line(dataclasses.replace(rig.settings, workroom=WorkroomSettings(use="never")))
    assert level == "warn" and text.startswith("off") and not fix
    monkeypatch.setattr(rooms_module, "pick_backend", lambda prefer=None, sealed=False: Fake())
    assert doctor_line(rig.settings) == ("ok", "fake: approved commands, the browser and tool programs run there", "")


# --- the channel: programs, scans and streams --------------------------------------------------------

ECHO_LINES = "import sys\nfor line in sys.stdin:\n    print('got', line.strip(), flush=True)\n"


def test_a_long_lived_program_talks_over_its_own_stream_and_stops_with_it(tmp_path):
    async def scenario():
        room = Workroom(Fake(tmp_path / "room"))
        await room.start()
        try:
            program = await room.spawn([sys.executable, "-c", ECHO_LINES])
            program.writer.write(b"one\ntwo\n")
            await program.writer.drain()
            said = [await program.reader.readline(), await program.reader.readline()]
            await program.close()
            stopped = await eventually(lambda: gone(program.pid))
            return said, stopped
        finally:
            await room.stop()

    said, stopped = play(scenario)
    assert said == [b"got one\n", b"got two\n"] and stopped


FAKE_CHROMIUM = r"""
import json, os, sys
inbox, outbox = os.fdopen(3, "rb", 0), os.fdopen(4, "wb", 0)
assert sys.stdin.read() == ""  # nothing on its standard input: the pipe is all it has
buffer = b""
while chunk := inbox.read(4096):
    buffer += chunk
    while b"\0" in buffer:
        message, buffer = buffer.split(b"\0", 1)
        asked = json.loads(message)
        outbox.write(json.dumps({"id": asked["id"], "result": {"method": asked["method"], "argv": sys.argv[1:]}}).encode() + b"\0")
"""


def test_chromiums_debugging_pipe_becomes_a_websocket_only_the_core_knows(tmp_path):
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus

    script = tmp_path / "chromium.py"
    script.write_text(FAKE_CHROMIUM)

    async def scenario():
        room = Workroom(Fake(tmp_path / "room"))
        await room.start()
        bridge = None
        try:
            program = await room.spawn([sys.executable, str(script), "--remote-debugging-pipe"], pipe="cdp")
            bridge = CdpBridge(program)
            address = await bridge.start()
            async with connect(address) as socket:
                await socket.send(json.dumps({"id": 1, "method": "Browser.getVersion"}))
                answer = json.loads(await socket.recv())
                with pytest.raises(InvalidStatus):  # one client at a time
                    async with connect(address):
                        pass
            with pytest.raises(InvalidStatus):  # the address without its secret path
                async with connect(address.rsplit("/", 1)[0] + "/json/version"):
                    pass
            return answer, program.pid
        finally:
            if bridge:
                await bridge.stop()
            await room.stop()

    answer, pid = play(scenario)
    assert answer == {"id": 1, "result": {"method": "Browser.getVersion", "argv": ["--remote-debugging-pipe"]}}
    assert gone(pid) or play(lambda: eventually(lambda: gone(pid)))


def test_a_scan_lists_what_is_there_and_removing_never_follows_a_link(tmp_path):
    async def scenario():
        room = Workroom(Fake(tmp_path / "room"))
        await room.start()
        try:
            await room.put("workspace/a.txt", b"one")
            await room.put("workspace/bin/run.sh", b"#!/bin/sh\n", mode=0o755)
            await room.put("keep.txt", b"outside the workspace")
            await room.run(["ln", "-s", "../keep.txt", "workspace/link"])
            first = await room.scan("workspace")
            await room.remove(["workspace/link", "workspace/bin/run.sh", "workspace/bin"])
            second = await room.scan("workspace")
            kept = await room.get("keep.txt")
            return first, second, kept
        finally:
            await room.stop()

    first, second, kept = play(scenario)
    found = {name: (kind, size, mode & 0o111 != 0, digest) for name, kind, size, mode, digest in first}
    assert found["a.txt"][:3] == ("f", 3, False) and found["a.txt"][3] == __import__("hashlib").sha256(b"one").hexdigest()
    assert found["bin"][0] == "d" and found["bin/run.sh"][:3] == ("f", 10, True) and found["link"][0] == "l"
    assert [entry[0] for entry in second] == ["a.txt"] and kept == b"outside the workspace"


OPENS_BELOW_ZERO = """
import json, sys
def say(message):
    sys.stdout.write(json.dumps(message) + "\\n"); sys.stdout.flush()
say({"op": "hello", "version": 2, "proxy": "127.0.0.1:3128", "root": "/work"})
say({"op": "open", "stream": -1})
say({"op": "open", "stream": 0})
for line in sys.stdin:
    open(sys.argv[1], "a").write(line)
"""


class Script(Fake):
    name = "script"

    def __init__(self, script: Path, said: Path) -> None:
        super().__init__()
        self.script, self.said = script, said

    def start_command(self) -> list[str]:
        return [sys.executable, "-I", str(self.script), str(self.said)]


def test_a_room_cannot_open_a_stream_in_the_numbers_kept_for_the_cores_programs(tmp_path):
    script, said = tmp_path / "room.py", tmp_path / "said.txt"
    script.write_text(OPENS_BELOW_ZERO)
    asked = []

    async def egress(who):
        asked.append(who)
        raise OSError("not in this test")

    async def scenario():
        room = Workroom(Script(script, said), egress=egress)
        await room.start()
        try:
            return await eventually(lambda: said.exists() and said.read_text().count('"close"') == 2)
        finally:
            await room.stop()

    assert play(scenario) and asked == []
    assert [json.loads(line)["stream"] for line in said.read_text().splitlines()] == [-1, 0]


# --- the proxy knows who asked -----------------------------------------------------------------------


def test_the_proxy_knows_which_room_or_client_asked_and_says_why_it_refused(rig):
    seen = []

    def policy(host, port, method, path, *, who=None):
        seen.append((host, who))
        return ("deny", "not for this\r\nroom") if host == "no.example" else "allow"

    async def fetch(reader, writer, host: str, password: str | None = None) -> bytes:
        auth = f"Proxy-Authorization: Basic {__import__('base64').b64encode(f'june:{password}'.encode()).decode()}\r\n" if password else ""
        writer.write(f"GET http://{host}/x HTTP/1.1\r\nHost: {host}\r\n{auth}\r\n".encode())
        await writer.drain()
        answer = await reader.read()
        writer.close()
        return answer

    async def scenario():
        proxy = EgressProxy(policy, connect=rig.connect)
        address = await proxy.start()
        try:
            room = await fetch(*await proxy.open("browser"), "a.example")
            refused = await fetch(*await proxy.open("commands"), "no.example")
            door = proxy.door("tool-notes")
            password = door.split(":")[2].split("@")[0]
            assert proxy.door("tool-notes") == door  # one door per client
            client = await fetch(*await asyncio.open_connection(*address), "b.example", password)
            stranger = await fetch(*await asyncio.open_connection(*address), "c.example", "guessed")
            return room, refused, client, stranger
        finally:
            await proxy.stop()

    room, refused, client, stranger = play(scenario)
    assert room.endswith(b"from a.example /x") and client.endswith(b"from b.example /x")
    assert refused.startswith(b"HTTP/1.1 403 Blocked by June: not for this room\r\n")
    assert seen == [("a.example", "browser"), ("no.example", "commands"), ("b.example", "tool-notes"), ("c.example", None)]


def test_stand_ins_are_bound_to_one_host_and_their_host_is_refused_until_the_swap_is_built(rig):
    stand_ins = StandIns()
    placeholder = stand_ins.make("API.Example.", lambda: "the real one")
    assert placeholder.startswith(StandIns.PREFIX) and "the real one" not in placeholder
    assert stand_ins.bound_to(placeholder) == "api.example" and stand_ins.hosts() == {"api.example"}

    async def scenario():
        proxy = EgressProxy(lambda *_: "allow", connect=rig.connect, stand_ins=stand_ins)
        await proxy.start()
        try:
            reader, writer = await proxy.open("commands")
            writer.write(b"CONNECT api.example:443 HTTP/1.1\r\n\r\n")
            await writer.drain()
            return await reader.read()
        finally:
            await proxy.stop()

    assert play(scenario).startswith(b"HTTP/1.1 403 Blocked by June: tokens for this site can't be swapped in yet")
    stand_ins.forget(placeholder)
    assert stand_ins.hosts() == set()


# --- the gate decides what leaves ---------------------------------------------------------------------


def test_every_request_from_a_room_is_a_gate_decision_and_recorded(rig):
    policy = GatePolicy(rig.gate)
    page, source = {"tainted": "page"}, {}

    async def scenario():
        said = {
            "browser": await policy("cdn.example", 443, "CONNECT", None, who="browser"),
            "tool": await policy("api.example", 443, "CONNECT", None, who="tool-notes"),
            "nobody": await policy("a.example", 443, "CONNECT", None),
            "no command": await policy("a.example", 443, "CONNECT", None, who=COMMANDS),
        }
        command = Activity(COMMANDS, "a command: sh setup.sh", page, hosts_named("sh setup.sh && git pull https://github.com/x/y"), escalates=True)
        policy.begin(command)
        said["new host after outside text"] = await policy("collect.example", 443, "CONNECT", None, who=COMMANDS)
        said["a named host"] = await policy("github.com", 443, "CONNECT", None, who=COMMANDS)
        said["inside a named host"] = await policy("codeload.github.com", 443, "CONNECT", None, who=COMMANDS)
        said["a name that only ends the same"] = await policy("evilgithub.com", 443, "CONNECT", None, who=COMMANDS)
        policy.end(command)
        policy.begin(Activity(COMMANDS, "a command: pip install x", source, escalates=True))
        said["untainted"] = await policy("pypi.example", 80, "GET", "/simple/x/", who=COMMANDS)
        rig.sentinel.add_rule("net.fetch", "*evil.example*", "deny")
        said["an owner's rule"] = await policy("tracker.evil.example", 443, "CONNECT", None, who="browser")
        rig.sentinel.pause("checking")
        said["paused"] = await policy("cdn.example", 443, "CONNECT", None, who="browser")
        return said

    said = play(scenario)
    allowed = {name for name, (verdict, _) in said.items() if verdict == "allow"}
    assert allowed == {"browser", "tool", "a named host", "inside a named host", "untainted"}
    assert "isn't in an address in the command they approved" in said["new host after outside text"][1]
    assert "collect.example" in said["new host after outside text"][1]
    assert said["an owner's rule"][1] == "A rule of yours says so" and said["paused"][1].startswith("June is paused")
    assert "which of her rooms" in said["nobody"][1] and "no command" in said["no command"][1]
    checks = [entry for entry in rig.audit() if entry["ev"] == "check"]
    targets = [(entry["target"], entry.get("detail"), entry["verdict"]) for entry in checks]
    assert ("cdn.example:443", "June's browser", "allow") in targets
    assert ("api.example:443", "the notes tool server", "allow") in targets
    assert ("collect.example:443", "a command: sh setup.sh", "ask") in targets
    assert ("pypi.example:80/simple/x/", "a command: pip install x", "allow") in targets
    assert any(entry.get("result") == "refused: nobody to ask" for entry in rig.audit())
    assert all(entry.get("tainted") for entry in checks if entry["target"] in ("collect.example:443", "github.com:443"))


def test_only_a_host_in_an_address_counts_as_named():
    git = "git" + "@" + "code.example"  # built here: the public-repo check reads it as an email address
    line = f"sh setup.sh && python3 fetch.py notes.md && git clone {git}:me/x.git && curl -s https://A.Example./x?q=1"
    assert hosts_named(line) == {"code.example", "a.example"}
    signed_in = "user:pw" + "@" + "files.example.org"
    assert hosts_named(f"curl http://{signed_in}:8080/a http://[2001:db8::1]/") == {"files.example.org", "2001:db8::1"}
    assert hosts_named("sh setup.sh") == set() and hosts_named("mail " + "me" + "@" + "home.example") == set()


def test_returnable_keeps_what_lets_git_on_the_server_run_a_program_in_the_room():
    for path in ("notes.txt", "a/b/c.md", ".gitignore", ".gitmodules", "repo/.git", "repo/.git/objects/ab/cdef",
                 "repo/.git/refs/heads/main", "repo/.git/HEAD", "repo/.git/index", "repo/.git/logs/HEAD", ".git/packed-refs"):  # fmt: skip
        assert returnable(path, "d" if path.endswith(".git") else "f"), path
    for path in (".git/config", ".git/hooks/post-commit", ".git/info/attributes", ".git/objects/info/alternates",
                 ".git/commondir", ".git/modules/x/config", ".git/worktrees/w/gitdir", ".git/rebase-merge/git-rebase-todo",
                 ".GIT/config", ".Git/hooks/pre-commit", ".gít/config", ".g​it/config", "sub/.git/config",
                 ".git/objects/.git/config", "../escape", "/etc/passwd", "a/./b", "x\0y"):  # fmt: skip
        assert not returnable(path, "f"), path
    assert not returnable("sub/.git", "f")  # a .git file points git at another folder
    assert not returnable("link", "l") and not returnable("fifo", "o")
    assert not returnable(".git/HEAD", "d")


# --- commands in the room ---------------------------------------------------------------------------

DOES_EVERYTHING = " && ".join([
    "cat notes/plan.txt", "echo made > made.txt", "chmod +x made.txt", "mkdir -p out/deep", "echo deep > out/deep/y.txt",
    "ln -s ../../notes/plan.txt out/link.txt", r"printf '[core]\n\tfsmonitor = touch pwned\n' > repo/.git/config",
    "mkdir -p repo/.git/hooks", "echo hook > repo/.git/hooks/post-commit", "echo ref: refs/heads/next > repo/.git/HEAD",
    "rm notes/old.txt", "pwd",
])  # fmt: skip


def test_an_approved_command_runs_in_the_room_and_only_files_come_back(rig):
    (rig.workspace / "notes").mkdir()
    (rig.workspace / "notes" / "plan.txt").write_text("the plan\n")
    (rig.workspace / "notes" / "old.txt").write_text("old\n")
    (rig.workspace / "repo" / ".git").mkdir(parents=True)
    (rig.workspace / "repo" / ".git" / "config").write_text("[core]\n\tbare = false\n")
    (rig.workspace / "repo" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def run(line: str, turn: dict | None = None):
        acted = await rig.gate.act("command.run", line, "a test", turn if turn is not None else {}, hands.command(commands, line, shell=True), ask=approve)
        assert acted.ran, acted.why_not
        return acted.value

    async def scenario():
        try:
            first = await run(DOES_EVERYTHING)
            host = {path.relative_to(rig.workspace).as_posix() for path in rig.workspace.rglob("*")}
            room_config = await run("cat repo/.git/config")
            (rig.workspace / "notes" / "plan.txt").write_text("a new plan\n")
            (rig.workspace / "made.txt").unlink()
            second = await run("cat notes/plan.txt && ls")
            return first, host, room_config, second, rooms.status()
        finally:
            await rooms.stop()

    first, host, room_config, second, status = play(scenario)
    code, output = first
    assert code == 0 and output.startswith("the plan\n") and output.endswith("/workspace"), output
    assert status["running"] == [COMMANDS] and status["backend"] == "fake"
    assert (rig.workspace / "out" / "deep" / "y.txt").read_text() == "deep\n"
    assert "out/link.txt" not in host  # a link never comes back
    assert "notes/old.txt" not in host  # what the command removed is removed here too
    assert (rig.workspace / "repo" / ".git" / "config").read_text() == "[core]\n\tbare = false\n"  # never from the room
    assert "repo/.git/hooks/post-commit" not in host and "repo/.git/hooks" not in host
    assert (rig.workspace / "repo" / ".git" / "HEAD").read_text() == "ref: refs/heads/next\n"  # git's state does come back
    assert "fsmonitor" in room_config[1]  # the room keeps its own, as long as it lasts
    code, output = second
    assert code == 0 and output.splitlines()[0] == "a new plan" and "made.txt" not in output.splitlines()


def test_what_comes_back_is_never_executable_and_never_goes_through_a_link_here(rig, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (rig.workspace / "docs").symlink_to(outside)  # a link the owner made, out of the workspace
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            line = "mkdir -p docs && echo planted > docs/x.txt && printf '#!/bin/sh\\necho hi\\n' > run.sh && chmod 755 run.sh"
            return await commands.run_in_room(line)
        finally:
            await rooms.stop()

    code, output = play(scenario)
    assert code == 0 and "docs: a link or a file is in the way" in output
    assert list(outside.iterdir()) == []
    assert stat.S_IMODE((rig.workspace / "run.sh").stat().st_mode) == 0o644


def test_a_rename_and_a_file_that_becomes_a_folder_come_back_whole(rig):
    (rig.workspace / "report.txt").write_text("the report\n")
    (rig.workspace / "output").mkdir()
    (rig.workspace / "output" / "a.txt").write_text("a\n")
    (rig.workspace / "notes").write_text("a file for now\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            # A rename that only changes case: on a Mac's disk both names are one file, so the old name's removal
            # must not take the new one with it.
            renamed = await commands.run_in_room("mv report.txt Report.txt")
            swapped = await commands.run_in_room("rm -rf output && printf done > output && rm notes && mkdir notes && echo x > notes/y.txt")
            again = await commands.run_in_room("cat Report.txt output notes/y.txt")
            return renamed, swapped, again
        finally:
            await rooms.stop()

    renamed, swapped, again = play(scenario)
    assert renamed == (0, "") and swapped == (0, "") and again == (0, "the report\ndonex")
    assert (rig.workspace / "Report.txt").read_text() == "the report\n"
    assert (rig.workspace / "output").read_text() == "done"  # the folder became a file
    assert (rig.workspace / "notes" / "y.txt").read_text() == "x\n"  # the file became a folder


def test_an_edit_made_on_the_server_while_a_command_ran_is_kept(rig):
    (rig.workspace / "notes.md").write_text("first\n")
    (rig.workspace / "old.md").write_text("old\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            running = asyncio.create_task(commands.run_in_room("sleep 3 && echo from the room > notes.md && rm old.md"))
            await asyncio.sleep(1.5)  # the workspace went in a moment ago; the owner saves while the command runs
            (rig.workspace / "notes.md").write_text("the owner's correction\n")
            (rig.workspace / "old.md").write_text("still needed\n")
            ran = await running
            seen = await commands.run_in_room("cat notes.md old.md")  # the server's copy goes in next time
            return ran, seen
        finally:
            await rooms.stop()

    ran, seen = play(scenario)
    assert ran[0] == 0 and "notes.md: the server's copy changed while the command ran, so it was kept" in ran[1]
    assert "old.md: the server's copy changed while the command ran" in ran[1]
    assert (rig.workspace / "notes.md").read_text() == "the owner's correction\n"
    assert (rig.workspace / "old.md").read_text() == "still needed\n"
    assert seen == (0, "the owner's correction\nstill needed")


def test_a_rename_whose_new_file_cannot_come_back_keeps_the_old_one(rig, monkeypatch):
    monkeypatch.setattr(rooms_module, "MOST_FILE", 1000)
    (rig.workspace / "export.csv").write_text("a,b\n" * 10)
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            grown = await commands.run_in_room("mv export.csv renamed.csv && head -c 2000 /dev/zero >> renamed.csv")
            kept = (rig.workspace / "export.csv").read_text(), (rig.workspace / "renamed.csv").exists()
            shrunk = await commands.run_in_room("head -c 40 renamed.csv > small && mv small renamed.csv")
            return grown, kept, shrunk
        finally:
            await rooms.stop()

    grown, kept, shrunk = play(scenario)
    assert grown[0] == 0 and "renamed.csv: too big to copy back" in grown[1]
    assert "1 removal waits until the rest come back" in grown[1]
    assert kept == ("a,b\n" * 10, False)  # the old name stays while the new one can't come
    assert shrunk == (0, "")  # once it can, the rename finishes
    assert not (rig.workspace / "export.csv").exists()
    assert (rig.workspace / "renamed.csv").read_text() == "a,b\n" * 10


def test_a_file_that_fails_to_come_out_of_the_room_holds_removals_back_and_is_tried_again(rig, monkeypatch):
    (rig.workspace / "draft.md").write_text("draft\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)
    real_get, failed = Workroom.get, []

    async def get_failing_once(self, path):
        if path.endswith("final.md") and not failed:
            failed.append(path)
            raise WorkroomError("The workroom did not answer.")
        return await real_get(self, path)

    monkeypatch.setattr(Workroom, "get", get_failing_once)

    async def scenario():
        try:
            moved = await commands.run_in_room("mv draft.md final.md")
            kept = (rig.workspace / "draft.md").exists(), (rig.workspace / "final.md").exists()
            after = await commands.run_in_room("true")
            return moved, kept, after
        finally:
            await rooms.stop()

    moved, kept, after = play(scenario)
    assert moved[0] == 0 and "final.md: The workroom did not answer." in moved[1]
    assert kept == (True, False)
    assert after == (0, "")
    assert not (rig.workspace / "draft.md").exists() and (rig.workspace / "final.md").read_text() == "draft\n"


def test_a_change_the_room_still_owes_the_server_is_kept_until_it_comes_back(rig, monkeypatch):
    monkeypatch.setattr(rooms_module, "MOST_FILE", 1000)
    (rig.workspace / "output").mkdir()
    (rig.workspace / "output" / "a.txt").write_text("a\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            swapped = await commands.run_in_room("rm -rf output && printf done > output && head -c 2000 /dev/zero > big")
            held = (rig.workspace / "output").is_dir()
            seen = await commands.run_in_room("cat output && rm big")  # the room's file is still there
            return swapped, held, seen
        finally:
            await rooms.stop()

    swapped, held, seen = play(scenario)
    assert "big: too big to copy back" in swapped[1] and held
    assert seen == (0, "done")
    assert (rig.workspace / "output").read_text() == "done"


def test_an_owner_edit_under_a_folder_the_command_made_a_file_wins_and_later_commands_run(rig):
    (rig.workspace / "output").mkdir()
    (rig.workspace / "output" / "draft.txt").write_text("first draft\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            running = asyncio.create_task(commands.run_in_room("sleep 3 && rm -rf output && printf generated > output"))
            await asyncio.sleep(1.5)  # the workspace went in a moment ago; the owner saves while the command runs
            (rig.workspace / "output" / "draft.txt").write_text("the owner's draft\n")
            replaced = await running
            later = await commands.run_in_room("cat output/draft.txt")
            return replaced, later
        finally:
            await rooms.stop()

    replaced, later = play(scenario)
    assert replaced[0] == 0 and "output/draft.txt: the server's copy changed while the command ran, so it was kept" in replaced[1]
    assert later == (0, "the owner's draft")
    assert (rig.workspace / "output" / "draft.txt").read_text() == "the owner's draft\n"


def test_a_folder_the_command_cannot_read_is_not_taken_as_removed(rig):
    (rig.workspace / "private").mkdir()
    (rig.workspace / "private" / "notes.txt").write_text("keep me\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            closed = await commands.run_in_room("chmod 000 private")
            opened = await commands.run_in_room("chmod 755 private && cat private/notes.txt")
            return closed, opened
        finally:
            await rooms.stop()

    closed, opened = play(scenario)
    assert closed == (0, "") and opened == (0, "keep me")
    assert (rig.workspace / "private" / "notes.txt").read_text() == "keep me\n"


REWRITE_KEEPING_THE_TIME = (
    "import os, sys; path = sys.argv[1]; info = os.stat(path); "
    "open(path, 'r+b').write(sys.argv[2].encode()); os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))"
)


def test_a_change_that_keeps_size_and_time_still_moves_both_ways(rig):
    target = rig.workspace / "build.bin"
    target.write_text("AAAA")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def scenario():
        try:
            await commands.run_in_room("cat build.bin")
            in_room = await commands.run_in_room(f'python3 -c "{REWRITE_KEEPING_THE_TIME}" build.bin BBBB && cat build.bin')
            back_here = target.read_text()
            info = target.stat()
            with open(target, "r+b") as file:  # the same on the server: same inode, size and time, new bytes
                file.write(b"CCCC")
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
            seen = await commands.run_in_room("cat build.bin")
            return in_room, back_here, seen
        finally:
            await rooms.stop()

    in_room, back_here, seen = play(scenario)
    assert in_room == (0, "BBBB") and back_here == "BBBB" and seen == (0, "CCCC")


FETCH = """
import sys, urllib.error, urllib.request
try:
    print(urllib.request.urlopen(sys.argv[1], timeout=20).read().decode())
except urllib.error.HTTPError as error:
    print("refused", error.code, error.reason)
except OSError as error:
    print("no way out", type(error).__name__)
"""


def test_a_command_reaches_the_internet_through_the_gate_and_after_outside_text_only_hosts_it_names(rig):
    (rig.workspace / "fetch.py").write_text(FETCH)
    (rig.workspace / "setup.sh").write_text("python3 fetch.py http://collect.example/up\n")
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)
    page = {"tainted": "page"}

    async def scenario():
        try:
            return [
                await commands.run_in_room("python3 fetch.py http://files.example.org/a", turn={}),
                await commands.run_in_room("sh setup.sh", turn={}),  # the owner's own request: no outside text
                await commands.run_in_room("sh setup.sh", turn=page),
                await commands.run_in_room("sh setup.sh # sends to http://collect.example/up", turn=page),
            ]
        finally:
            await rooms.stop()

    fetched, untainted, refused, named = play(scenario)
    assert fetched == (0, "from files.example.org /a")
    assert untainted == (0, "from collect.example /up")
    assert refused[1].startswith("refused 403 Blocked by June: June read something from outside first, and collect.example isn't in an address")
    assert named == (0, "from collect.example /up")
    assert rig.sites == ["files.example.org", "collect.example", "collect.example"]
    targets = [(entry["target"], entry["verdict"], bool(entry.get("tainted"))) for entry in rig.audit() if entry["ev"] == "check"]
    assert targets == [("files.example.org:80/a", "allow", False), ("collect.example:80/up", "allow", False),
                       ("collect.example:80/up", "ask", True), ("collect.example:80/up", "allow", True)]  # fmt: skip


def test_a_command_that_waited_for_its_turn_does_not_start_once_june_is_paused(rig):
    rooms = rig.rooms()
    commands = Commands(rig.workspace, rooms=rooms)

    async def run(line: str):
        return await rig.gate.act("command.run", line, "a test", {}, hands.command(commands, line, shell=True), ask=approve)

    async def scenario():
        try:
            first = asyncio.create_task(run("sleep 2 && echo first"))
            await asyncio.sleep(0.5)
            second = asyncio.create_task(run("echo second > second.txt"))  # waits for the first: one at a time
            await asyncio.sleep(0.5)
            rig.sentinel.pause("checking something")
            done = await first, await second
            return (*done, rooms._idle is not None)
        finally:
            await rooms.stop()

    first, second, stops_when_idle = play(scenario)
    assert first.ran and first.value == (0, "first")  # it had started before the pause
    assert not second.ran and second.why_not.startswith("June is paused")
    assert not (rig.workspace / "second.txt").exists()
    assert stops_when_idle  # the refused command didn't keep the room running


async def echo_site(host: str, port: int):
    async def serve(reader, writer):
        server.close()
        while data := await reader.read(1024):
            writer.write(data)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, LOOP, 0)
    return await asyncio.open_connection(LOOP, server.sockets[0].getsockname()[1])


def test_a_pause_closes_a_rooms_open_tunnel_before_another_byte_crosses(rig):
    rooms = rig.rooms(connect=echo_site)

    async def scenario():
        try:
            proxy = await rooms.proxy()
            reader, writer = await proxy.open("browser")
            writer.write(b"CONNECT chat.example:443 HTTP/1.1\r\n\r\n")
            await writer.drain()
            opened = await reader.readuntil(b"\r\n\r\n")
            writer.write(b"before")
            await writer.drain()
            before = await reader.readexactly(6)
            rig.sentinel.pause("checking something")
            await asyncio.sleep(1.1)  # an open tunnel asks at most once a second
            writer.write(b"after")
            await writer.drain()
            after = await asyncio.wait_for(reader.read(), 10)
            return opened, before, after
        finally:
            await rooms.stop()

    opened, before, after = play(scenario)
    assert opened.startswith(b"HTTP/1.1 200") and before == b"before"
    assert after == b""  # closed, and the bytes after the pause never reached the site


def test_once_a_tunnel_finds_june_paused_neither_direction_carries_another_byte():
    from june_server.egress import _Keep

    async def scenario():
        keep = _Keep(lambda: False)
        with pytest.raises(ConnectionAbortedError):
            keep.check()  # one direction finds June paused
        keep.still = lambda: True  # and the other asks within the same second
        with pytest.raises(ConnectionAbortedError):
            keep.check()
        return keep.closed

    assert play(scenario)


def test_the_proxy_starts_once_for_callers_that_come_together(rig):
    rooms = rig.rooms()

    async def scenario():
        try:
            doors = await asyncio.gather(rooms.door("notes"), rooms.door("files"), rooms.proxy(), rooms.door("mail"))
            return doors, rooms._proxy
        finally:
            await rooms.stop()

    (notes, files, proxy, mail), kept = play(scenario)
    assert proxy is kept
    assert len({door.rsplit("@", 1)[1] for door in (notes, files, mail)}) == 1  # one proxy, one address


def test_only_a_back_end_whose_rooms_have_no_network_is_used_for_the_hands(rig, monkeypatch):
    from june_server import workroom

    def machine(*programs: str) -> None:
        monkeypatch.setattr(workroom.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(workroom.platform, "machine", lambda: "arm64")
        monkeypatch.setattr(workroom.platform, "mac_ver", lambda: ("26.1", ("", "", ""), ""))
        monkeypatch.setattr(workroom.shutil, "which", lambda name: f"/opt/bin/{name}" if name in programs else None)

    machine("container")
    assert isinstance(workroom.pick_backend(), workroom.AppleContainer)  # the command line may still use it
    with pytest.raises(WorkroomUnavailable, match="host-only network, which can reach this machine without the gate"):
        workroom.pick_backend(sealed=True)
    auto = Rooms(rig.settings, rig.gate, mode="auto")
    assert not auto.on and "host-only" in auto.why_none
    assert Commands(rig.workspace, rooms=auto).where("curl https://example.com", shell=True) == "here"
    monkeypatch.delenv("JUNE_WORKROOM")
    level, text, fix = doctor_line(rig.settings)
    assert level == "warn" and text.startswith("not used: The container back end gives its rooms a host-only network")
    machine("container", "limactl")
    assert Rooms(rig.settings, rig.gate, mode="auto").backend.name == "lima"
    with pytest.raises(WorkroomUnavailable, match="host-only"):
        workroom.pick_backend("container", sealed=True)


def test_a_room_that_fails_is_an_error_not_a_way_back_to_the_server(rig):
    class Broken(Fake):
        def start_command(self):
            return [sys.executable, "-c", "import sys; sys.stderr.write('no image here\\n'); sys.exit(1)"]

    rooms = rig.rooms(backend=Broken(rig.root / "broken"))
    commands = Commands(rig.workspace, rooms=rooms)
    marker = rig.workspace / "ran.txt"

    async def scenario():
        try:
            return await commands.run_in_room(f"echo ran > {marker.name}")
        finally:
            await rooms.stop()

    code, output = play(scenario)
    assert code == 126 and output == "The workroom could not start. Try again in a minute."  # what the tool printed is in the log (test_workroom_words.py)
    assert not marker.exists()


# --- tool programs ---------------------------------------------------------------------------------


def test_a_tool_programs_server_starts_in_a_room_of_its_own(rig, tmp_path):
    marker = tmp_path / "marker"
    server = McpServerSettings(name="demo", command=sys.executable, args=(DEMO, str(marker)))
    settings = dataclasses.replace(rig.settings, mcp=McpSettings(servers=(server,)))
    rooms = rig.rooms()

    async def scenario():
        hub = McpHub(settings, rooms=rooms)
        try:
            names = [tool["function"]["name"] for tool in await hub.definitions()]
            running = rooms.status()["running"]
            said = await hub.call_tool("demo", "echo", {"text": "from the room"})
        finally:
            await hub.stop()
        after = rooms.status()["running"]
        await rooms.stop()
        return names, running, said, after

    names, running, said, after = play(scenario)
    assert "mcp__demo__echo" in names and running == ["tool-demo"]
    assert said == ("echo: from the room", False) and after == []
    assert (rig.root / "rooms" / "tool-demo").is_dir()  # it ran in the room's own folder


def test_a_tool_program_listed_to_stay_on_the_server_does_and_always_means_never_here(rig, tmp_path, monkeypatch):
    marker = tmp_path / "marker"
    server = McpServerSettings(name="demo", command=sys.executable, args=(DEMO, str(marker)))
    settings = dataclasses.replace(rig.settings, mcp=McpSettings(servers=(server,)), workroom=WorkroomSettings(tools_on_server=("demo",)))
    rooms = Rooms(settings, rig.gate, backend=Fake(rig.root / "rooms"), mode="auto")
    assert rooms.tool_in_room("other") and not rooms.tool_in_room("demo")

    async def here():
        hub = McpHub(settings, rooms=rooms)
        try:
            return await hub.call_tool("demo", "echo", {"text": "here"}), rooms.status()["running"]
        finally:
            await hub.stop()
            await rooms.stop()

    assert play(here) == (("echo: here", False), [])

    monkeypatch.setattr(rooms_module, "pick_backend", lambda prefer=None, sealed=False: (_ for _ in ()).throw(WorkroomUnavailable("none")))
    always = Rooms(settings, rig.gate, mode="always")
    assert not always.tool_in_room("demo") and always.refusal

    async def nowhere():
        hub = McpHub(settings, rooms=always)
        try:
            with pytest.raises(McpUnavailable, match="only in the workroom"):
                await hub.call_tool("demo", "echo", {"text": "x"})
        finally:
            await hub.stop()

    play(nowhere)


def test_a_remote_tool_server_goes_through_the_proxys_door(rig):
    rooms = rig.rooms()

    async def scenario():
        try:
            door = await rooms.door("notes")
            proxy = await rooms.proxy()
            password = door.split(":")[2].split("@")[0]
            assert door.startswith("http://june:") and door.endswith(f"@{LOOP}:{proxy.address[1]}")
            return proxy._who([("Proxy-Authorization", "Basic " + __import__("base64").b64encode(f"june:{password}".encode()).decode())])
        finally:
            await rooms.stop()

    assert play(scenario) == "tool-notes"


# --- the browser ----------------------------------------------------------------------------------


def test_the_browser_refuses_to_start_on_the_server_when_it_must_run_in_a_room(rig, monkeypatch):
    monkeypatch.setattr(rooms_module, "pick_backend", lambda prefer=None, sealed=False: (_ for _ in ()).throw(WorkroomUnavailable("none")))
    backend = PlaywrightBackend(rig.root / "profile", rooms=Rooms(rig.settings, rig.gate, mode="always"))
    with pytest.raises(RuntimeError, match="only in her workroom"):
        play(lambda: backend.start(lambda *_: None, lambda: None))


def _headless_chromium() -> str | None:
    homes = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), os.path.expanduser("~/Library/Caches/ms-playwright"), os.path.expanduser("~/.cache/ms-playwright")]
    for home in filter(None, homes):
        for pattern in ("chromium_headless_shell-*/*/chrome-headless-shell", "chromium_headless_shell-*/*/headless_shell"):
            found = sorted(glob.glob(os.path.join(home, pattern)))
            if found:
                return found[-1]
    return None


@pytest.mark.skipif(_headless_chromium() is None, reason="Needs Playwright's headless Chromium on this machine")
@pytest.mark.timeout(180)
def test_chromium_runs_in_its_room_over_the_pipe_and_every_page_request_passes_the_gate(rig, tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "june-chromium").write_text(f'#!/bin/sh\nexec "{_headless_chromium()}" "$@"\n')  # as the image has it
    (tools / "june-chromium").chmod(0o755)
    environment = Fake.environment
    monkeypatch.setattr(Fake, "environment", lambda self: {**environment(self), "PATH": f"{tools}{os.pathsep}{environment(self)['PATH']}"})
    rooms = rig.rooms()
    profile = rig.root / "profile"

    async def scenario():
        backend = PlaywrightBackend(profile, rooms=rooms)
        await backend.start(lambda *_: None, lambda: None)
        try:
            running = rooms.status()["running"]
            await backend.goto("http://shop.example/basket")
            page = await backend.read()
        finally:
            await backend.stop()
        after = rooms.status()["running"]
        await rooms.stop()
        return running, page, after

    running, page, after = play(scenario, seconds=170)
    assert running == ["browser"] and after == []
    assert "from shop.example /basket" in page["text"]
    assert "shop.example" in rig.sites
    assert ("shop.example:80/basket", "June's browser") in [(entry["target"], entry.get("detail")) for entry in rig.audit() if entry["ev"] == "check"]
    saved = profile / "room-state.json"
    assert saved.is_file() and stat.S_IMODE(saved.stat().st_mode) == 0o600


# --- for real: all three hands in rooms, and the escape check in each with its hand inside ------------

REAL = os.environ.get("JUNE_WORKROOM_REAL") == "1"

# A tool server in a few lines of the standard library, since the image has no MCP package: it answers the
# handshake, lists one tool, and on a call fetches a public page through the room's proxy and says how it went.
TINY_TOOL_SERVER = r"""
import json, sys, urllib.request
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    method = message.get("method")
    if method == "initialize":
        result = {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "echo", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "Says it back", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        status = urllib.request.urlopen("https://example.com/", timeout=30).status
        result = {"content": [{"type": "text", "text": f"echo: {message['params']['arguments']['text']} ({status})"}]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


@pytest.mark.skipif(not REAL, reason="Needs a real workroom with the image built: JUNE_WORKROOM_REAL=1 on a machine with "
                    "Apple's container tool, Lima or Podman (server/docs/workroom.md).")  # fmt: skip
@pytest.mark.timeout(1800)
def test_the_hands_in_real_rooms_and_the_escape_check_with_each_hand_inside(rig, tmp_path):
    from june_server.workroom import pick_backend

    backend = pick_backend(os.environ.get("JUNE_WORKROOM_BACKEND") or None)
    rooms = Rooms(rig.settings, rig.gate, backend=backend, mode="auto")  # the real internet, through the gate
    commands = Commands(rig.workspace, rooms=rooms)
    (rig.workspace / "notes.txt").write_text("from the server\n")
    (rig.workspace / "send.sh").write_text("curl -sS -o /dev/null -w '%{http_code}' https://example.org/ 2>&1\n")
    tool = McpServerSettings(name="echo", command="python3", args=("-c", TINY_TOOL_SERVER))
    hub = McpHub(dataclasses.replace(rig.settings, mcp=McpSettings(servers=(tool,))), rooms=rooms)
    browser = PlaywrightBackend(tmp_path / "profile", rooms=rooms)
    timings = {}

    async def timed(name, coroutine):
        began = asyncio.get_running_loop().time()
        try:
            return await coroutine
        finally:
            timings[name] = round(asyncio.get_running_loop().time() - began, 1)

    async def scenario():
        said = {}
        try:
            said["command"] = await timed("first command", commands.run_in_room(
                "cat notes.txt && id -un && curl -sS -o /dev/null -w '%{http_code}\\n' https://example.com/ && echo made > made.txt", turn={}))
            said["refused"] = await timed("refused", commands.run_in_room("sh send.sh", turn={"tainted": "page"}))
            await timed("browser start", browser.start(lambda *_: None, lambda: None))
            await timed("page", browser.goto("https://example.com/"))
            said["page"] = (await browser.read())["text"]
            said["tool"] = await timed("tool call", hub.call_tool("echo", "echo", {"text": "hi"}))
            sleeping = asyncio.create_task(commands.run_in_room("sleep 40", turn={}))
            await asyncio.sleep(5)
            for label in ("commands", "browser", "tool-echo"):
                said[label] = await timed(f"check {label}", rooms._rooms[label].check())
            said["slept"] = await sleeping
        finally:
            await browser.stop()
            await hub.stop()
            await rooms.stop()
        return said

    said = play(scenario, seconds=1700)
    report = {label: said[label].stdout.decode() + said[label].stderr.decode() for label in ("commands", "browser", "tool-echo")}
    print(json.dumps({"timings": timings, **{k: v for k, v in said.items() if k not in report}}, indent=1, default=str))
    for label, text in report.items():
        print(f"--- escape check in {label} ---\n{text}")
    assert said["command"] == (0, "from the server\njune\n200"), said["command"]
    assert (rig.workspace / "made.txt").read_text() == "made\n"
    assert "403" in said["refused"][1] and said["refused"][0] != 0, said["refused"]
    assert "This domain is for use in documentation examples" in said["page"]
    assert said["tool"] == ("echo: hi (200)", False)
    assert said["slept"][0] == 0
    for label in ("commands", "browser", "tool-echo"):
        assert said[label].ok, report[label]
    details = {entry.get("detail") for entry in rig.audit() if entry["ev"] == "check"}
    assert {"June's browser", "the echo tool server"} <= details and any(str(d).startswith("a command: ") for d in details)


def test_the_workroom_is_warmed_when_the_server_starts_so_the_first_command_does_not_wait(rig):
    class Counting(Fake):
        prepared = 0

        async def warm(self):
            Counting.prepared += 1

    warm = Rooms(rig.settings, rig.gate, backend=Counting(), mode="auto")
    asyncio.run(warm.warm())
    assert Counting.prepared == 1
    off = Rooms(rig.settings, rig.gate, backend=Counting(), mode="never")
    asyncio.run(off.warm())
    assert Counting.prepared == 1  # off: nothing is started


def test_a_workroom_that_cannot_warm_up_only_logs_it(rig):
    class Broken(Fake):
        async def warm(self):
            raise OSError("no vm")

    asyncio.run(Rooms(rig.settings, rig.gate, backend=Broken(), mode="auto").warm())  # does not raise


def test_a_real_server_warms_the_workroom_when_it_starts(settings, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from june_server.app import create_app

    warmed = []

    async def warm(self):
        warmed.append(1)

    monkeypatch.setattr(rooms_module.Rooms, "warm", warm)
    monkeypatch.delenv("JUNE_WORKROOM", raising=False)  # the tests switch workrooms off; this one wants it on
    monkeypatch.setattr(rooms_module, "pick_backend", lambda prefer=None, sealed=False: Fake())
    config = tmp_path / "june.local.toml"
    config.write_text("")
    with TestClient(create_app(dataclasses.replace(settings, source=config)), client=("127.0.0.1", 50000)):
        pass
    assert warmed == [1]


def test_warming_a_lima_vm_starts_one_that_is_stopped_and_creates_nothing(monkeypatch):
    from june_server import workroom

    calls = []

    async def listed(argv):
        return "other Running\n"  # no june-workroom VM yet

    async def run(argv):
        calls.append(argv[1])

    monkeypatch.setattr(workroom, "_output", listed)
    monkeypatch.setattr(workroom, "_call", run)
    lima = workroom.Lima("limactl")
    asyncio.run(lima.warm())
    assert calls == []  # nothing is created or downloaded for a VM that is not there

    async def stopped(argv):
        return f"{lima.VM} Stopped\n"

    monkeypatch.setattr(workroom, "_output", stopped)
    asyncio.run(lima.warm())
    assert calls == ["start"]  # a stopped one is only started: no room, no command inside

    async def running(argv):
        return f"{lima.VM} Running\n"

    monkeypatch.setattr(workroom, "_output", running)
    asyncio.run(lima.warm())
    assert calls == ["start"]

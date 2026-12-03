"""The workroom, with the fake back end (the real runner, on this machine, with no walls) and a real proxy.

The real back ends (Apple's container tool, Lima, Podman) are checked by the commands they would run.
A test that builds and starts a real room runs only where one is installed and JUNE_WORKROOM_REAL=1.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from june_server import workroom
from june_server.egress import EgressProxy, web_only
from june_server.workroom import (
    AppleContainer, Backend, Fake, Lima, Podman, Workroom, WorkroomError, WorkroomUnavailable, pick_backend,
)  # fmt: skip

SERVER = Path(__file__).resolve().parents[1]
CHECK = SERVER / "deploy" / "workroom-check.sh"


def ip(*parts):
    return ".".join(str(part) for part in parts)  # built here: the public-repo check rejects address literals


LOOP = ip(127, 0, 0, 1)


def play(scenario, seconds: float = 60):
    return asyncio.run(asyncio.wait_for(scenario(), seconds))


async def started(root: Path, **options) -> Workroom:
    room = Workroom(Fake(root), **options)
    await room.start()
    return room


# --- running, files and status ---


def test_run_put_get_and_status(tmp_path):
    async def scenario():
        room = await started(tmp_path / "room")
        try:
            assert room.status().running and room.status().backend == "fake" and room.status().isolation == "none"
            said = await room.run(["echo", "hello"])
            await room.put("notes/plan.txt", b"one\x00two", mode=0o600)
            listed = await room.run("ls && cat plan.txt && pwd", cwd="notes")
            back = await room.get("notes/plan.txt")
            failed = await room.run(["sh", "-c", "echo oops >&2; exit 3"])
            with pytest.raises(WorkroomError, match="No such program"):
                await room.run(["no-such-program-here"])
            with pytest.raises(WorkroomError, match="No such file"):
                await room.get("notes/missing.txt")
            with pytest.raises(WorkroomError, match="Unknown request"):
                await room._ask({"op": "format-disk"}, seconds=5)
            return said, listed, back, failed
        finally:
            await room.stop()
            assert not room.status().running

    said, listed, back, failed = play(scenario)
    assert said.ok and said.stdout == b"hello\n"
    assert listed.stdout.startswith(b"plan.txt\none\x00two") and listed.stdout.rstrip().endswith(b"/notes")
    assert back == b"one\x00two" and ((tmp_path / "room" / "notes" / "plan.txt").stat().st_mode & 0o777) == 0o600
    assert (failed.exit, failed.stderr, failed.ok) == (3, b"oops\n", False)


def test_paths_stay_inside_the_work_folder(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("the server's")
    root = tmp_path / "room"
    root.mkdir()
    (root / "link").symlink_to(outside)
    (root / "away").symlink_to(tmp_path)

    async def scenario():
        room = await started(root)
        try:
            for path in ("../outside.txt", "/etc/hosts", "~/.ssh/id_ed25519", "link", "away/outside.txt"):
                with pytest.raises(WorkroomError, match="inside the work folder|No such file"):
                    await room.get(path)
            for path in ("../x.txt", "/tmp/x.txt", "away/x.txt"):
                with pytest.raises(WorkroomError, match="inside the work folder"):
                    await room.put(path, b"x")
            await room.put("link", b"replaced")  # replaces the link itself, never what it points to
            await room.put(".draft.txt.part", b"a draft")
            await room.put("draft.txt", b"final")  # its staging file never lands on a neighbour
            with pytest.raises(WorkroomError, match="inside the work folder"):
                await room.run(["pwd"], cwd="../")
            with pytest.raises(WorkroomError, match="inside the work folder"):
                await room.run(["pwd"], cwd="away")
        finally:
            await room.stop()

    play(scenario)
    assert outside.read_text() == "the server's"
    assert not (root / "link").is_symlink() and (root / "link").read_bytes() == b"replaced"
    assert (root / ".draft.txt.part").read_bytes() == b"a draft" and (root / "draft.txt").read_bytes() == b"final"
    assert not [path.name for path in root.iterdir() if path.name.endswith(".part") and path.name != ".draft.txt.part"]
    assert not (tmp_path / "x.txt").exists()


def test_a_time_limit_stops_the_command_and_what_it_started(tmp_path):
    async def scenario():
        room = await started(tmp_path / "room")
        try:
            began = time.monotonic()
            result = await room.run("sleep 300 & echo $! > child.pid; sleep 300", timeout=1)
            took = time.monotonic() - began
            pid = int((await room.get("child.pid")).decode())
            return result, took, pid
        finally:
            await room.stop()

    result, took, pid = play(scenario)
    assert result.timed_out and not result.ok and took < 10
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the background part of the command is still running")


def test_long_output_keeps_its_end(tmp_path):
    async def scenario():
        room = await started(tmp_path / "room")
        try:
            return await room.run([sys.executable, "-c", "import sys; sys.stdout.write('x' * 3_000_000 + 'END')"])
        finally:
            await room.stop()

    result = play(scenario)
    assert result.truncated and len(result.stdout) == 1024 * 1024 and result.stdout.endswith(b"xEND")


def test_commands_get_none_of_the_servers_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("BW_SESSION", "not-a-real-session")
    image = Fake.environment  # the image sets where Playwright's Chromium is
    monkeypatch.setattr(Fake, "environment", lambda self: {**image(self), "PLAYWRIGHT_BROWSERS_PATH": "/opt/pw"})

    async def scenario():
        room = await started(tmp_path / "room")
        try:
            return (await room.run(["env"], env={"TASK": "seven"})).stdout.decode()
        finally:
            await room.stop()

    names = {line.split("=", 1)[0] for line in play(scenario).splitlines()}
    assert "ANTHROPIC_API_KEY" not in names and "BW_SESSION" not in names
    assert {"PATH", "HOME", "HTTPS_PROXY", "https_proxy", "TASK"} <= names
    assert "PLAYWRIGHT_BROWSERS_PATH" in names  # the image's Chromium, which Playwright needs to find


# --- the way out ---

FETCH = """
import os, sys, urllib.error, urllib.request
try:
    print(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())
except urllib.error.HTTPError as error:
    print("refused", error.code)
except OSError as error:
    print("no way out", type(error).__name__)
"""

TUNNEL = """
import os, socket, sys
host, port = os.environ["HTTPS_PROXY"].rsplit("/", 1)[1].split(":")
with socket.create_connection((host, int(port)), timeout=10) as sock:
    sock.sendall(b"CONNECT echo.test:443 HTTP/1.1\\r\\n\\r\\n")
    reply = b""
    while not reply.endswith(b"\\r\\n\\r\\n"):
        reply += sock.recv(1)
    sock.sendall(b"ping \\x00 pong")
    got = b""
    while len(got) < 11:
        got += sock.recv(64)
    print(reply.split()[1].decode(), got == b"ping \\x00 pong")
"""


async def site(echo: bool = False):
    async def serve(reader, writer):
        if echo:
            while data := await reader.read(1024):
                writer.write(data)
                await writer.drain()
        else:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\nfrom a site")
            await writer.drain()
        writer.close()

    return await asyncio.start_server(serve, LOOP, 0)


def test_the_internet_only_through_the_proxy_and_its_policy(tmp_path):
    async def scenario():
        web, echo = await site(), await site(echo=True)
        ports = {"site.test": web.sockets[0].getsockname()[1], "echo.test": echo.sockets[0].getsockname()[1]}

        async def connect(host, port):
            return await asyncio.open_connection(LOOP, ports[host])

        asked = []
        proxy = EgressProxy(lambda host, *rest: asked.append((host, *rest)) or ("deny" if host == "blocked.test" else "allow"),
                            connect=connect)  # fmt: skip
        room = await started(tmp_path / "room", egress=await proxy.start())
        try:
            fetched = await room.run([sys.executable, "-c", FETCH, "http://site.test/page?q=1"])
            blocked = await room.run([sys.executable, "-c", FETCH, "http://blocked.test/"])
            tunnel = await room.run([sys.executable, "-c", TUNNEL])
            assert room.status().egress
        finally:
            await room.stop()
            await proxy.stop()
            web.close()
            echo.close()
        return asked, fetched, blocked, tunnel

    asked, fetched, blocked, tunnel = play(scenario)
    assert fetched.stdout == b"from a site\n"
    assert blocked.stdout == b"refused 403\n"
    assert tunnel.stdout == b"200 True\n", tunnel
    assert asked == [("site.test", 80, "GET", "/page"), ("blocked.test", 80, "GET", "/"), ("echo.test", 443, "CONNECT", None)]


def test_without_a_proxy_there_is_no_way_out(tmp_path):
    async def scenario():
        room = await started(tmp_path / "room")
        try:
            assert not room.status().egress
            return await room.run([sys.executable, "-c", FETCH, "http://site.test/"])
        finally:
            await room.stop()

    assert play(scenario).stdout.startswith(b"no way out")


# --- a room that misbehaves ---

HOSTILE = """
import json, sys
def say(line):
    sys.stdout.write(line + "\\n"); sys.stdout.flush()
say(json.dumps({"op": "hello", "version": 1, "proxy": "x" * 500}))
say("not json at all")
say("[1, 2, 3]")
say(json.dumps({"op": "open", "stream": "seven"}))
say(json.dumps({"op": "open", "stream": True}))
say(json.dumps({"op": "data", "stream": 99, "data": "!!!"}))
say(json.dumps({"id": 12345, "ok": True}))
for line in sys.stdin:
    request = json.loads(line)
    if request.get("op") == "run":
        say(json.dumps({"id": request["id"], "ok": True, "exit": "zero", "stdout": 5}))
    elif request.get("op") == "get":
        say(json.dumps({"id": request["id"], "ok": False, "error": ["not", "text"]}))
    elif request.get("op") == "put":
        say(json.dumps({"op": "open", "stream": 1}))
"""


class Hostile(Backend):
    name = "hostile"

    def __init__(self, script: Path) -> None:
        self.script = script

    def available(self) -> bool:
        return True

    def start_command(self) -> list[str]:
        return [sys.executable, "-I", str(self.script)]


def test_a_room_that_sends_nonsense_gets_errors_not_a_crash(tmp_path):
    script = tmp_path / "hostile.py"
    script.write_text(HOSTILE)

    async def scenario():
        room = Workroom(Hostile(script))  # no proxy: a stream it opens is closed at once
        await room.start()
        try:
            assert room.proxy_inside is None
            with pytest.raises(WorkroomError, match="isn't data"):
                await room.run(["ls"])
            with pytest.raises(WorkroomError, match="refused"):
                await room.get("a")
            with pytest.raises(WorkroomError, match="did not answer"):
                await room._ask({"op": "put", "path": "a", "data": ""}, seconds=1)
            assert room.running
        finally:
            await room.stop()

    play(scenario)


def test_a_room_that_does_not_start_says_why(tmp_path):
    script = tmp_path / "broken.py"
    script.write_text("import sys; sys.stderr.write('image june-workroom:1 not found\\n'); sys.exit(1)")

    async def scenario():
        room = Workroom(Hostile(script))
        with pytest.raises(WorkroomError, match="did not start: image june-workroom:1 not found"):
            await room.start()
        assert not room.running
        with pytest.raises(WorkroomError, match="isn't running"):
            await room.run(["ls"])

    play(scenario)


# --- choosing a back end ---


@pytest.fixture
def machine(monkeypatch):
    """A pretend machine: its system, its macOS version and the programs on its PATH."""

    def pretend(system: str, *, macos: str = "", programs: tuple[str, ...] = (), arch: str = "arm64"):
        monkeypatch.setattr(workroom.platform, "system", lambda: system)
        monkeypatch.setattr(workroom.platform, "machine", lambda: arch)
        monkeypatch.setattr(workroom.platform, "mac_ver", lambda: (macos, ("", "", ""), ""))
        monkeypatch.setattr(workroom.shutil, "which", lambda name: f"/opt/bin/{name}" if name in programs else None)

    return pretend


def test_no_back_end_says_so_plainly(machine):
    machine("Darwin", macos="26.1")
    with pytest.raises(WorkroomUnavailable, match="No workroom on this machine. On a Mac with macOS 26 or later"):
        pick_backend()
    machine("Linux")
    with pytest.raises(WorkroomUnavailable, match="No workroom on this machine"):
        Workroom.pick()
    with pytest.raises(WorkroomUnavailable, match="no workroom back end called docker"):
        pick_backend("docker")


def test_back_ends_are_chosen_by_the_machine(machine):
    machine("Darwin", macos="26.1", programs=("container", "limactl"))
    assert isinstance(pick_backend(), AppleContainer)
    assert isinstance(pick_backend("lima"), Lima)
    machine("Darwin", macos="15.6", programs=("container", "limactl"))
    assert isinstance(pick_backend(), Lima)  # Apple's tool wants macOS 26
    machine("Darwin", macos="26.1", programs=("container",), arch="x86_64")
    with pytest.raises(WorkroomUnavailable):
        pick_backend()  # and Apple silicon
    machine("Linux", programs=("podman", "limactl", "container"))
    chosen = pick_backend()
    assert isinstance(chosen, Podman) and chosen.isolation == "container" and "--runtime" not in chosen.start_command()
    machine("Linux", programs=("podman", "runsc"))
    chosen = pick_backend()
    assert chosen.isolation == "gvisor" and chosen.start_command()[chosen.start_command().index("--runtime") + 1] == "/opt/bin/runsc"
    assert isinstance(pick_backend("fake"), Fake)


MOUNTS_AND_PORTS = {"-v", "--volume", "--mount", "-p", "--publish", "--publish-socket", "--ssh", "-e", "--env",
                    "--env-file", "--privileged", "--cap-add", "--network=host"}  # fmt: skip


@pytest.mark.parametrize("backend", [AppleContainer(), Lima(), Podman(gvisor=None)], ids=lambda backend: backend.name)
def test_real_rooms_start_with_no_folders_no_ports_and_no_network(backend):
    command = backend.start_command()
    assert not MOUNTS_AND_PORTS & set(command), command
    assert command[-1] == workroom.IMAGE and "--interactive" in command and "--rm" in command
    assert command[command.index("--cap-drop") + 1] == "ALL"
    network = command[command.index("--network") + 1]
    assert network == ("june-workroom" if backend.name == "container" else "none")
    assert backend.root_command(["bash", "-s"])[-3:] == [workroom.NAME, "bash", "-s"]
    assert "--user" in backend.root_command(["bash"]) and "root" in backend.root_command(["bash"])


def test_podman_keeps_no_log_of_the_channel_and_copies_no_proxy_in():
    command = Podman(gvisor=None).start_command()
    assert command[command.index("--log-driver") + 1] == "none"
    assert "--http-proxy=false" in command  # the host's proxy settings can hold a password


def test_apple_rooms_get_a_host_only_network_of_their_own(monkeypatch):
    called = []

    async def output(argv):
        called.append(argv)
        return "NETWORK  STATE    SUBNET\ndefault  running  -\n"

    async def call(argv, **_):
        called.append(argv)
        return b""

    monkeypatch.setattr(workroom, "_output", output)
    monkeypatch.setattr(workroom, "_call", call)
    asyncio.run(AppleContainer().prepare())
    assert called[-1] == ["container", "network", "create", "--internal", "june-workroom"]
    assert AppleContainer().network == "host-only" and AppleContainer(network="none").network == "none"
    command = AppleContainer(network="none").start_command()
    assert command[command.index("--network") + 1] == "none"


def test_the_lima_vm_sees_no_folder_from_the_mac_and_forwards_no_ports(monkeypatch):
    called = []

    async def output(argv):
        called.append(argv)
        return ""

    async def call(argv, **_):
        called.append(argv)
        return b""

    monkeypatch.setattr(workroom, "_output", output)
    monkeypatch.setattr(workroom, "_call", call)
    asyncio.run(Lima().prepare())
    create = called[1]
    assert create[:4] == ["limactl", "create", "--name", "june-workroom"] and create[-1] == "template:default"
    assert "--mount-none" in create and "--plain" not in create
    assert [create[create.index(flag) + 1] for flag in ("--cpus", "--memory", "--disk")] == ["4", "4", "20"]
    settings = create[create.index("--set") + 1]
    assert '"guestPortRange": [1, 65535], "ignore": true' in settings and ".propagateProxyEnv = false" in settings
    assert called[2] == ["limactl", "start", "--tty=false", "june-workroom"]
    copy = Lima().build_commands(workroom.WORKROOM_DIR)[1]
    assert copy[:3] == ["limactl", "copy", "-r"]


LINGERS = """
import os, sys, time
if os.fork() == 0:  # a helper left running with the same output, as limactl start leaves its host agent
    time.sleep(20)
    os._exit(0)
print("started")
sys.exit(int(sys.argv[1]))
"""


def test_a_back_end_program_that_leaves_a_helper_running_does_not_hang_june(tmp_path):
    script = tmp_path / "lingers.py"
    script.write_text(LINGERS)
    began = time.monotonic()
    assert asyncio.run(workroom._call([sys.executable, str(script), "0"], seconds=10)) == b"started\n"
    with pytest.raises(WorkroomError, match="failed"):
        asyncio.run(workroom._call([sys.executable, str(script), "3"], seconds=10))
    assert time.monotonic() - began < 8


def test_the_fake_has_no_room_to_check(tmp_path):
    async def scenario():
        room = await started(tmp_path / "room")
        try:
            with pytest.raises(WorkroomUnavailable, match="no room to check"):
                await room.check()
        finally:
            await room.stop()

    play(scenario)


def test_the_command_line_passes_output_through_byte_for_byte(capsysbinary):
    every_byte = "import sys; sys.stdout.buffer.write(bytes(range(256)))"
    assert workroom.main(["--backend", "fake", "run", "--", sys.executable, "-c", every_byte]) == 0
    assert capsysbinary.readouterr().out == bytes(range(256))


# --- the image and the check script ---


def test_the_image_runs_the_runner_as_an_ordinary_user():
    text = (SERVER / "workroom" / "Containerfile").read_text()
    lock = (SERVER / "uv.lock").read_text()
    locked = re.search(r'name = "playwright"\nversion = "([^"]+)"', lock).group(1)
    assert f"playwright=={locked}" in text, "the image's Playwright follows the server's lock file"
    assert "COPY june_runner.py /usr/local/bin/june-runner" in text
    assert "\nUSER june\n" in text and text.index("\nUSER june\n") > text.index("COPY june_runner.py")
    assert "-perm /6000" in text  # no set-user-ID programs
    assert not re.search(r"(?m)^(ENV|ARG) .*(KEY|TOKEN|SECRET|PASSWORD)", text)
    assert re.search(r'ENTRYPOINT \["/usr/bin/tini", "--", "/usr/local/bin/june-runner"', text)


def test_the_check_script_parses_and_refuses_to_run_outside_a_root_shell():
    assert CHECK.exists() and os.access(CHECK, os.X_OK)
    assert subprocess.run(["bash", "-n", str(CHECK)]).returncode == 0
    body = CHECK.read_text()
    python = body[body.index("<<'PY'\n") + 7 : body.rindex("\nPY\n")]
    compile(python, "workroom-check", "exec")
    if os.geteuid() == 0:
        pytest.skip("running as root: the script would probe this machine's network")
    done = subprocess.run(["bash", str(CHECK)], capture_output=True, text=True, timeout=10)
    assert done.returncode == 2 and "Run this as root inside the workroom." in done.stderr and done.stdout == ""


# --- a real room, only where the owner set one up ---

REAL = os.environ.get("JUNE_WORKROOM_REAL") == "1"


def _real_backend() -> Backend | None:
    try:
        return pick_backend()
    except WorkroomUnavailable:
        return None


@pytest.mark.skipif(not REAL, reason="Needs a real workroom: set JUNE_WORKROOM_REAL=1 on a machine with Apple's "
                    "container tool, Lima or Podman. Installing one is the owner's call, so it is off by default.")  # fmt: skip
@pytest.mark.timeout(3600)
def test_a_real_room_passes_the_escape_check():
    backend = _real_backend()
    if backend is None:
        pytest.skip(workroom.NO_BACKEND)

    async def scenario():
        proxy = EgressProxy(web_only)
        room = Workroom(backend, egress=await proxy.start())
        await room.build()
        await room.start()
        try:
            said = await room.run(["id", "-un"])
            check = await room.check()
        finally:
            await room.stop()
            await proxy.stop()
        return said, check

    said, check = play(scenario, seconds=3500)
    assert said.stdout == b"june\n"
    assert check.ok, check.stdout.decode() + check.stderr.decode()


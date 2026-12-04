"""The workroom: a small Linux machine where June's hands work, apart from her data and secrets.

June's core (the gate, the secrets, the wiki) stays on this machine. Commands, the browser
and tool programs are meant to run in the workroom, which has its own kernel where the back
end allows it, no folders from this machine, no network of its own, and reaches the internet
only through the proxy in ``egress.py``.

One interface, ``Workroom``: ``start``, ``stop``, ``run``, ``put``, ``get``, ``scan``, ``remove``, ``spawn``
and ``status``. June keeps one room per kind of hand (``rooms.py``): each has its own container name.
The back end is chosen at start-up:

- ``container``: Apple's container tool, macOS 26 or later on Apple silicon. One small VM per
  container, so the room has its own kernel.
- ``lima``: the macOS fallback. A container with no network inside a Linux VM.
- ``podman``: on Linux. Uses gVisor when ``runsc`` is installed.
- ``fake``: runs the runner on this machine with no walls at all. For tests.

When none is installed, ``pick_backend`` raises ``WorkroomUnavailable`` with plain words,
and the caller decides what to do.

The channel is the runner's standard input and output (``server/workroom/june_runner.py``),
through the back end's own ``run -i``. The room's internet traffic travels the same channel:
the runner listens on 127.0.0.1:3128 inside the room, and each connection there is carried
here and handed to the proxy. Everything the room sends is treated as hostile.

    python -m june_server.workroom status
    python -m june_server.workroom build
    python -m june_server.workroom check
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import copy
import os
import platform
import shutil
import socket
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "AppleContainer", "Backend", "Fake", "Lima", "Podman", "RunResult", "Spawned", "Status", "Workroom", "WorkroomError",
    "WorkroomUnavailable", "pick_backend",
]  # fmt: skip

log = logging.getLogger("june.workroom")

WORKROOM_DIR = Path(__file__).resolve().parents[2] / "workroom"
RUNNER = WORKROOM_DIR / "june_runner.py"
CHECK_SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "workroom-check.sh"
IMAGE = "june-workroom:2"
NAME = "june-workroom"
MAX_LINE = 96 * 1024 * 1024
MOST_STREAMS = 256
CHUNK = 48 * 1024

NO_BACKEND = (
    "No workroom on this machine. On a Mac with macOS 26 or later, install Apple's container tool; "
    "on an older Mac, Lima; on Linux, Podman (and gVisor if you can). See server/docs/workroom.md."
)


class WorkroomUnavailable(RuntimeError):
    """No back end here, or this one can't do what was asked."""


class WorkroomError(RuntimeError):
    """The workroom refused a request, didn't answer, or stopped.

    ``str(error)`` is for the server's log and may hold the last line a tool printed. ``plain`` is for a person (a card, the
    chat): words that say what went wrong and what to do, never a tool's own line. It is the message itself unless a
    message that holds a tool's line says otherwise."""

    def __init__(self, message: str, plain: str = "") -> None:
        super().__init__(message)
        self.plain = plain or message


COULD_NOT_START = "The workroom could not start. Try again in a minute."
TOOK_TOO_LONG = "The workroom took too long. Try again in a minute."
STOPPED_MIDWAY = "The workroom stopped before it finished. Try again."


@dataclass(frozen=True)
class RunResult:
    exit: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.exit == 0 and not self.timed_out


@dataclass(frozen=True)
class Status:
    backend: str
    running: bool
    isolation: str  # "vm", "vm+container", "gvisor", "container" or "none"
    network: str  # "none" or "host-only": what the room has besides the channel
    egress: bool  # a proxy is connected, so the room can reach the internet through it
    detail: str


# --- back ends ---


def _macos_major() -> int:
    version = platform.mac_ver()[0]
    try:
        return int(version.split(".")[0])
    except ValueError:
        return 0


class Backend:
    name = ""
    isolation = "none"
    network = "none"
    detail = ""
    container = NAME  # the room's own name; one per room

    def for_room(self, label: str) -> Backend:
        """The same back end for another room, with a name of its own (``june-workroom-<label>``)."""
        other = copy.copy(self)
        other.container = f"{NAME}-{label}"
        return other

    def available(self) -> bool:
        raise NotImplementedError

    async def prepare(self) -> None:
        """Whatever must exist before the room starts (a network, a VM)."""

    async def warm(self) -> None:
        """Make the first room start sooner, when the server starts and no one has asked for anything yet. Only what is
        already here and only boots: it creates nothing, downloads nothing and runs nothing inside. Nothing by default."""

    def start_command(self) -> list[str]:
        raise NotImplementedError

    def stop_command(self) -> list[str] | None:
        return None

    def root_command(self, argv: Sequence[str]) -> list[str] | None:
        """``argv`` as root inside the running room, with standard input open. None when there is no room."""
        return None

    def build_commands(self, context: Path) -> list[list[str]]:
        raise WorkroomUnavailable(f"The {self.name} back end has no image to build.")

    def environment(self) -> dict[str, str] | None:
        """The environment for the back end's program. None keeps this process's own."""
        return None


class AppleContainer(Backend):
    """Apple's ``container``: each container is its own lightweight VM, with its own kernel."""

    name = "container"
    isolation = "vm"
    network = "host-only"
    detail = "Apple's container tool: a VM with its own kernel, on a host-only network."

    def __init__(self, program: str = "container", *, network: str = NAME) -> None:
        self.program = program
        # Apple's tool documents no network-less mode yet. The room gets a host-only network
        # of its own instead; pass network="none" to try one when the tool has it.
        self.network_name = network
        if network == "none":
            self.network, self.detail = "none", "Apple's container tool: a VM with its own kernel and no network."

    def available(self) -> bool:
        return (
            platform.system() == "Darwin"
            and platform.machine() == "arm64"
            and _macos_major() >= 26
            and shutil.which(self.program) is not None
        )

    async def prepare(self) -> None:
        if self.network_name == "none":
            return
        listed = await _output([self.program, "network", "list"])
        if not any(line.split()[:1] == [self.network_name] for line in listed.splitlines()):
            await _call([self.program, "network", "create", "--internal", self.network_name])

    def start_command(self) -> list[str]:
        return [self.program, "run", "--interactive", "--rm", "--name", self.container, "--network", self.network_name,
                "--no-dns", "--cap-drop", "ALL", "--cpus", "2", "--memory", "2G", IMAGE]  # fmt: skip

    def stop_command(self) -> list[str]:
        return [self.program, "stop", self.container]

    def root_command(self, argv: Sequence[str]) -> list[str]:
        return [self.program, "exec", "--interactive", "--user", "root", self.container, *argv]

    def build_commands(self, context: Path) -> list[list[str]]:
        return [[self.program, "build", "--tag", IMAGE, "--file", str(context / "Containerfile"), str(context)]]


class Lima(Backend):
    """Lima on an older Mac: a Linux VM with no folders from the Mac, and the room as a container in it."""

    name = "lima"
    isolation = "vm+container"
    network = "none"
    detail = "Lima: a container with no network inside a Linux VM. Its own kernel, but the network wall is the container's."
    VM = "june-workroom"
    # Lima's own default template (Ubuntu, with the image digests it pins), with no folder from this Mac,
    # no port forwarded to it, none of its proxy settings, and at most 4 CPUs, 4 GiB of memory and 20 GiB of disk.
    # SSH not over vsock: with Lima 2.3 on macOS 27 its vsock forwarder fell into a loop that wrote gigabytes of log.
    SETTINGS = (
        '.portForwards = [{"guestIP": "0.0.0.0", "guestPortRange": [1, 65535], "ignore": true}]'
        " | .propagateProxyEnv = false | .ssh.overVsock = false"
    )
    CREATE = ("--tty=false", "--mount-none", "--cpus", "4", "--memory", "4", "--disk", "20", "--set", SETTINGS, "template:default")

    def __init__(self, program: str = "limactl") -> None:
        self.program = program

    def available(self) -> bool:
        return platform.system() == "Darwin" and shutil.which(self.program) is not None

    def _in_vm(self, *argv: str) -> list[str]:
        return [self.program, "shell", "--workdir", "/", self.VM, *argv]

    async def prepare(self) -> None:
        listed = await _output([self.program, "list", "--format", "{{.Name}} {{.Status}}"])
        status = dict(line.split(" ", 1) for line in listed.splitlines() if " " in line)
        if self.VM not in status:
            await _call([self.program, "create", "--name", self.VM, *self.CREATE])
        if status.get(self.VM) != "Running":
            await _call([self.program, "start", "--tty=false", self.VM])

    async def warm(self) -> None:
        """Start the VM if it exists and is stopped (about a minute). A VM that does not exist is not created here: that
        downloads an image, and it waits for the first thing that needs a room."""
        listed = await _output([self.program, "list", "--format", "{{.Name}} {{.Status}}"])
        status = dict(line.split(" ", 1) for line in listed.splitlines() if " " in line)
        if self.VM in status and status[self.VM] != "Running":
            await _call([self.program, "start", "--tty=false", self.VM])

    def start_command(self) -> list[str]:
        return self._in_vm("nerdctl", "run", "--interactive", "--rm", "--name", self.container, "--network", "none",
                           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", IMAGE)  # fmt: skip

    def stop_command(self) -> list[str]:
        return self._in_vm("nerdctl", "stop", self.container)

    def root_command(self, argv: Sequence[str]) -> list[str]:
        return self._in_vm("nerdctl", "exec", "--interactive", "--user", "root", self.container, *argv)

    def build_commands(self, context: Path) -> list[list[str]]:
        inside = "/tmp/june-workroom-build"
        return [
            self._in_vm("rm", "-rf", inside),
            [self.program, "copy", "-r", str(context), f"{self.VM}:{inside}"],
            self._in_vm("nerdctl", "build", "--tag", IMAGE, "--file", f"{inside}/Containerfile", inside),
        ]


class Podman(Backend):
    """Podman on Linux, with no network. With gVisor (``runsc``) the room gets a kernel of its own in user space.

    ``--http-proxy=false``: Podman would otherwise copy this machine's proxy settings (which can hold a password)
    into the room.
    """

    name = "podman"

    def __init__(self, program: str = "podman", *, gvisor: str | None = "runsc") -> None:
        self.program = program
        self.runsc = shutil.which(gvisor) if gvisor else None
        if self.runsc:
            self.isolation, self.detail = "gvisor", "Podman with gVisor: a kernel of its own in user space, no network."
        else:
            self.isolation, self.detail = "container", "Podman: a container on this machine's kernel, no network."

    def available(self) -> bool:
        return platform.system() == "Linux" and shutil.which(self.program) is not None

    def start_command(self) -> list[str]:
        runtime = ["--runtime", self.runsc] if self.runsc else []
        return [self.program, "run", "--interactive", "--rm", "--name", self.container, "--network", "none", *runtime,
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "1024",
                "--memory", "2g", "--log-driver", "none", "--http-proxy=false", IMAGE]  # fmt: skip

    def stop_command(self) -> list[str]:
        return [self.program, "stop", self.container]

    def root_command(self, argv: Sequence[str]) -> list[str]:
        return [self.program, "exec", "--interactive", "--user", "root", self.container, *argv]

    def build_commands(self, context: Path) -> list[list[str]]:
        return [[self.program, "build", "--tag", IMAGE, "--file", str(context / "Containerfile"), str(context)]]


class Fake(Backend):
    """The runner as a plain program on this machine, in a temporary folder. No walls at all: tests only."""

    name = "fake"
    isolation = "none"
    network = "host"
    detail = "Fake: runs on this machine with no walls. For tests only."

    def __init__(self, root: Path | None = None) -> None:
        self.root = root

    def for_room(self, label: str) -> Fake:
        other = super().for_room(label)
        if other.root is not None:
            other.root = other.root / label
        return other

    def available(self) -> bool:
        return RUNNER.exists()

    async def prepare(self) -> None:
        if self.root is None:
            self.root = Path(tempfile.mkdtemp(prefix="june-workroom-"))

    def start_command(self) -> list[str]:
        return [sys.executable, "-I", str(RUNNER), "--root", str(self.root), "--proxy-port", "0"]

    def environment(self) -> dict[str, str]:
        # Nothing of the server's own environment (keys, tokens) goes into the fake room either.
        return {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(self.root), "TMPDIR": tempfile.gettempdir()}


BACKENDS: tuple[type[Backend], ...] = (AppleContainer, Lima, Podman)


def pick_backend(prefer: str | None = None, *, sealed: bool = False) -> Backend:
    """The first back end that is installed here, or ``prefer`` if it is. Raises ``WorkroomUnavailable``.

    ``sealed``: only a back end whose rooms have no network of their own (``network == "none"``), so the proxy is
    their only way out. June's hands use only those (``rooms.py``)."""
    if prefer == "fake":
        return Fake()
    choices = [kind() for kind in BACKENDS if prefer in (None, kind.name)]
    if prefer and not choices:
        raise WorkroomUnavailable(f"There is no workroom back end called {prefer}.")
    unsealed = ""
    for backend in choices:
        if backend.available():
            if sealed and backend.network != "none":
                unsealed = (
                    f"The {backend.name} back end gives its rooms a {backend.network} network, which can reach this "
                    "machine without the gate, so June doesn't put her hands there."
                )
                continue
            return backend
    if unsealed:
        raise WorkroomUnavailable(unsealed)
    raise WorkroomUnavailable(NO_BACKEND if prefer is None else f"The {prefer} back end isn't installed here. {NO_BACKEND}")


async def _call(argv: Sequence[str], *, stdin: bytes | None = None, seconds: float = 1800) -> bytes:
    """Run a back end's program and return what it printed. Raises ``WorkroomError`` with its last words.

    Its output goes to files, not pipes, and the wait is for the program itself: ``limactl start`` leaves a
    helper running that keeps whatever it was given open, and waiting for a pipe to close would never end.
    """
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        child = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=out, stderr=err,
        )  # fmt: skip
        try:
            async with asyncio.timeout(seconds):
                if stdin is not None:
                    child.stdin.write(stdin)
                    await child.stdin.drain()
                    child.stdin.close()
                await child.wait()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                child.kill()
            await child.wait()
            raise WorkroomError(f"{Path(argv[0]).name} took too long.", TOOK_TOO_LONG) from None
        out.seek(0)
        err.seek(0)
        printed, said = out.read(), err.read()
    if child.returncode != 0:
        words = said.decode(errors="replace").strip().splitlines()[-1:] or ["no message"]
        raise WorkroomError(f"{Path(argv[0]).name} failed: {words[0][:300]}", COULD_NOT_START)
    return printed


async def _output(argv: Sequence[str]) -> str:
    return (await _call(argv, seconds=120)).decode(errors="replace")


# --- the room ---


def _decode(value: object) -> bytes:
    if not isinstance(value, str):
        raise WorkroomError("The workroom sent something that isn't data.")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise WorkroomError("The workroom sent something that isn't data.") from None


# How the room reaches the proxy: its address on this machine, or a callable that gets a connection to it for this
# room (``EgressProxy.open``), so the proxy knows which room every request came from.
Egress = tuple[str, int] | Callable[[str], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


@dataclass
class Spawned:
    """A long-lived program in the room. ``reader`` and ``writer`` are its stream; ``close`` stops it."""

    room: Workroom
    number: int
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    pid: int | None = None  # inside the room
    last_words: str = ""  # why it stopped, when its launcher said so on its stream (``app_packages/runtime.py``)

    async def close(self) -> None:
        self.writer.close()
        await self.room._close_stream(self.number)


class Workroom:
    def __init__(self, backend: Backend, *, egress: Egress | None = None, label: str = "room") -> None:
        self.backend = backend
        self.egress = egress  # where the proxy listens on this machine; None: no internet at all
        self.label = label  # which room this is, for the proxy: commands, browser, tool-<name>
        self.proxy_inside: str | None = None  # where the room's own programs find the proxy
        self.root_inside: str | None = None  # the room's work folder, as its programs see it
        self._child: asyncio.subprocess.Process | None = None
        self._tasks: set[asyncio.Task] = set()
        self._waiting: dict[int, asyncio.Future] = {}
        self._streams: dict[int, asyncio.StreamWriter] = {}
        self._ended: dict[int, set[str]] = {}
        self._next = 1
        self._next_program = -1  # streams for programs the core starts count down from -1
        self._lock = asyncio.Lock()
        self._last_words = bytearray()
        self._stderr: asyncio.Task | None = None

    @classmethod
    def pick(cls, prefer: str | None = None, *, egress: Egress | None = None) -> Workroom:
        return cls(pick_backend(prefer), egress=egress)

    @property
    def running(self) -> bool:
        return self._child is not None and self._child.returncode is None

    def status(self) -> Status:
        backend = self.backend
        return Status(backend.name, self.running, backend.isolation, backend.network, self.egress is not None, backend.detail)

    # --- starting and stopping ---

    async def build(self) -> None:
        """Build the image from ``server/workroom``. Takes minutes the first time."""
        await self.backend.prepare()
        for argv in self.backend.build_commands(WORKROOM_DIR):
            await _call(argv)

    async def start(self, *, seconds: float = 120) -> None:
        if self.running:
            return
        await self.backend.prepare()
        self._child = await asyncio.create_subprocess_exec(
            *self.backend.start_command(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=self.backend.environment(), limit=MAX_LINE,
        )  # fmt: skip
        self._stderr = asyncio.create_task(self._keep_last_words(self._child.stderr))
        hello, words, plain = None, "The workroom did not start", COULD_NOT_START
        try:
            async with asyncio.timeout(seconds):
                hello = await self._hello()
        except TimeoutError:
            words, plain = "The workroom did not start in time", "The workroom took too long to start. Try again in a minute."
        except BaseException:  # cancelled while it started (a caller's own time ran out): stop what was spawned first
            await asyncio.shield(self.stop())
            raise
        if hello is None:
            await self._settle()
            message = self._why_stopped(words)
            await self.stop()
            raise WorkroomError(message, plain)
        proxy, root = hello.get("proxy"), hello.get("root")
        self.proxy_inside = f"http://{proxy}" if isinstance(proxy, str) and len(proxy) < 100 else None
        self.root_inside = root if isinstance(root, str) and root.startswith("/") and len(root) < 1000 else None
        self._spawn(self._read())

    async def _hello(self) -> dict | None:
        """The runner's first words, or None if it stopped before saying them."""
        while True:
            try:
                line = await self._child.stdout.readline()
            except ValueError:  # a line longer than any hello
                return None
            if not line:
                return None
            with contextlib.suppress(ValueError):
                hello = json.loads(line)
                if isinstance(hello, dict) and hello.get("op") == "hello":
                    return hello

    async def _settle(self) -> None:
        """Give a room that failed a moment to finish saying why."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(3):
                await self._child.wait()
                await self._stderr

    async def stop(self) -> None:
        child, self._child = self._child, None
        if child is not None and child.returncode is None:
            if child.stdin:
                child.stdin.close()  # the runner stops itself and everything it started
            try:
                async with asyncio.timeout(10):
                    await child.wait()
            except TimeoutError:
                if command := self.backend.stop_command():
                    with contextlib.suppress(WorkroomError, OSError):
                        await _call(command, seconds=30)
                with contextlib.suppress(ProcessLookupError):
                    child.kill()
                await child.wait()
        for number in tuple(self._streams):
            self._drop(number)
        tasks = (*self._tasks, *([self._stderr] if self._stderr else []))
        self._stderr = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._fail_waiting("The workroom stopped.")

    async def _keep_last_words(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(4096):
            self._last_words += chunk
            del self._last_words[:-2000]

    def _why_stopped(self, words: str) -> str:
        last = self._last_words.decode(errors="replace").strip().splitlines()[-1:]
        return f"{words}: {last[0][:300]}" if last else f"{words}."

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _fail_waiting(self, words: str, plain: str = "") -> None:
        waiting, self._waiting = self._waiting, {}
        for future in waiting.values():
            if not future.done():
                future.set_exception(WorkroomError(words, plain))

    # --- requests ---

    async def _send(self, message: dict) -> None:
        if not self.running or self._child.stdin is None:
            raise WorkroomError("The workroom isn't running.")
        line = json.dumps(message, separators=(",", ":")).encode() + b"\n"
        async with self._lock:
            try:
                self._child.stdin.write(line)
                await self._child.stdin.drain()
            except (OSError, RuntimeError) as error:
                raise WorkroomError("The workroom stopped.") from error

    async def _ask(self, message: dict, *, seconds: float) -> dict:
        number, self._next = self._next, self._next + 1
        future = asyncio.get_running_loop().create_future()
        self._waiting[number] = future
        try:
            await self._send({"id": number, **message})
            async with asyncio.timeout(seconds):
                reply = await future
        except TimeoutError:
            raise WorkroomError("The workroom did not answer in time.") from None
        finally:
            self._waiting.pop(number, None)
        if reply.get("ok") is not True:
            error = reply.get("error")
            raise WorkroomError(error[:300] if isinstance(error, str) else "The workroom refused.")
        return reply

    async def run(
        self, command: str | Sequence[str], *, cwd: str = ".", timeout: float = 60, env: dict[str, str] | None = None
    ) -> RunResult:
        """Run a command in a folder under the room's work folder. A string runs in ``sh -c``."""
        argv = ["/bin/sh", "-c", command] if isinstance(command, str) else [str(part) for part in command]
        reply = await self._ask({"op": "run", "argv": argv, "cwd": cwd, "timeout": timeout, "env": env}, seconds=timeout + 30)
        code = reply.get("exit")
        return RunResult(
            exit=code if isinstance(code, int) and not isinstance(code, bool) else None,
            stdout=_decode(reply.get("stdout", "")),
            stderr=_decode(reply.get("stderr", "")),
            timed_out=reply.get("timed_out") is True,
            truncated=reply.get("truncated") is True,
        )

    async def put(self, path: str, data: bytes, *, mode: int = 0o644) -> None:
        await self._ask({"op": "put", "path": path, "data": base64.b64encode(data).decode(), "mode": mode}, seconds=120)

    async def get(self, path: str) -> bytes:
        return _decode((await self._ask({"op": "get", "path": path}, seconds=120)).get("data"))

    async def scan(self, path: str) -> list[tuple[str, str, int, int, str]]:
        """Everything under a folder of the work folder: (path, kind, size, mode, sha-256). Kind is "d", "f", "l"
        (a link), "o", or "?" (couldn't be read: what is under it is unknown, not gone). What the room says is
        checked here: a bad entry is an error, never a guess."""
        entries = (await self._ask({"op": "scan", "path": path}, seconds=300)).get("entries")
        if not isinstance(entries, list):
            raise WorkroomError("The workroom sent a list that isn't one.")
        found = []
        for entry in entries:
            if not (isinstance(entry, list) and len(entry) == 5 and isinstance(entry[0], str) and entry[1] in ("d", "f", "l", "o", "?")
                    and type(entry[2]) is int and type(entry[3]) is int and isinstance(entry[4], str)):  # fmt: skip
                raise WorkroomError("The workroom sent a list that isn't one.")
            found.append((entry[0], entry[1], entry[2], entry[3], entry[4]))
        return found

    async def remove(self, paths: Sequence[str]) -> None:
        """Remove files, links and empty folders under the work folder."""
        if paths:
            await self._ask({"op": "remove", "paths": list(paths)}, seconds=120)

    async def spawn(
        self, argv: Sequence[str], *, pipe: str = "stdio", cwd: str = ".", env: dict[str, str] | None = None,
        seconds: float = 60,
    ) -> Spawned:
        """Start a long-lived program in the room. Its stream is its standard input and output (``stdio``), or
        Chromium's debugging pipe (``cdp``: descriptors 3 and 4). Nothing else in the room can reach that stream."""
        number = self._next_program
        self._next_program -= 1
        ours, theirs = socket.socketpair()
        try:
            inner_reader, inner_writer = await asyncio.open_connection(sock=ours, limit=MAX_LINE)
            reader, writer = await asyncio.open_connection(sock=theirs, limit=MAX_LINE)
        except BaseException:
            ours.close()
            theirs.close()
            raise
        self._streams[number], self._ended[number] = inner_writer, set()
        self._spawn(self._pump(number, inner_reader))
        message = {"op": "spawn", "argv": [str(part) for part in argv], "stream": number, "pipe": pipe, "cwd": cwd, "env": env}
        try:
            reply = await self._ask(message, seconds=seconds)
        except BaseException:
            self._drop(number)
            writer.close()
            raise
        pid = reply.get("pid")
        return Spawned(self, number, reader, writer, pid if type(pid) is int else None)

    async def _close_stream(self, number: int) -> None:
        if number in self._streams:
            self._drop(number)
            with contextlib.suppress(WorkroomError):
                await self._send({"op": "close", "stream": number})

    async def check(self, script: Path = CHECK_SCRIPT, *, seconds: float = 300) -> RunResult:
        """Run the escape check as root inside the running room."""
        command = self.backend.root_command(["bash", "-s"])
        if command is None:
            raise WorkroomUnavailable(f"The {self.backend.name} back end has no room to check.")
        if not self.running:
            raise WorkroomError("Start the workroom first.")
        child = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            async with asyncio.timeout(seconds):
                out, err = await child.communicate(script.read_bytes())
        except TimeoutError:
            child.kill()
            await child.wait()
            return RunResult(None, b"", b"The check took too long.", timed_out=True)
        return RunResult(child.returncode, out, err)

    # --- what the room sends ---

    async def _read(self) -> None:
        stdout = self._child.stdout
        try:
            while line := await stdout.readline():
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "stream" in message:
                    await self._stream(message)
                elif type(number := message.get("id")) is int and (future := self._waiting.get(number)) and not future.done():
                    future.set_result(message)
        except (ValueError, OSError):
            log.warning("The workroom sent a line that is too long; closing the channel.")
        finally:
            self._fail_waiting(self._why_stopped("The workroom stopped"), STOPPED_MIDWAY)
            for number in tuple(self._streams):
                self._drop(number)

    async def _stream(self, message: dict) -> None:
        number, op = message.get("stream"), message.get("op")
        if type(number) is not int:
            return
        if op == "open":
            # The room opens streams numbered above zero; below zero are the programs the core started.
            if self.egress is None or number <= 0 or number in self._streams or len(self._streams) >= MOST_STREAMS:
                await self._send({"op": "close", "stream": number})
                return
            try:
                async with asyncio.timeout(10):
                    if callable(self.egress):
                        reader, writer = await self.egress(self.label)
                    else:
                        reader, writer = await asyncio.open_connection(*self.egress)
            except Exception:  # no proxy now: that stream goes nowhere, and the channel carries on
                await self._send({"op": "close", "stream": number})
                return
            self._streams[number], self._ended[number] = writer, set()
            self._spawn(self._pump(number, reader))
            return
        writer = self._streams.get(number)
        if writer is None:
            return
        try:
            if op == "data":
                writer.write(_decode(message.get("data")))
                await writer.drain()
            elif op == "eof":
                if writer.can_write_eof():
                    writer.write_eof()
                self._end(number, "from room")
            else:
                self._drop(number)
        except (OSError, WorkroomError):
            self._drop(number)
            with contextlib.suppress(WorkroomError):
                await self._send({"op": "close", "stream": number})

    async def _pump(self, number: int, reader: asyncio.StreamReader) -> None:
        """From the proxy back into the room."""
        try:
            while data := await reader.read(CHUNK):
                if number not in self._streams:
                    return
                await self._send({"op": "data", "stream": number, "data": base64.b64encode(data).decode()})
            if number in self._streams:
                await self._send({"op": "eof", "stream": number})
                self._end(number, "to room")
        except (OSError, WorkroomError):
            if number in self._streams:
                self._drop(number)
                with contextlib.suppress(WorkroomError):
                    await self._send({"op": "close", "stream": number})

    def _end(self, number: int, side: str) -> None:
        ended = self._ended.get(number)
        if ended is not None:
            ended.add(side)
            if len(ended) == 2:
                self._drop(number)

    def _drop(self, number: int) -> None:
        writer = self._streams.pop(number, None)
        self._ended.pop(number, None)
        if writer is not None:
            writer.close()


# --- command line ---


async def _command_line(args) -> int:
    from .egress import EgressProxy, web_only

    try:
        backend = pick_backend(args.backend)
    except WorkroomUnavailable as error:
        print(error, file=sys.stderr)
        return 3
    if args.action == "status":
        print(f"{backend.name}: {backend.detail}")
        return 0
    room = Workroom(backend)
    if args.action == "build":
        await room.build()
        print(f"Built {IMAGE} with {backend.name}.")
        return 0
    proxy = EgressProxy(web_only)
    room.egress = await proxy.start()
    try:
        await room.start()
        if args.action == "check":
            result = await room.check()
            sys.stdout.buffer.write(result.stdout)
            sys.stderr.buffer.write(result.stderr)
            return 0 if result.ok else 1
        result = await room.run(args.command, timeout=args.timeout)
        sys.stdout.buffer.write(result.stdout)
        sys.stderr.buffer.write(result.stderr)
        return result.exit if result.exit is not None else 124
    finally:
        await room.stop()
        await proxy.stop()


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m june_server.workroom", description="June's workroom.")
    parser.add_argument("--backend", choices=[kind.name for kind in BACKENDS] + ["fake"], help="pick one instead of the first found")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status", help="which back end this machine has")
    commands.add_parser("build", help="build the workroom image")
    commands.add_parser("check", help="start the room and run the escape check in it as root")
    run = commands.add_parser("run", help="start the room and run one command in it")
    run.add_argument("--timeout", type=float, default=60)
    run.add_argument("command", nargs="+")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        return asyncio.run(_command_line(args))
    except (WorkroomError, WorkroomUnavailable) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

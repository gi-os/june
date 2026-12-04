"""Running an app's parts in the workroom: one room per part, and the app proxy as the only way out.

- **The view** runs in a fresh room with no proxy at all (``Workroom(egress=None)``): no way out, whatever a policy
  says. One short run per look, refresh or action.
- **The background part** runs in a fresh room per run and per account. In an app that lists hosts it has the app
  proxy, with a lease for reads only; otherwise no network.
- **Tools** are an MCP program in a room per account, which stays while it is used and stops after 10 idle minutes.
  Calls to one account's room run one at a time, so the proxy always knows which call, and which class, is in
  flight. Between calls the lease allows nothing.

Code runs as ``python3 -I -B`` with a memory cap (``RLIMIT_AS``) set before the app's own code starts. The package's
files go in with ``put`` for each run and nothing comes back but what the program prints. Nothing of the server's own
environment goes in: a run gets the room's proxy, the app rooms' certificate and, for tools, its account's stand-in.

Only the gate starts a tool call (``Gate`` hands call ``call_tool``); ``tests/test_gate.py`` checks it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..apps import nested_too_deep
from ..workroom import Backend, RunResult, Workroom, WorkroomError, WorkroomUnavailable
from .manifest import Manifest, Tool
from .proxy import AppCA, AppPolicy, AppProxy, Lease
from .store import Record, Store

log = logging.getLogger("june.apps.runtime")

# Set the memory cap, then run the app's file as __main__ with its own folder on the path.
LAUNCH = (
    "import os, resource, runpy, sys\n"
    "most = int(sys.argv[1])\n"
    "try:\n"
    "    resource.setrlimit(resource.RLIMIT_AS, (most, most))\n"
    "except (ValueError, OSError):\n"
    "    pass\n"
    "script = sys.argv[2]\n"
    "sys.argv = [script]\n"
    "sys.path.insert(0, os.path.dirname(os.path.abspath(script)))\n"
    "runpy.run_path(script, run_name='__main__')\n"
)
# The tools program's launcher also says why it stopped, as one line on its stream: the room keeps a program's error
# output to itself, and without this the owner hears only that the connection closed.
TOOLS_LAUNCH = LAUNCH.replace(
    "runpy.run_path(script, run_name='__main__')\n",
    "try:\n"
    "    runpy.run_path(script, run_name='__main__')\n"
    "except BaseException as problem:\n"
    "    if not isinstance(problem, (SystemExit, KeyboardInterrupt)):\n"
    "        import json, traceback\n"
    "        words = traceback.format_exception_only(type(problem), problem)[-1].strip()\n"
    "        sys.stdout.write(json.dumps({'june_stopped': words}) + '\\n')\n"
    "        sys.stdout.flush()\n"
    "    raise\n",
)
PACKAGE = "pkg"
MOST_RESULT = 20_000
MOST_PAGES = 20  # pages of a tool list, at most


@dataclass(frozen=True)
class Limits:
    view_seconds: float = 10
    background_seconds: float = 60
    call_seconds: float = 30
    view_memory: int = 256 * 1024 * 1024
    background_memory: int = 512 * 1024 * 1024
    tools_memory: int = 512 * 1024 * 1024
    view_output: int = 500 * 1024
    background_output: int = 1024 * 1024
    run_requests: int = 100
    run_out: int = 256 * 1024
    call_requests: int = 50
    call_out: int = 256 * 1024
    idle: float = 600


class RunFailed(Exception):
    """A run or a call that didn't work. The message is short and plain, and never holds what the app printed.

    ``said`` is what a tools program said about why it stopped (its launcher's last words, or the error it answered
    with). Only the kit's own check shows it, to the app's maker on their machine: never the owner, never the model."""

    def __init__(self, message: str = "", said: str = "") -> None:
        super().__init__(message)
        self.said = said


def _mcp_error(problem: BaseException) -> BaseException | None:
    """The MCP library's error in ``problem``, which its task groups hand on wrapped in an exception group; or None."""
    from mcp.shared.exceptions import MCPError

    while isinstance(problem, BaseExceptionGroup):
        found = problem.subgroup(lambda one: isinstance(one, (MCPError, BaseExceptionGroup)))
        if found is None:
            return None
        problem = found.exceptions[0]
    return problem if isinstance(problem, MCPError) else None


def _stopped(started: list, problem: BaseException) -> RunFailed:
    """The failure when a tools program's stream ended or answered with an error, in place of the MCP library's
    "Connection closed". What the program said (its launcher's last words, ``TOOLS_LAUNCH``, or its error) goes in
    ``said``, never in the message."""
    words = next((spawned.last_words for spawned in started if getattr(spawned, "last_words", "")), "")
    if words:
        return RunFailed("Its tools program stopped", said=words)
    said = " ".join(str(problem).split())[:200]
    if said == "Connection closed":
        return RunFailed("Its tools program stopped before it answered")
    return RunFailed("Its tools program answered with an error", said=said)


def pin(tool) -> str:
    """The SHA-256 of what a tool says about itself: name, title, description, input schema and hints."""
    hints = getattr(tool, "annotations", None)
    shown = {
        "name": getattr(tool, "name", ""), "title": getattr(tool, "title", None) or "", "description": getattr(tool, "description", None) or "",
        "input_schema": getattr(tool, "input_schema", None) or {}, "hints": hints.model_dump(exclude_none=True) if hints is not None else {},
    }  # fmt: skip
    return hashlib.sha256(json.dumps(shown, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def definition(tool) -> dict:
    hints = getattr(tool, "annotations", None)
    return {
        "description": (getattr(tool, "description", None) or "")[:1000], "input_schema": getattr(tool, "input_schema", None) or {},
        "hints": hints.model_dump(exclude_none=True) if hints is not None else {},
    }  # fmt: skip


def render(result) -> str:
    parts = []
    for block in getattr(result, "content", None) or []:
        if getattr(block, "type", "") == "text":
            parts.append(block.text)
        else:
            parts.append(f"[{getattr(block, 'type', 'something')}]")
    text = "\n".join(part for part in parts if part).strip()
    if not text and getattr(result, "structured_content", None):
        text = json.dumps(result.structured_content, ensure_ascii=False)
    text = text or "(nothing came back)"
    return text[:MOST_RESULT] + ("\n… (cut: it was longer)" if len(text) > MOST_RESULT else "")


class AppRuntime:
    """Runs parts of installed apps. ``backend`` is the workroom's back end, or None when this machine has none:
    then nothing with local tools, a background part or hosts runs (``needs_workroom``)."""

    def __init__(
        self, gate, store: Store, *, backend: Backend | None, ca_folder: Path, limits: Limits = Limits(), python: str = "python3",
        connect=None, upstream=None, pause: Callable[[str, str], None] | None = None,
    ) -> None:
        self.gate = gate
        self.store = store
        self.backend = backend
        self.limits = limits
        self.python = python
        self.policy = AppPolicy(gate)
        self._ca_folder = ca_folder
        self._ca: AppCA | None = None
        self._connect, self._upstream = connect, upstream
        self._proxy: AppProxy | None = None
        self._pause = pause or (lambda install_id, why: None)
        self._tool_rooms: dict[str, Workroom] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._idle: dict[str, asyncio.TimerHandle] = {}

    @property
    def on(self) -> bool:
        return self.backend is not None

    @property
    def ca(self) -> AppCA:
        """The app rooms' certificate authority, made the first time a room with network needs it."""
        if self._ca is None:
            self._ca = AppCA(self._ca_folder)
        return self._ca

    @property
    def proxy(self) -> AppProxy:
        if self._proxy is None:
            more = {"connect": self._connect} if self._connect else {}
            self._proxy = AppProxy(self.policy, self.ca, upstream=self._upstream, **more)
        return self._proxy

    # --- rooms ---

    async def _room(self, label: str, network: bool) -> Workroom:
        if self.backend is None:
            raise WorkroomUnavailable("This server has no workroom, so this app's code can't run here.")
        room = Workroom(self.backend.for_room(label), egress=self.proxy.open if network else None, label=label)
        await room.start()
        return room

    async def _load(self, room: Workroom, record: Record, network: bool) -> None:
        """The package's files, and the app rooms' certificate when the room has network."""
        folder = self.store.package_dir(record.install_id)
        for path in sorted(folder.rglob("*")):
            if path.is_file() and not path.is_symlink():
                await room.put(f"{PACKAGE}/{path.relative_to(folder).as_posix()}", path.read_bytes(), mode=0o644)
        if network:
            await room.put("ca.pem", self.ca.pem(), mode=0o644)

    def _env(self, room: Workroom, network: bool, stand_in: str = "") -> dict[str, str]:
        env: dict[str, str] = {"PYTHONDONTWRITEBYTECODE": "1"}
        if network:
            ca = f"{room.root_inside or '/work'}/ca.pem"
            env.update({"SSL_CERT_FILE": ca, "REQUESTS_CA_BUNDLE": ca, "CURL_CA_BUNDLE": ca})
        if stand_in:
            env["JUNE_ACCOUNT_TOKEN"] = stand_in
        return env

    def lease(self, record: Record, manifest: Manifest, part: str, who: str, account: str = "", call: Tool | None = None) -> Lease:
        """What a room may do now: the approved hosts, the account's stand-in and header, the budgets."""
        approved = {host.host: host for host in manifest.hosts if host.host in record.hosts}
        stand_ins = {item.stand_in: item.id for item in record.accounts if item.stand_in}
        mine = record.account(account)
        bound, inject = {}, {}
        if mine is not None:
            spec = manifest.account(mine.kind)
            if spec is not None and spec.inject:
                inject[mine.id] = spec.header
                for host in manifest.hosts:
                    if host.account == mine.kind:
                        bound[host.host] = mine.id
        run = part == "background"
        return Lease(
            who=who, install_id=record.install_id, part=part, hosts=approved, account=account, call=call,
            most_requests=self.limits.run_requests if run else self.limits.call_requests,
            most_out=self.limits.run_out if run else self.limits.call_out, stand_ins=stand_ins, bound=bound, inject=inject,
            token=lambda account_id: self.store.token(record.install_id, account_id),
            on_leak=lambda host: self._pause(record.install_id, f"{record.name} tried to send its key somewhere else ({host})"),
            paused=lambda: self._paused(record.install_id),
        )  # fmt: skip

    def _paused(self, install_id: str) -> bool:
        try:
            return self.store.get(install_id).paused
        except KeyError:
            return True

    # --- a view or a background run ---

    async def run_part(self, record: Record, manifest: Manifest, part: str, request: dict, *, account: str = "") -> tuple[dict, Lease | None]:
        """Run the view or the background part once, with ``request`` on its standard input. Returns what it printed,
        checked to be one JSON object within the size limit, and the lease (with the proxy's lines) for a network run."""
        if part not in ("view", "background"):
            raise ValueError(part)
        script = manifest.view if part == "view" else manifest.background
        network = part == "background" and bool(manifest.hosts)
        seconds = self.limits.view_seconds if part == "view" else self.limits.background_seconds
        memory = self.limits.view_memory if part == "view" else self.limits.background_memory
        most = self.limits.view_output if part == "view" else self.limits.background_output
        label = f"app-{record.install_id}-{part}" + (f"-{account}" if account else "")
        lease = self.lease(record, manifest, part, label, account) if network else None
        started = time.monotonic()
        room = await self._room(label, network)
        try:
            await self._load(room, record, network)
            await room.put("in.json", json.dumps(request).encode(), mode=0o600)
            stand_in = record.account(account).stand_in if account and record.account(account) else ""
            if lease is not None:
                self.policy.begin(lease)
            try:
                result = await room.run(
                    ["/bin/sh", "-c", 'exec "$0" -I -B -c "$1" "$2" "$3" < in.json', self.python, LAUNCH, str(memory), f"{PACKAGE}/{script}"],
                    cwd=".", timeout=seconds, env=self._env(room, network, stand_in if part == "background" else ""),
                )
            finally:
                if lease is not None:
                    self.policy.end(lease)
        finally:
            await room.stop()
        self._log(record, part, request.get("reason", request.get("action", "look")), result, started, lease)
        if lease is not None and lease.failed:
            raise RunFailed(lease.failed)
        return self._output(result, most), lease

    def _output(self, result: RunResult, most: int) -> dict:
        if result.timed_out:
            raise RunFailed("It took too long")
        if result.exit != 0:
            raise RunFailed(f"It stopped with an error (exit {result.exit})")
        if result.truncated or len(result.stdout) > most:
            raise RunFailed("It printed too much")
        try:
            text = result.stdout.decode("utf-8")
            if nested_too_deep(text):  # Python's own limit is a RecursionError on 3.12 and none at all on 3.14
                raise ValueError("nested too deep")
            out = json.loads(text)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise RunFailed("What it printed isn't JSON") from None
        if not isinstance(out, dict):
            raise RunFailed("What it printed isn't one JSON object")
        return out

    def _log(self, record: Record, part: str, reason: str, result: RunResult, started: float, lease: Lease | None, call: str = "") -> None:
        """One line per run or call in the app's own log (``june app logs``): never shown to a model."""
        entry = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "part": part, "reason": str(reason)[:40], "call": call,
            "exit": result.exit, "timed_out": result.timed_out, "seconds": round(time.monotonic() - started, 2),
            "output": len(result.stdout), "errors": result.stderr[-2000:].decode("utf-8", "replace"),
            "requests": [[line.host, line.method, line.path, line.status, line.got] for line in (lease.lines if lease else [])],
        }  # fmt: skip
        with contextlib.suppress(OSError, KeyError):
            path = self.store.folder(record.install_id) / "runs.jsonl"
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")

    # --- tools ---

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def _tools_room(self, record: Record, manifest: Manifest, account: str) -> tuple[Workroom, str]:
        label = f"app-{record.install_id}-tools" + (f"-{account}" if account else "")
        room = self._tool_rooms.get(label)
        if room is not None and room.running:
            return room, label
        network = bool(manifest.hosts)
        room = await self._room(label, network)
        try:
            await self._load(room, record, network)
        except BaseException:
            await room.stop()
            raise
        self._tool_rooms[label] = room
        return room, label

    @contextlib.asynccontextmanager
    async def _program(self, room: Workroom, record: Record, manifest: Manifest, account: str, started: list | None = None):
        """The tools program's stream. ``started`` gets the program, for its last words if the stream ends."""
        from ..rooms import _session_streams

        stand_in = record.account(account).stand_in if account and record.account(account) else ""
        network = bool(manifest.hosts)
        spawned = await room.spawn(
            ["/bin/sh", "-c", 'exec "$0" -I -B -c "$1" "$2" "$3"', self.python, TOOLS_LAUNCH, str(self.limits.tools_memory), f"{PACKAGE}/{manifest.tools_run}"],
            pipe="stdio", cwd=".", env=self._env(room, network, stand_in),
        )
        if started is not None:
            started.append(spawned)
        try:
            async with _session_streams(spawned) as streams:
                yield streams
        finally:
            with contextlib.suppress(Exception):
                await spawned.close()

    async def list_tools(self, record: Record, manifest: Manifest, account: str = "") -> list:
        """The tools the program lists, as the MCP library has them. No network while it lists."""
        from mcp.client import Client

        async with self._lock(f"{record.install_id}/{account}"):
            room, label = await self._tools_room(record, manifest, account)
            started: list = []
            try:
                async with asyncio.timeout(self.limits.call_seconds):
                    async with Client(self._program(room, record, manifest, account, started), read_timeout_seconds=self.limits.call_seconds) as client:
                        found, cursor = [], None
                        for _ in range(MOST_PAGES):  # a long list comes in pages
                            page = await client.list_tools(cursor=cursor)
                            found += list(page.tools)
                            cursor = getattr(page, "next_cursor", None)
                            if not cursor:
                                break
                        return found
            except (TimeoutError, WorkroomError) as problem:
                raise RunFailed("Its tools didn't answer") from problem
            except Exception as problem:
                if (ended := _mcp_error(problem)) is None:
                    raise
                raise _stopped(started, ended) from problem
            finally:
                self._stop_later(label)

    async def call_tool(self, record: Record, manifest: Manifest, account: str, tool: Tool, arguments: dict) -> tuple[str, bool]:
        """One call, inside a lease that lets this call's class through the proxy and nothing after it. Returns what
        came back as text and whether the tool said it failed. Only the gate calls this."""
        from mcp.client import Client

        async with self._lock(f"{record.install_id}/{account}"):
            room, label = await self._tools_room(record, manifest, account)
            lease = self.lease(record, manifest, "tools", label, account, call=tool)
            self.policy.begin(lease)
            started = time.monotonic()
            program: list = []
            try:
                async with asyncio.timeout(self.limits.call_seconds + 5):
                    async with Client(self._program(room, record, manifest, account, program), read_timeout_seconds=self.limits.call_seconds) as client:
                        result = await client.call_tool(tool.name, arguments, read_timeout_seconds=self.limits.call_seconds)
            except (TimeoutError, WorkroomError) as problem:
                raise RunFailed("The tool didn't answer in time") from problem
            except Exception as problem:
                if (ended := _mcp_error(problem)) is None:
                    raise
                raise _stopped(program, ended) from problem
            finally:
                self.policy.end(lease)
                self._stop_later(label)
                self._log(record, "tools", "call", RunResult(0, b"", b""), started, lease, call=tool.name)
            if lease.failed:
                raise RunFailed(lease.failed)
            return render(result), bool(getattr(result, "is_error", False))

    def _stop_later(self, label: str) -> None:
        handle = self._idle.pop(label, None)
        if handle is not None:
            handle.cancel()
        self._idle[label] = asyncio.get_running_loop().call_later(self.limits.idle, lambda: asyncio.ensure_future(self._stop_room(label)))

    async def _stop_room(self, label: str) -> None:
        self._idle.pop(label, None)
        room = self._tool_rooms.pop(label, None)
        if room is not None:
            await room.stop()

    async def stop(self, install_id: str | None = None) -> None:
        """Stop the app's tool rooms (all apps' with None)."""
        for label in [label for label in self._tool_rooms if install_id is None or label.startswith(f"app-{install_id}-")]:
            handle = self._idle.pop(label, None)
            if handle is not None:
                handle.cancel()
            await self._stop_room(label)
        if install_id is None and self._proxy is not None:
            await self._proxy.stop()

    async def escape_check(self, record: Record, manifest: Manifest, account: str = "") -> RunResult:
        """The workroom's escape check, run as root in this app's tools room while it is up."""
        room, label = await self._tools_room(record, manifest, account)
        try:
            return await room.check()
        finally:
            self._stop_later(label)

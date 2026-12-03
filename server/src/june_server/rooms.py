"""June's hands in the workroom: which hand runs where, and the gate as the only way out.

With a workroom on this machine (``workroom.py``), June's hands move into it, one room per kind of hand:

- ``commands``: commands the owner approved (``command.run``). The read-only basics (``ls``, ``df``, local git) still
  run on the server: they are checked word by word, run with no shell, and some are about the server itself.
- ``browser``: Chromium, driven from here over its debugging pipe (``CdpBridge``).
- ``tool-<name>``: one room for each tool server whose program runs over stdio (``tool_program``).

A room has no network of its own and its own channel to the core, so the proxy knows for certain which room every
request came from: a command can't borrow the browser's way out, and code June didn't write (a script, a tool
program) never shares a machine with the browser's sign-ins.

Every request from a room reaches the internet only through ``EgressProxy``, whose policy is ``GatePolicy``: each one
is a gate decision of kind ``net.fetch``, its target the host and port (and, for plain http, the path), recorded in
the audit log. A read is a way out too, since an address can carry what June knows: after outside text, a command
may reach only the hosts named in the line the owner approved (``Activity.named``). Nobody can be asked in the
middle of a command, so another host is refused, with words the command prints.

The workspace (``RoomWorkspace``): the server's ``<data>/workspace`` stays the owner's copy. Before a command, what
changed there is copied into the room; after it, what changed in the room comes back: files and folders only, never a
link, never executable, and never the parts of a ``.git`` folder that can make git on the server run a program.

The switch: ``[workroom] use`` (``auto``, ``never`` or ``always``), or ``JUNE_WORKROOM`` in the environment, which
wins. ``auto`` uses a workroom when a back end is installed; once it does, a room that fails is an error, never a
quiet way back to running on the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import secrets
import stat
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .egress import EgressProxy, Verdict
from .workroom import Backend, Spawned, Workroom, WorkroomError, WorkroomUnavailable, pick_backend

__all__ = [
    "Activity", "CdpBridge", "GatePolicy", "RoomWorkspace", "Rooms", "doctor_line", "hosts_named", "mode_of", "returnable",
]  # fmt: skip

log = logging.getLogger("june.rooms")

MODES = ("auto", "never", "always")
ENVIRONMENT = "JUNE_WORKROOM"
COMMANDS, BROWSER = "commands", "browser"
IDLE_STOP = 15 * 60.0  # the commands room stops after this long with nothing to do
INSIDE = "workspace"  # where the workspace is, under the room's work folder
MOST_FILES = 100_000
MOST_FILE = 64 * 1024 * 1024  # what the runner moves in one put or get
AT_ONCE = 8  # files moved at the same time
MOST_MESSAGE = 64 * 1024 * 1024  # one message on Chromium's debugging pipe
NO_ROOM = 'June runs her hands only in her workroom ([workroom] use = "always"), and this machine has none.'


def mode_of(settings) -> str:
    said = os.environ.get(ENVIRONMENT, "").strip().lower()
    return said if said in MODES else settings.workroom.use


# A host inside an address: scheme://[user@]host, or git's user@host:path.
_ADDRESS = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://(?:[^\s/@?#]*@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)"
    r"|(?<![\w.@-])[A-Za-z0-9._-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+):"
)


def hosts_named(text: str) -> frozenset[str]:
    """The hosts ``text`` names in an address (``https://github.com/x``, or git's ``user@host:path``), in lower case.

    Only in an address: a bare word like ``setup.sh`` or ``notes.md`` is a file to the owner who reads the card,
    and also a domain anyone can buy."""
    found = set()
    for url_host, git_host in _ADDRESS.findall(text or ""):
        host = (url_host or git_host).strip("[]").lower().rstrip(".")
        if host:
            found.add(host)
    return frozenset(found)


# --- the gate as the proxy's policy -------------------------------------------------------------


@dataclass
class Activity:
    """What a room is doing now, for the gate: which turn it is part of and what the owner saw."""

    who: str
    detail: str
    turn: dict | None = None
    named: frozenset[str] = frozenset()  # hosts the owner saw on the card
    escalates: bool = False  # after outside text, a host not named is refused
    allowed: set[str] = field(default_factory=set)  # hosts approved while it ran (a later hook: nobody is asked now)

    def knows(self, host: str) -> bool:
        return any(host == name or host.endswith("." + name) for name in (*self.named, *self.allowed))


def _detail(who: str) -> str:
    if who == BROWSER:
        return "June's browser"
    if who.startswith("tool-"):
        return f"the {who[5:]} tool server"
    return who


class GatePolicy:
    """``EgressProxy``'s policy for June's rooms: every request is a gate decision, recorded.

    - Kind ``net.fetch``, target ``host:port`` (and the path, for plain http). The owner's rules for ``net.fetch``
      apply to every room; a pause stops them all.
    - Every request is recorded, and counts against no limit: the action that started it did (``command.run``,
      ``mcp.call``, ``browser.navigate``).
    - The browser: what June does with it already passed the gate (``browser.navigate``, typing, clicks); what a page
      loads by itself is recorded.
    - A tool program: the call that hands it June's words passed the gate (``mcp.call``); its traffic is recorded.
    - A command: after outside text, a host its line doesn't name is refused. There is nobody to ask in the middle
      of a command, so the refusal says what to do: ask the owner for a command that names the host.

    Grants (PR 150): ``Gate.check`` is where a grant turns an ``ask`` into an ``allow``, so a grant for ``net.fetch``
    on a host will cover it here with no change. Asking the owner in the middle of a command goes through
    ``Activity.allowed``, which nothing fills yet."""

    def __init__(self, gate) -> None:
        self.gate = gate
        self.activities: dict[str, Activity] = {}

    def begin(self, activity: Activity) -> None:
        self.activities[activity.who] = activity

    def end(self, activity: Activity) -> None:
        if self.activities.get(activity.who) is activity:
            del self.activities[activity.who]

    async def __call__(self, host: str, port: int, method: str, path: str | None, *, who: str | None = None) -> tuple[Verdict, str]:
        target = f"{host}:{port}{path or ''}"
        if who is None:
            return Verdict.DENY, "June can't tell which of her rooms asked"
        activity = self.activities.get(who)
        if activity is None:
            if who == COMMANDS:
                return Verdict.DENY, "no command of June's is running"
            activity = Activity(who, _detail(who))
        tainted = self.gate.tainted(activity.turn)
        new = activity.escalates and tainted and not activity.knows(host)
        # Recorded, but counted against no limit: the action that started it was (command.run, mcp.call,
        # browser.navigate), and one npm install makes hundreds of requests.
        decision = await self.gate.check("net.fetch", target, activity.detail, tainted=tainted, ask_anyway=new, count=False)
        if decision.allowed:
            return Verdict.ALLOW, ""
        if decision.denied:
            return Verdict.DENY, decision.reason
        self.gate.sentinel.record("net.fetch", target, "refused: nobody to ask", ref=decision.id)
        if new:
            return Verdict.DENY, (
                f"June read something from outside first, and {host} isn't in an address in the command they approved. "
                f"Ask them to approve a command that names it, like https://{host}/"
            )
        return Verdict.DENY, decision.reason or "This needs their OK"


# --- the workspace, in and out of the commands room ----------------------------------------------

# What may come back from a ``.git`` folder: git's objects, refs and their logs, the index and a few files of state.
# Never its config, hooks, info, modules, worktrees, alternates or the state of a rebase: with those, git on the
# server could be made to run a program, or to read another repository.
GIT_FILES = {"head", "orig_head", "fetch_head", "merge_head", "commit_editmsg", "index", "packed-refs", "shallow"}
GIT_FOLDERS = {"objects", "refs", "logs"}


def _fold(name: str) -> str:
    """A name as a case-blind file system compares it: without accents, marks or invisible characters, in lower case."""
    split = unicodedata.normalize("NFKD", name)
    return "".join(c for c in split if unicodedata.category(c) not in ("Mn", "Me", "Cf")).casefold()


def returnable(path: str, kind: str) -> bool:
    """Whether a file (``f``) or folder (``d``) the room made may come back to the server's workspace."""
    if kind not in ("f", "d"):
        return False
    parts = path.split("/")  # as the room wrote it: "a/./b" and "/x" are refused, not tidied
    if any(part in ("", ".", "..") or "\0" in part for part in parts):
        return False
    folded = [_fold(part) for part in parts]
    if ".git" not in folded:
        return True
    at = folded.index(".git")
    rest = folded[at + 1 :]
    if not rest:
        return kind == "d"  # a .git file points git at another folder
    if ".git" in rest:
        return False
    if len(rest) == 1 and rest[0] in GIT_FILES:
        return kind == "f"
    if rest[0] not in GIT_FOLDERS:
        return False
    return not (rest[0] == "objects" and len(rest) > 1 and rest[1] == "info")  # alternates live there


Entry = tuple[str, bool, str]  # kind, executable, sha-256


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RoomWorkspace:
    """The workspace, copied into the commands room before a command and back after it.

    Each side's changes go one way: what changed on the server since the last copy goes in, what the command changed
    in the room comes back (when ``returnable``). What the room keeps to itself (links, a ``.git/config``) lasts as long
    as the room."""

    def __init__(self, room: Workroom, host: Path) -> None:
        self.room = room
        self.host = host
        self.host_known: dict[str, Entry] = {}  # the server's copy, as of the last copy either way
        self.room_known: dict[str, Entry] = {}  # the room's, the same
        self._hashes: dict[str, tuple[int, int, int, str]] = {}

    # --- the server's side ---

    def scan_host(self) -> dict[str, Entry]:
        """Files and folders in the server's workspace. Links and anything else are left where they are."""
        found: dict[str, Entry] = {}
        if not self.host.is_dir():
            return found
        pending = [self.host]
        while pending:
            folder = pending.pop()
            try:
                listed = list(os.scandir(folder))
            except OSError:
                continue
            for entry in listed:
                if len(found) >= MOST_FILES:
                    raise WorkroomError(f"The workspace has more than {MOST_FILES} files, too many for the workroom.")
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                name = Path(entry.path).relative_to(self.host).as_posix()
                if stat.S_ISDIR(info.st_mode):
                    found[name] = ("d", False, "")
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    digest = self._hash(entry.path, info)
                    if digest:
                        found[name] = ("f", bool(info.st_mode & 0o100), digest)
        return found

    def _hash(self, path: str, info: os.stat_result) -> str:
        known = self._hashes.get(path)
        if known and known[:3] == (info.st_ino, info.st_size, info.st_mtime_ns):
            return known[3]
        if info.st_size > MOST_FILE:
            raise WorkroomError(f"{Path(path).name} is too big to take into the workroom.")
        digest = hashlib.sha256()
        try:
            with open(path, "rb", buffering=0) as file:
                for block in iter(lambda: file.read(1024 * 1024), b""):
                    digest.update(block)
        except OSError:
            return ""
        self._hashes[path] = (info.st_ino, info.st_size, info.st_mtime_ns, digest.hexdigest())
        return digest.hexdigest()

    def _folder_on_host(self, parts: Sequence[str]) -> Path | None:
        """The folder for these parts in the server's workspace, made if missing. None if a link or a file is in the way."""
        here = self.host
        for part in parts:
            here = here / part
            try:
                info = os.lstat(here)
            except FileNotFoundError:
                try:
                    os.mkdir(here, 0o755)
                except FileExistsError:
                    pass
                info = os.lstat(here)
            if not stat.S_ISDIR(info.st_mode):
                return None
        return here

    def _write_host(self, name: str, data: bytes) -> str | None:
        """Write a file that came back. Returns a reason when it can't: never through a link, never executable."""
        parts = PurePosixPath(name).parts
        folder = self._folder_on_host(parts[:-1])
        if folder is None:
            return f"{name}: a link or a file is in the way"
        target = folder / parts[-1]
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(os.lstat(target).st_mode):
                return f"{name}: something that isn't a file is there"
        temporary = folder / f".june-{secrets.token_hex(6)}.part"
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            os.fchmod(handle, 0o644)
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.replace(temporary, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise
        return None

    def _remove_host(self, name: str, kind: str) -> None:
        """Remove a file or empty folder the room removed, if the server's copy is still the one the room had."""
        parts = PurePosixPath(name).parts
        here = self.host
        for part in parts[:-1]:
            here = here / part
            try:
                if not stat.S_ISDIR(os.lstat(here).st_mode):
                    return
            except FileNotFoundError:
                return
        target = here / parts[-1]
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            return
        if kind == "d" and stat.S_ISDIR(info.st_mode):
            with contextlib.suppress(OSError):
                os.rmdir(target)  # only when empty: what's left there is the owner's
        elif kind == "f" and stat.S_ISREG(info.st_mode) and self._hash(str(target), info) == self.host_known.get(name, ("", False, ""))[2]:
            os.unlink(target)

    # --- in and out ---

    async def bring_in(self) -> None:
        """What changed in the server's workspace since the last copy, into the room."""
        now = await asyncio.to_thread(self.scan_host)
        gone = [name for name in self.host_known if name not in now]
        # A file that became a folder, or the other way round, goes first.
        turned = [name for name, entry in now.items() if name in self.room_known and self.room_known[name][0] != entry[0]]
        await self.room.remove([f"{INSIDE}/{name}" for name in (*gone, *turned)])
        for name in (*gone, *turned):
            self.room_known.pop(name, None)
        sending = [name for name, entry in now.items() if entry[0] == "f" and self.host_known.get(name) != entry]
        folders = [name for name, entry in now.items() if entry[0] == "d" and name not in self.room_known]
        limit = asyncio.Semaphore(AT_ONCE)

        async def send(name: str) -> None:
            async with limit:
                data = await asyncio.to_thread((self.host / name).read_bytes)
                await self.room.put(f"{INSIDE}/{name}", data, mode=0o755 if now[name][1] else 0o644)
                self.room_known[name] = ("f", now[name][1], _sha(data))

        await asyncio.gather(*(send(name) for name in sending))
        empty = [name for name in folders if not any(other.startswith(name + "/") for other in now)]
        if empty:
            made = await self.room.run(["mkdir", "-p", "--", *empty], cwd=INSIDE, timeout=30)
            if not made.ok:
                raise WorkroomError("Could not make the workspace's folders in the workroom.")
        for name in folders:
            self.room_known[name] = ("d", False, "")
        self.host_known = now

    async def bring_back(self) -> str:
        """What the command changed in the room, onto the server. Returns what didn't come back, in a few words."""
        scanned = await self.room.scan(INSIDE)
        now: dict[str, Entry] = {}
        for name, kind, _size, mode, digest in scanned:
            now[name] = (kind, kind == "f" and bool(mode & 0o100), digest)
        changed = [name for name, entry in now.items() if self.room_known.get(name) != entry]
        gone = [name for name in self.room_known if name not in now]
        kept_back: list[str] = []
        limit = asyncio.Semaphore(AT_ONCE)

        async def fetch(name: str) -> None:
            async with limit:
                data = await self.room.get(f"{INSIDE}/{name}")
                if _sha(data) != now[name][2]:
                    kept_back.append(f"{name}: it changed while being copied")
                    return
                try:
                    why = await asyncio.to_thread(self._write_host, name, data)
                except OSError as problem:
                    why = f"{name}: {problem.strerror or type(problem).__name__}"
                if why:
                    kept_back.append(why)
                else:
                    self.host_known[name] = ("f", False, now[name][2])

        for name in sorted(changed, key=lambda name: name.count("/")):
            kind = now[name][0]
            if kind == "d" and returnable(name, "d"):
                try:
                    made = await asyncio.to_thread(self._folder_on_host, PurePosixPath(name).parts)
                except OSError:
                    made = None
                if made is not None:
                    self.host_known[name] = ("d", False, "")
                else:
                    kept_back.append(f"{name}: a link or a file is in the way")
            elif kind in ("l", "o") and name in self.room_known:
                gone.append(name)  # a file the room turned into a link: the server's copy goes, the link stays there
        await asyncio.gather(*(fetch(name) for name in changed if now[name][0] == "f" and returnable(name, "f")))
        for name in sorted(gone, key=lambda name: name.count("/"), reverse=True):
            kind = self.room_known[name][0]
            if returnable(name, kind) and name in self.host_known:
                try:
                    await asyncio.to_thread(self._remove_host, name, kind)
                except OSError as problem:
                    kept_back.append(f"{name} wasn't removed: {problem.strerror or type(problem).__name__}")
                if not (self.host / name).exists():
                    self.host_known.pop(name, None)
        self.room_known = now
        if not kept_back:
            return ""
        shown = "; ".join(kept_back[:5]) + (f"; and {len(kept_back) - 5} more" if len(kept_back) > 5 else "")
        return f"(Not copied back to the workspace: {shown}.)"


# --- the browser's debugging pipe, as a WebSocket Playwright can use ------------------------------


class CdpBridge:
    """Playwright reaches the room's Chromium through a WebSocket on this machine's loopback, at a path only this
    process knows. Each message becomes one on Chromium's debugging pipe (JSON ending in a NUL byte), and back.

    Chromium in the room listens on no port: nothing else in the room, and no page, can reach its debugging channel."""

    def __init__(self, spawned: Spawned) -> None:
        self.spawned = spawned
        self._server = None
        self._busy = False

    async def start(self) -> str:
        from websockets.asyncio.server import serve

        path = "/" + secrets.token_urlsafe(18)

        def check(connection, request):
            if request.path != path or self._busy:
                return connection.respond(403, "No\n")
            return None

        self._server = await serve(
            self._carry, "127.0.0.1", 0, process_request=check, max_size=MOST_MESSAGE, compression=None,
            ping_interval=None, max_queue=64,
        )  # fmt: skip
        port = next(iter(self._server.sockets)).getsockname()[1]
        return f"ws://127.0.0.1:{port}{path}"

    async def _carry(self, socket) -> None:
        self._busy = True
        reader, writer = self.spawned.reader, self.spawned.writer

        async def to_chromium() -> None:
            async for message in socket:
                writer.write((message.encode() if isinstance(message, str) else message) + b"\0")
                await writer.drain()

        async def from_chromium() -> None:
            while True:
                try:
                    message = await reader.readuntil(b"\0")
                except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
                    return
                await socket.send(message[:-1].decode("utf-8", "replace"))

        tasks = [asyncio.create_task(to_chromium()), asyncio.create_task(from_chromium())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await socket.close()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        await self.spawned.close()


# --- a tool program's standard input and output, as the MCP library's streams -----------------------


@contextlib.asynccontextmanager
async def _session_streams(spawned: Spawned):
    """The same streams ``mcp.client.stdio.stdio_client`` makes, over a program in a room."""
    import anyio
    import mcp_types
    from mcp.shared.message import SessionMessage

    read_writer, read_stream = anyio.create_memory_object_stream(0)
    write_stream, write_reader = anyio.create_memory_object_stream(0)

    async def from_program() -> None:
        async with read_writer:
            while True:
                try:
                    line = await spawned.reader.readline()
                except (ValueError, ConnectionError):  # a line longer than any message, or the stream broke
                    return
                if not line:
                    return
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    message = SessionMessage(mcp_types.jsonrpc_message_adapter.validate_json(text, by_name=False))
                except ValueError as problem:
                    message = problem
                try:
                    await read_writer.send(message)
                except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                    return

    async def to_program() -> None:
        try:
            async with write_reader:
                async for message in write_reader:
                    data = message.message.model_dump_json(by_alias=True, exclude_unset=True)
                    spawned.writer.write(data.encode() + b"\n")
                    await spawned.writer.drain()
        except (anyio.ClosedResourceError, anyio.BrokenResourceError, ConnectionError):
            await read_writer.aclose()

    async with anyio.create_task_group() as group:
        group.start_soon(from_program)
        group.start_soon(to_program)
        try:
            yield read_stream, write_stream
        finally:
            group.cancel_scope.cancel()
            for stream in (read_stream, write_stream):
                await stream.aclose()


# --- the rooms -----------------------------------------------------------------------------------


class Rooms:
    """June's rooms, started when first needed, and the proxy every one of them goes out through."""

    def __init__(self, settings, gate, *, backend: Backend | None = None, mode: str | None = None, connect=None) -> None:
        self.settings = settings
        self.gate = gate
        self._connect = connect  # how the proxy reaches a site; None: the public internet (tests pass their own)
        self.mode = mode or mode_of(settings)
        self.backend: Backend | None = None
        self.why_none = ""
        if self.mode != "never":
            try:
                self.backend = backend or pick_backend(settings.workroom.backend or None)
            except WorkroomUnavailable as problem:
                self.why_none = str(problem)
        self.policy = GatePolicy(gate)
        self._proxy: EgressProxy | None = None
        self._rooms: dict[str, Workroom] = {}
        self._starting = asyncio.Lock()
        self._commands = asyncio.Lock()
        self._workspace: RoomWorkspace | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._idle_task: asyncio.Task | None = None

    # --- the switch ---

    @property
    def on(self) -> bool:
        """June's hands run in rooms."""
        return self.backend is not None and self.mode != "never"

    @property
    def refusal(self) -> str | None:
        """Words for an action that must not run: ``always``, and no workroom here."""
        return NO_ROOM if self.mode == "always" and self.backend is None else None

    def tool_in_room(self, name: str) -> bool:
        """Whether a tool server's program starts in a room. False also when it must not start at all (see ``refusal``)."""
        return self.on and (self.mode == "always" or name not in self.settings.workroom.tools_on_server)

    # --- rooms ---

    async def proxy(self) -> EgressProxy:
        if self._proxy is None or self._proxy.address is None:
            self._proxy = EgressProxy(self.policy, **({"connect": self._connect} if self._connect else {}))
            await self._proxy.start()
        return self._proxy

    async def room(self, label: str) -> Workroom:
        """The room for ``label``, started if it isn't running."""
        if not self.on:
            raise WorkroomUnavailable(self.refusal or self.why_none or "June's workroom is off.")
        async with self._starting:
            room = self._rooms.get(label)
            if room is not None and room.running:
                return room
            if room is not None:
                await room.stop()
            proxy = await self.proxy()
            room = Workroom(self.backend.for_room(label), egress=proxy.open, label=label)
            await room.start()
            self._rooms[label] = room
            return room

    async def stop_room(self, label: str) -> None:
        room = self._rooms.pop(label, None)
        if room is not None:
            await room.stop()

    async def stop(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        for label in tuple(self._rooms):
            await self.stop_room(label)
        if self._proxy is not None:
            await self._proxy.stop()
            self._proxy = None

    def status(self) -> dict:
        return {
            "mode": self.mode,
            "backend": self.backend.name if self.backend else None,
            "running": sorted(label for label, room in self._rooms.items() if room.running),
        }

    # --- commands ---

    async def run_command(
        self, line: str, *, workspace: Path, folder: str, env: dict[str, str], timeout: float, turn: dict | None
    ) -> tuple[int, str]:
        """Run an approved command in the commands room, with the workspace copied in before and back after.
        One at a time: the gate knows which command every request belongs to."""
        async with self._commands:
            if self._idle is not None:
                self._idle.cancel()
                self._idle = None
            try:
                room = await self.room(COMMANDS)
                if self._workspace is None or self._workspace.room is not room or self._workspace.host != workspace:
                    self._workspace = RoomWorkspace(room, workspace)  # a new room starts empty
                copy = self._workspace
                await copy.bring_in()
                activity = Activity(COMMANDS, f"a command: {line[:160]}", turn, named=hosts_named(line), escalates=True)
                self.policy.begin(activity)
                try:
                    where = str(PurePosixPath(INSIDE) / folder) if folder not in ("", ".") else INSIDE
                    result = await room.run(["/bin/sh", "-c", line], cwd=where, timeout=timeout, env=env)
                finally:
                    self.policy.end(activity)
                try:
                    missed = await copy.bring_back()
                except (WorkroomError, OSError) as problem:  # it ran: say so, and what didn't come back
                    self._workspace = None  # copy it all next time
                    missed = f"(The workspace didn't come back from the workroom: {problem})"
            finally:
                self._idle = asyncio.get_running_loop().call_later(IDLE_STOP, self._stop_when_idle)
        if result.timed_out:
            return 124, f"stopped after {timeout:g} s" + (f"\n{missed}" if missed else "")
        output = (result.stdout + result.stderr).decode("utf-8", "replace").strip()
        if missed:
            output = f"{output}\n{missed}".strip()
        return (result.exit if result.exit is not None else 1), output

    def _stop_when_idle(self) -> None:
        self._idle = None
        self._idle_task = asyncio.ensure_future(self._idle_stop())

    async def _idle_stop(self) -> None:
        async with self._commands:
            self._workspace = None
            await self.stop_room(COMMANDS)

    # --- the browser ---

    async def browser(self, argv_for: Callable[[str, str], list[str]]) -> tuple[str, Callable]:
        """Start Chromium in the browser room. ``argv_for(proxy, folder)`` is its command line, given where the room's
        proxy is and the room's work folder. Returns a WebSocket address for ``connect_over_cdp`` and a function that
        stops it all."""
        room = await self.room(BROWSER)
        try:
            argv = argv_for(room.proxy_inside or "http://127.0.0.1:3128", room.root_inside or "/work")
            spawned = await room.spawn(argv, pipe="cdp", cwd=".")
            bridge = CdpBridge(spawned)
            address = await bridge.start()
        except BaseException:
            await self.stop_room(BROWSER)
            raise

        async def stop() -> None:
            await bridge.stop()
            await self.stop_room(BROWSER)

        return address, stop

    # --- tool servers ---

    @contextlib.asynccontextmanager
    async def tool_program(self, name: str, command: str, args: Sequence[str]):
        """A tool server's program in a room of its own, as the MCP library's read and write streams."""
        label = f"tool-{name}"
        room = await self.room(label)
        spawned = None
        try:
            spawned = await room.spawn([command, *args], pipe="stdio")
            async with _session_streams(spawned) as streams:
                yield streams
        finally:
            if spawned is not None:
                with contextlib.suppress(Exception):
                    await spawned.close()
            await self.stop_room(label)

    async def door(self, name: str) -> str:
        """The proxy address a remote tool server's connection goes through, naming it to the gate."""
        return (await self.proxy()).door(f"tool-{name}")


def doctor_line(settings) -> tuple[str, str, str]:
    """``june doctor``'s one line about the workroom: (level, text, fix)."""
    mode = mode_of(settings)
    if mode == "never":
        return "warn", 'off ([workroom] use = "never"): commands, the browser and tool programs run on this machine', ""
    try:
        backend = pick_backend(settings.workroom.backend or None)
    except WorkroomUnavailable:
        if mode == "always":
            return "fail", 'use = "always" and there is none here, so June runs no commands, browser or tool programs', "install one (server/docs/workroom.md)"
        return "warn", "none here, so commands run in the command sandbox, and the browser and tool programs on this machine", "install Lima or Apple's container tool (server/docs/workroom.md)"
    return "ok", f"{backend.name}: approved commands, the browser and tool programs run there", ""

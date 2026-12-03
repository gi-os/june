#!/usr/bin/env python3
"""The runner inside June's workroom. Standard library only.

It talks to June's core over its own standard input and output, one JSON object a line,
and does four things:

- runs a command in a folder under the work folder, with a time limit, as this user;
- puts, gets, lists and removes files under the work folder;
- starts a long-lived program (a tool server, the browser) whose input and output are a
  stream on the same channel: its standard input and output, or Chromium's debugging pipe
  (file descriptors 3 and 4), never a port another program in the room could reach;
- carries the room's internet traffic: it listens on 127.0.0.1:3128 inside the room, and
  each connection there becomes a stream over the same channel to the proxy June's core
  runs. The room needs no network of its own.

Core to room:  {"id": 1, "op": "run", "argv": [...], "cwd": "jobs/1", "timeout": 60, "env": {...}}
               {"id": 2, "op": "put", "path": "a.txt", "data": "<base64>", "mode": 420}
               {"id": 3, "op": "get", "path": "a.txt"}
               {"id": 4, "op": "scan", "path": "workspace"}
               {"id": 5, "op": "remove", "paths": ["workspace/old.txt"]}
               {"id": 6, "op": "spawn", "argv": [...], "stream": -1, "pipe": "stdio" | "cdp", "cwd": ".", "env": {...}}
               {"id": 7, "op": "ping"}
               {"op": "data" | "eof" | "close", "stream": 7, "data": "<base64>"}
Room to core:  {"op": "hello", "version": 2, "proxy": "127.0.0.1:3128", "root": "/work"}
               {"id": 1, "ok": true, ...} or {"id": 1, "ok": false, "error": "..."}
               {"op": "open" | "data" | "eof" | "close", "stream": 7, "data": "<base64>"}

Streams the room opens (to the proxy) have numbers above zero; streams for programs the core
started have the number the core gave, below zero.

Nothing else is ever written to standard output. Closing standard input stops the runner
and everything it started.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import stat
import signal
import sys
import tempfile
from pathlib import Path

VERSION = 2
MAX_FILE = 64 * 1024 * 1024
MAX_OUTPUT = 1024 * 1024
MAX_SECONDS = 3600
MAX_LINE = 96 * 1024 * 1024  # a put of MAX_FILE in base64 fits
MOST_STREAMS = 256
CHUNK = 48 * 1024
MOST_ENTRIES = 100_000  # what one scan lists
MOST_PROGRAMS = 16  # long-lived programs at once
# From the runner's own environment, which the image sets: where Playwright's Chromium is.
KEPT = ("PLAYWRIGHT_BROWSERS_PATH",)


class Refused(Exception):
    """A request the runner won't do, with words for June."""


async def stdio() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=MAX_LINE)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    transport, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, sys.stdout)
    return reader, asyncio.StreamWriter(transport, protocol, reader, loop)


class Runner:
    def __init__(self, root: Path, out: asyncio.StreamWriter, proxy_host: str, proxy_port: int) -> None:
        self.root = root.resolve()
        self.out = out
        self.proxy = (proxy_host, proxy_port)
        self.lock = asyncio.Lock()
        self.streams: dict[int, asyncio.StreamWriter] = {}
        self.ended: dict[int, set[str]] = {}
        self.next_stream = 1
        self.tasks: set[asyncio.Task] = set()
        self.children: set[asyncio.subprocess.Process] = set()
        self.programs: dict[int, asyncio.subprocess.Process] = {}  # a stream's long-lived program
        self.hashes: dict[str, tuple[int, int, int, int, str]] = {}  # path -> (inode, size, mtime, ctime, sha-256)

    async def send(self, message: dict) -> None:
        line = json.dumps(message, separators=(",", ":")).encode() + b"\n"
        async with self.lock:
            self.out.write(line)
            await self.out.drain()

    def spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # --- paths ---

    def inside(self, name: object, *, follow: bool = True) -> Path:
        """A path under the work folder. With ``follow``, every link is followed first."""
        if not isinstance(name, str) or "\0" in name:
            raise Refused("Give a path as text")
        if name.startswith(("/", "~")) or ".." in Path(name).parts:
            raise Refused("Paths stay inside the work folder")
        path = (self.root / name).resolve() if follow else (self.root / name).parent.resolve() / Path(name).name
        if path != self.root and self.root not in path.parents:
            raise Refused("Paths stay inside the work folder")
        return path

    # --- requests ---

    async def handle(self, message: dict) -> None:
        number = message.get("id")
        try:
            op = message.get("op")
            if op == "run":
                reply = await self.run(message)
            elif op == "put":
                reply = await asyncio.to_thread(self.put, message)
            elif op == "get":
                reply = await asyncio.to_thread(self.get, message)
            elif op == "scan":
                reply = await asyncio.to_thread(self.scan, message)
            elif op == "remove":
                reply = await asyncio.to_thread(self.remove, message)
            elif op == "spawn":
                reply = await self.start_program(message)
            elif op == "ping":
                reply = {"version": VERSION}
            else:
                raise Refused("Unknown request")
            await self.send({"id": number, "ok": True, **reply})
        except Exception as error:  # every request gets an answer
            words = str(error) if isinstance(error, Refused) else f"{type(error).__name__}: {getattr(error, 'strerror', None) or 'failed'}"
            await self.send({"id": number, "ok": False, "error": words})

    def environment(self, extra: object) -> dict[str, str]:
        proxy = f"http://{self.proxy[0]}:{self.proxy[1]}"
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", str(self.root)),
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        }
        for name in KEPT:  # set by the image, needed by its programs
            if name in os.environ:
                env[name] = os.environ[name]
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[name] = env[name.lower()] = proxy
        env["NO_PROXY"] = env["no_proxy"] = ""
        if extra is not None:
            if not isinstance(extra, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in extra.items()):
                raise Refused("env is names and values as text")
            env.update(extra)
        return env

    async def run(self, message: dict) -> dict:
        argv = message.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
            raise Refused("Give the command as a list of words")
        folder = self.inside(message.get("cwd", "."))
        folder.mkdir(parents=True, exist_ok=True)
        seconds = message.get("timeout", 60)
        if not isinstance(seconds, (int, float)) or seconds <= 0:
            raise Refused("Give a time limit in seconds")
        seconds = min(float(seconds), MAX_SECONDS)
        env = self.environment(message.get("env"))
        try:
            child = await asyncio.create_subprocess_exec(
                *argv, cwd=folder, env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
            )  # fmt: skip
        except FileNotFoundError as error:
            raise Refused(f"No such program: {argv[0]}") from error
        self.children.add(child)
        outputs = {"stdout": bytearray(), "stderr": bytearray()}
        cut = {"stdout": False, "stderr": False}

        async def collect(name: str, stream: asyncio.StreamReader) -> None:
            while chunk := await stream.read(CHUNK):
                kept = outputs[name]
                kept += chunk
                if len(kept) > MAX_OUTPUT:
                    del kept[: len(kept) - MAX_OUTPUT]  # keep the end, where errors are
                    cut[name] = True

        readers = [asyncio.create_task(collect("stdout", child.stdout)), asyncio.create_task(collect("stderr", child.stderr))]
        timed_out = False
        try:
            async with asyncio.timeout(seconds):
                await asyncio.gather(*readers)
                await child.wait()
        except TimeoutError:
            timed_out = True
        finally:
            stop_group(child)
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            await child.wait()
            self.children.discard(child)
        return {
            "exit": child.returncode,
            "timed_out": timed_out,
            "stdout": base64.b64encode(outputs["stdout"]).decode(),
            "stderr": base64.b64encode(outputs["stderr"]).decode(),
            "truncated": cut["stdout"] or cut["stderr"],
        }

    def put(self, message: dict) -> dict:
        path = self.inside(message.get("path"), follow=False)
        if path == self.root:
            raise Refused("Give a file name")
        data = base64.b64decode(message.get("data", ""), validate=True)
        if len(data) > MAX_FILE:
            raise Refused("That file is too large")
        mode = message.get("mode", 0o644)
        if not isinstance(mode, int) or not 0 <= mode <= 0o777:
            raise Refused("Give the mode as a number")
        path.parent.mkdir(parents=True, exist_ok=True)
        # A new staging file each time (created, never opened over one already there), then one rename.
        handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".part", dir=path.parent)
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.chmod(temporary, mode)
            os.replace(temporary, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise
        return {"size": len(data)}

    def get(self, message: dict) -> dict:
        path = self.inside(message.get("path"))
        if not path.is_file():
            raise Refused("No such file")
        if path.stat().st_size > MAX_FILE:
            raise Refused("That file is too large")
        return {"data": base64.b64encode(path.read_bytes()).decode()}

    def scan(self, message: dict) -> dict:
        """Everything under a folder, links not followed: [path, kind, size, mode, sha-256].

        Kind is "d" (a folder), "f" (a file, with its hash), "l" (a link), "o" (anything else), or "?": a folder or
        file that couldn't be read. What is under a "?" isn't listed, and isn't gone either."""
        top = self.inside(message.get("path", "."), follow=False)
        entries: list[list] = []
        if not top.is_dir() or top.is_symlink():
            return {"entries": entries}
        seen: set[str] = set()
        pending = [top]
        while pending:
            folder = pending.pop()
            try:
                listed = sorted(os.scandir(folder), key=lambda entry: entry.name)
            except OSError:
                if folder != top:
                    entries.append([os.path.relpath(folder, top), "?", 0, 0, ""])
                continue
            for entry in listed:
                if len(entries) >= MOST_ENTRIES:
                    raise Refused(f"More than {MOST_ENTRIES} files there")
                name = os.path.relpath(entry.path, top)
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    entries.append([name, "?", 0, 0, ""])
                    continue
                mode = stat.S_IMODE(info.st_mode)
                if stat.S_ISDIR(info.st_mode):
                    entries.append([name, "d", 0, mode, ""])
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    digest = self.hash(entry.path, info)
                    entries.append([name, "f", info.st_size, mode, digest] if digest else [name, "?", 0, 0, ""])
                    seen.add(entry.path)
                else:
                    entries.append([name, "l" if stat.S_ISLNK(info.st_mode) else "o", 0, mode, ""])
        for path in set(self.hashes) - seen:
            if path.startswith(str(top) + os.sep):
                del self.hashes[path]
        return {"entries": entries}

    def hash(self, path: str, info: os.stat_result) -> str:
        """A file's SHA-256, kept while its inode, size and both times stay the same ("" if it can't be read).
        The change time is in it: a program can put back a modification time, never a change time."""
        stamp = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        known = self.hashes.get(path)
        if known and known[:4] == stamp:
            return known[4]
        digest = hashlib.sha256()
        try:
            with open(path, "rb", buffering=0) as file:
                for block in iter(lambda: file.read(1024 * 1024), b""):
                    digest.update(block)
        except OSError:
            return ""
        self.hashes[path] = (*stamp, digest.hexdigest())
        return digest.hexdigest()

    def remove(self, message: dict) -> dict:
        """Remove files and empty folders, deepest first. A link is removed, never followed."""
        names = message.get("paths")
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise Refused("Give the paths as a list")
        removed = 0
        for name in sorted(names, key=lambda name: name.count("/"), reverse=True):
            path = self.inside(name, follow=False)
            if path == self.root:
                raise Refused("Give a file name")
            try:
                if path.is_dir() and not path.is_symlink():
                    path.rmdir()
                else:
                    path.unlink()
                removed += 1
            except FileNotFoundError:
                continue
            except OSError:
                continue  # a folder that isn't empty: left as it is
        return {"removed": removed}

    # --- long-lived programs ---

    async def start_program(self, message: dict) -> dict:
        """A program whose input and output are the stream the core named: its standard input and output
        ("stdio"), or Chromium's debugging pipe on descriptors 3 and 4 ("cdp"). Closing the stream stops it."""
        number = message.get("stream")
        if type(number) is not int or number >= 0 or number in self.streams:
            raise Refused("Give a new stream number below zero")
        if len(self.programs) >= MOST_PROGRAMS:
            raise Refused("Too many programs running")
        argv = message.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
            raise Refused("Give the command as a list of words")
        pipe = message.get("pipe", "stdio")
        if pipe not in ("stdio", "cdp"):
            raise Refused("The pipe is stdio or cdp")
        folder = self.inside(message.get("cwd", "."))
        folder.mkdir(parents=True, exist_ok=True)
        env = self.environment(message.get("env"))
        loop = asyncio.get_running_loop()
        try:
            if pipe == "stdio":
                child = await asyncio.create_subprocess_exec(
                    *argv, cwd=folder, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True, limit=MAX_LINE,
                )  # fmt: skip
                reader, writer = child.stdout, child.stdin
            else:
                down, up = _high_pipe(), _high_pipe()  # (read, write): to the program, and from it
                try:
                    child = await asyncio.create_subprocess_exec(
                        sys.executable, "-I", "-c", ONTO_3_AND_4, str(down[0]), str(up[1]), *argv,
                        cwd=folder, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL, start_new_session=True, pass_fds=(down[0], up[1]),
                    )  # fmt: skip
                except BaseException:
                    for fd in (*down, *up):
                        os.close(fd)
                    raise
                os.close(down[0])
                os.close(up[1])
                reader = asyncio.StreamReader(limit=MAX_LINE)
                await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(up[0], "rb", 0))
                transport, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, os.fdopen(down[1], "wb", 0))
                writer = asyncio.StreamWriter(transport, protocol, None, loop)
        except FileNotFoundError as error:
            raise Refused(f"No such program: {argv[0]}") from error
        self.children.add(child)
        self.programs[number] = child
        self.streams[number] = writer
        self.ended[number] = set()
        self.spawn(self.pump(number, reader))
        self.spawn(self.reap(number, child))
        return {"pid": child.pid}

    async def reap(self, number: int, child: asyncio.subprocess.Process) -> None:
        await child.wait()
        self.children.discard(child)
        if self.programs.get(number) is child:
            del self.programs[number]

    # --- streams to the proxy ---

    async def accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(self.streams) >= MOST_STREAMS:
            writer.close()
            return
        number, self.next_stream = self.next_stream, self.next_stream + 1
        self.streams[number] = writer
        self.ended[number] = set()
        await self.send({"op": "open", "stream": number})
        await self.pump(number, reader)

    async def pump(self, number: int, reader: asyncio.StreamReader) -> None:
        """What a connection or a program says, to the core."""
        try:
            while data := await reader.read(CHUNK):
                if number not in self.streams:
                    return
                await self.send({"op": "data", "stream": number, "data": base64.b64encode(data).decode()})
            if number in self.streams:
                await self.send({"op": "eof", "stream": number})
                self.end(number, "out")
        except OSError:
            if number in self.streams:
                await self.send({"op": "close", "stream": number})
                self.drop(number)

    def end(self, number: int, side: str) -> None:
        self.ended.get(number, set()).add(side)
        if self.ended.get(number) == {"in", "out"}:
            self.drop(number)

    def drop(self, number: int) -> None:
        writer = self.streams.pop(number, None)
        self.ended.pop(number, None)
        if writer:
            writer.close()
        child = self.programs.pop(number, None)
        if child is not None:
            stop_group(child)

    async def stream(self, message: dict) -> None:
        number = message.get("stream")
        writer = self.streams.get(number) if isinstance(number, int) else None
        if writer is None:
            return
        op = message.get("op")
        try:
            if op == "data":
                writer.write(base64.b64decode(message.get("data", ""), validate=True))
                await writer.drain()
            elif op == "eof":
                if writer.can_write_eof():
                    writer.write_eof()
                self.end(number, "in")
            else:
                self.drop(number)
        except (OSError, ValueError):
            await self.send({"op": "close", "stream": number})
            self.drop(number)

    # --- the loop ---

    async def serve(self, reader: asyncio.StreamReader) -> None:
        while True:
            try:
                line = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError):
                break  # a line longer than any request: the channel is broken
            if not line:
                break
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if "id" not in message and "stream" in message:
                await self.stream(message)  # in order, so a stream's bytes stay in order
            else:
                self.spawn(self.handle(message))  # a request (a spawn names its stream too)

    def shutdown(self) -> None:
        for child in tuple(self.children):
            stop_group(child)
        for number in tuple(self.streams):
            self.drop(number)
        for task in tuple(self.tasks):
            task.cancel()


# Puts the two pipe ends on descriptors 3 and 4 and becomes the program. In Python, not the shell: dash, Debian's
# /bin/sh, takes only one-digit descriptors, and the ends are above 9 on purpose.
ONTO_3_AND_4 = (
    "import os, sys\n"
    "down, up = int(sys.argv[1]), int(sys.argv[2])\n"
    "os.dup2(down, 3)\n"
    "os.dup2(up, 4)\n"
    "os.close(down)\n"
    "os.close(up)\n"
    "os.execvp(sys.argv[3], sys.argv[3:])\n"
)


def _high_pipe() -> tuple[int, int]:
    """A pipe whose two ends are above 9, so moving them to 3 and 4 in a program can't clobber one."""
    ends = os.pipe()
    try:
        return tuple(fcntl.fcntl(end, fcntl.F_DUPFD_CLOEXEC, 10) for end in ends)
    finally:
        for end in ends:
            os.close(end)


def stop_group(child: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="June's workroom runner")
    parser.add_argument("--root", type=Path, default=Path("/work"), help="the work folder")
    parser.add_argument("--proxy-port", type=int, default=3128, help="where the room's proxy listens (0: any free port)")
    args = parser.parse_args(argv)
    args.root.mkdir(parents=True, exist_ok=True)
    os.umask(0o077)
    reader, writer = await stdio()
    runner = Runner(args.root, writer, "127.0.0.1", args.proxy_port)
    server = await asyncio.start_server(runner.accept, "127.0.0.1", args.proxy_port)
    runner.proxy = server.sockets[0].getsockname()[:2]
    await runner.send({"op": "hello", "version": VERSION, "proxy": f"{runner.proxy[0]}:{runner.proxy[1]}", "root": str(runner.root)})
    try:
        await runner.serve(reader)
    finally:
        runner.shutdown()
        server.close()
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    raise SystemExit(asyncio.run(main()))

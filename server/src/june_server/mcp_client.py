"""June as an MCP client: she can use tools from other tool servers.

Each server in ``[[mcp.servers]]`` is either a program June starts (stdio) or one she reaches over https.
Nothing connects at startup. A server is started or reached the first time a message needs the tool list,
and the list is kept for a while. A server that fails is left alone for a minute, so a broken one never
slows every message down.

Tools reach both brains as ``mcp__<server>__<tool>``, at most ``most_tools`` of them. What the tools send
back is untrusted, like a web page: ``State`` frames it as data, and after one in a turn June doesn't
save skills or write files. Which calls need your OK is in the server's settings, and ``State`` asks.

The official ``mcp`` SDK's client does the talking. Its connection has to be entered and left by the
same task, so each server has a small task that owns it, and calls come in from any other task.

With a workroom (``rooms.py``), a program June starts runs in a room of its own, never on the server (unless it is
listed in ``[workroom] tools_on_server``), and a server reached over https goes through the workroom's proxy, so the
gate sees and records where it goes. A server on this machine (``http://`` to loopback) is reached directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit

import httpx2
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from .config import McpServerSettings, McpSettings, PrivateFileError, Settings, mcp_headers
from .workroom import WorkroomError, WorkroomUnavailable

log = logging.getLogger("june.mcp")

PREFIX = "mcp__"
CONNECT_SECONDS = 20.0  # to start a server or reach it
CALL_SECONDS = 60.0  # for one tool call
KEEP_LIST_SECONDS = 600.0  # a tool list is looked at again after this long
LEAVE_ALONE_SECONDS = 60.0  # after a server fails
MOST_RESULT = 20_000  # characters of a result June reads
MOST_DESCRIPTION = 600
MOST_SCHEMA = 10_000  # characters of a tool's input schema
MOST_PAGES = 5
NAME_LENGTH = 64  # what the model APIs take for a tool name


class McpUnavailable(Exception):
    """A server can't be used right now. The message is short and never holds a header, a path or an environment."""


def tool_name(server: str, tool: str, taken: set[str]) -> str:
    """``mcp__<server>__<tool>``: letters, digits, - and _ only, at most 64 characters, and not one already given.

    A tool name that has to change (odd characters, too long, or the same as another) ends in a short tag."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", tool) or "tool"
    name = f"{PREFIX}{server}__{safe}"
    if safe == tool and len(name) <= NAME_LENGTH and name not in taken:
        return name
    tag = hashlib.sha1(f"{server}\0{tool}".encode()).hexdigest()[:6]
    room = NAME_LENGTH - len(PREFIX) - len(server) - 2 - 7
    return f"{PREFIX}{server}__{safe[:room]}_{tag}"


def render(result) -> str:
    """What a tool sent back, as text June can read. Capped, and flagged when the tool said it failed
    (``failed`` says the same as a yes or no)."""
    parts = []
    for block in result.content or []:
        kind = getattr(block, "type", "")
        if kind == "text":
            parts.append(block.text)
        elif kind == "image":
            parts.append("[an image]")
        elif kind == "audio":
            parts.append("[a sound]")
        elif kind == "resource":
            inside = getattr(block, "resource", None)
            parts.append(getattr(inside, "text", None) or f"[a resource: {str(getattr(inside, 'uri', ''))[:80]}]")
        elif kind == "resource_link":
            parts.append(f"[a link: {str(getattr(block, 'uri', ''))[:80]}]")
    text = "\n".join(part for part in parts if part).strip()
    if not text and getattr(result, "structured_content", None):
        text = json.dumps(result.structured_content, ensure_ascii=False)
    text = text or "(nothing came back)"
    if len(text) > MOST_RESULT:
        text = text[:MOST_RESULT] + "\n… (cut: it was longer)"
    return f"The tool said it failed:\n{text}" if getattr(result, "is_error", False) else text


class Link:
    """One tool server: a task that owns its connection, a kept list of its tools, and its calls."""

    def __init__(self, settings: McpServerSettings, base: Settings, auth: httpx2.Auth | None = None, rooms=None) -> None:
        self.settings = settings
        self._base = base
        self._auth = auth  # a sign-in the server asks for (OAuth), next to or instead of headers_file
        self._rooms = rooms  # rooms.Rooms, or None: programs start here and servers are reached directly
        self._lock = asyncio.Lock()
        self._runner: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._client: Client | None = None
        self._tools: list | None = None
        self._listed = 0.0
        self._failed_at = -1e9
        self._why = ""

    # --- the connection ---

    def _transport(self, closing: list):
        server, rooms = self.settings, self._rooms
        if server.command:
            if rooms is not None and rooms.tool_in_room(server.name):
                return rooms.tool_program(server.name, server.command, server.args)
            if rooms is not None and rooms.refusal:
                raise McpUnavailable("its program runs only in the workroom, and there is none here")
            errors = open(os.devnull, "w")  # what the program prints stays out of June's logs
            closing.append(errors.close)
            return stdio_client(StdioServerParameters(command=server.command, args=list(server.args)), errlog=errors)
        if rooms is not None and rooms.on and urlsplit(server.url).scheme == "https":
            return self._through_the_proxy(rooms)
        http = httpx2.AsyncClient(headers=mcp_headers(self._base, server), auth=self._auth, timeout=CALL_SECONDS)
        closing.append(http.aclose)
        return streamable_http_client(server.url, http_client=http)

    @contextlib.asynccontextmanager
    async def _through_the_proxy(self, rooms):
        """A remote server, reached through the workroom's proxy: a gate decision, recorded, like the rooms' own."""
        server = self.settings
        http = httpx2.AsyncClient(
            headers=mcp_headers(self._base, server), auth=self._auth, timeout=CALL_SECONDS, proxy=await rooms.door(server.name)
        )
        try:
            async with streamable_http_client(server.url, http_client=http) as streams:
                yield streams
        finally:
            await http.aclose()

    async def _run(self, ready: asyncio.Future) -> None:
        closing: list = []
        try:
            async with Client(self._transport(closing), read_timeout_seconds=CALL_SECONDS) as client:
                self._client = client
                if not ready.done():
                    ready.set_result(client)
                await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as problem:  # the connection failed, or dropped: the next call starts it again
            if not ready.done():
                ready.set_exception(problem)
        finally:
            self._client = None
            for close in closing:
                result = close()
                if asyncio.iscoroutine(result):
                    try:
                        await result
                    except Exception:  # closing is best effort
                        pass

    async def client(self) -> Client:
        """The connection, made the first time it's needed."""
        async with self._lock:
            if self._client is not None and self._runner is not None and not self._runner.done():
                return self._client
            if time.monotonic() - self._failed_at < LEAVE_ALONE_SECONDS:
                raise McpUnavailable(self._why)
            self._stop = asyncio.Event()
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            self._runner = asyncio.get_running_loop().create_task(self._run(ready), name=f"june-mcp-{self.settings.name}")
            try:
                return await asyncio.wait_for(asyncio.shield(ready), CONNECT_SECONDS)
            except BaseException as problem:
                await self._close()
                if isinstance(problem, asyncio.CancelledError):
                    raise
                self._fail(problem)
                raise McpUnavailable(self._why) from None

    def _fail(self, problem: BaseException) -> None:
        """Remember that this server failed, and say so once in the log (the kind of problem, never what's in it)."""
        if isinstance(problem, (PrivateFileError, McpUnavailable)):
            self._why = str(problem)  # short, plain, and names only the file
        elif isinstance(problem, TimeoutError):
            self._why = "it didn't answer in time"
        elif isinstance(problem, (WorkroomError, WorkroomUnavailable)):
            self._why = "its program couldn't be started in the workroom"
        elif isinstance(problem, (FileNotFoundError, PermissionError)):
            self._why = "its program couldn't be started"
        else:
            self._why = "it couldn't be reached"
        self._failed_at = time.monotonic()
        self._tools = None
        log.warning("MCP server %s: %s (%s)", self.settings.name, self._why, type(problem).__name__)

    async def _close(self) -> None:
        runner, self._runner = self._runner, None
        self._stop.set()
        if runner is not None and not runner.done():
            try:
                await asyncio.wait_for(asyncio.shield(runner), 5.0)
            except BaseException:
                runner.cancel()
                try:
                    await runner
                except BaseException:  # cancelled, or it ended badly: either way it's gone
                    pass

    async def stop(self) -> None:
        async with self._lock:
            await self._close()
            self._tools = None

    # --- tools and calls ---

    async def tools(self) -> list:
        """The server's tools, listed once and kept for a while. Empty when the server can't be used."""
        if self._tools is not None and time.monotonic() - self._listed < KEEP_LIST_SECONDS:
            return self._tools
        try:
            client = await self.client()
            found, cursor = [], None
            for _ in range(MOST_PAGES):
                page = await asyncio.wait_for(client.list_tools(cursor=cursor), CONNECT_SECONDS)
                found += list(page.tools)
                cursor = getattr(page, "next_cursor", None)
                if not cursor:
                    break
        except McpUnavailable:
            return []
        except Exception as problem:
            self._fail(problem)
            await self._close()
            return []
        self._tools, self._listed = found, time.monotonic()
        return found

    async def result(self, tool: str, arguments: dict):
        """What the tool sent back, as the SDK has it. Raises ``McpUnavailable``."""
        client = await self.client()
        try:
            return await asyncio.wait_for(client.call_tool(tool, arguments, read_timeout_seconds=CALL_SECONDS), CALL_SECONDS + 5)
        except Exception as problem:
            self._fail(problem)
            await self._close()
            raise McpUnavailable(self._why) from None

    async def call(self, tool: str, arguments: dict) -> tuple[str, bool]:
        """What the tool sent back as text, and whether it said it failed."""
        result = await self.result(tool, arguments)
        return render(result), bool(getattr(result, "is_error", False))


class McpHub:
    """Every configured tool server, and the tools they offer under June's names."""

    def __init__(self, settings: Settings, rooms=None) -> None:
        self.settings: McpSettings = settings.mcp
        self._links = {server.name: Link(server, settings, rooms=rooms) for server in self.settings.servers}
        self._names: dict[str, tuple[McpServerSettings, str]] = {}
        self._capped = False

    @property
    def enabled(self) -> bool:
        return bool(self._links)

    @staticmethod
    def owns(name: str) -> bool:
        return name.startswith(PREFIX)

    async def definitions(self) -> list[dict]:
        """The tools as June's brains take them (OpenAI-style, converted for Claude by ``ClaudeBrain``),
        at most ``most_tools``. Servers come in config order, each one's tools in its own order."""
        names: dict[str, tuple[McpServerSettings, str]] = {}
        defined: list[dict] = []
        lists = await asyncio.gather(*(link.tools() for link in self._links.values()))
        over = False
        for link, tools in zip(self._links.values(), lists):
            for tool in tools:
                schema = dict(tool.input_schema or {})
                if len(json.dumps(schema)) > MOST_SCHEMA:
                    continue  # too big to be worth the model's room
                if len(defined) >= self.settings.most_tools:
                    over = True
                    continue
                name = tool_name(link.settings.name, tool.name, set(names))
                names[name] = (link.settings, tool.name)
                schema.setdefault("type", "object")
                description = " ".join((tool.description or "").split())[:MOST_DESCRIPTION]
                defined.append(
                    {
                        "type": "function",
                        "function": {
                            "name": name,
                            "description": f"From the {link.settings.name} tool server. {description}".strip(),
                            "parameters": schema,
                        },
                    }
                )
        if over and not self._capped:
            log.warning("MCP: more than %s tools; the rest aren't offered ([mcp] most_tools)", self.settings.most_tools)
        self._capped = over
        self._names = names
        return defined

    def lookup(self, name: str) -> tuple[McpServerSettings, str] | None:
        """The server and the tool's own name for one of June's tool names, or None if it isn't one she was offered."""
        return self._names.get(name)

    def needs_ok(self, name: str) -> bool:
        """Whether a call waits for their OK: by default every one does."""
        found = self._names.get(name)
        if found is None:
            return True
        server, tool = found
        return server.approve != "none" and tool not in server.run_at_once

    async def call_tool(self, server: str, tool: str, arguments: dict) -> tuple[str, bool]:
        """Call one tool on one server, by their own names (what an approval was given for), never by a
        June name that a later look at the tool list may have given to another tool."""
        link = self._links.get(server)
        if link is None:
            raise McpUnavailable("that tool server isn't set up")
        return await link.call(tool, arguments)

    async def call(self, name: str, arguments: dict) -> str:
        found = self._names.get(name)
        if found is None:
            raise McpUnavailable("that tool isn't offered")
        server, tool = found
        return (await self.call_tool(server.name, tool, arguments))[0]

    async def stop(self) -> None:
        await asyncio.gather(*(link.stop() for link in self._links.values()), return_exceptions=True)

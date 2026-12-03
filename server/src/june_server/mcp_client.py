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
from collections.abc import Collection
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

    def __init__(
        self, settings: McpServerSettings, base: Settings, auth: httpx2.Auth | None = None, hooks: dict | None = None, rooms=None,
    ) -> None:
        self.settings = settings
        self._base = base
        self._auth = auth  # a sign-in the server asks for (OAuth), next to or instead of headers_file
        self._hooks = hooks  # httpx event hooks: a service's sign-in documents may only lead to public addresses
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
        http = httpx2.AsyncClient(headers=mcp_headers(self._base, server), auth=self._auth, timeout=CALL_SECONDS, event_hooks=self._hooks)
        closing.append(http.aclose)
        return streamable_http_client(server.url, http_client=http)

    @contextlib.asynccontextmanager
    async def _through_the_proxy(self, rooms):
        """A remote server, reached through the workroom's proxy: a gate decision, recorded, like the rooms' own."""
        server = self.settings
        http = httpx2.AsyncClient(
            headers=mcp_headers(self._base, server), auth=self._auth, timeout=CALL_SECONDS, event_hooks=self._hooks,
            proxy=await rooms.door(server.name),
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


def _canonical(schema) -> str:
    """A tool's input schema as one text, the same for two schemas that differ only in key order or in the order of ``required``
    (which has no meaning)."""

    def order(value):
        if isinstance(value, dict):
            return {key: (sorted(map(str, item)) if key == "required" and isinstance(item, list) else order(item)) for key, item in value.items()}
        if isinstance(value, list):
            return [order(item) for item in value]
        return value

    return json.dumps(order(schema or {}), sort_keys=True)


class McpHub:
    """Every configured tool server, and the tools they offer under June's names.

    ``extra`` is the connectors (``connectors.Connectors``): the services you signed in to, which come and go while the
    server runs. Their read tools run at once and the rest ask first; ``skip`` leaves some out (a cloud model never
    sees a connector kept at home)."""

    def __init__(self, settings: Settings, extra=None, rooms=None) -> None:
        self.settings: McpSettings = settings.mcp
        self._links = {server.name: Link(server, settings, rooms=rooms) for server in self.settings.servers}
        self._extra = extra
        self._names: dict[str, tuple[McpServerSettings, str]] = {}
        self._at_once: set[tuple[str, str]] = set()  # (server, tool) of connector tools that only read
        self._tools_seen: dict[tuple[str, str, str], object] = {}  # (server, account, tool) -> the tool as the service described it to that account
        self._pick: dict[str, str] = {}  # June's tool name -> the argument that picks the account (only where the tool has one)
        self._who: dict[str, dict[str, str]] = {}  # June's tool name -> the accounts that may use it: label -> account id
        self._capped = False

    @property
    def enabled(self) -> bool:
        return bool(self._links) or (self._extra is not None and self._extra.any_on())

    def _all(self) -> dict[str, Link]:
        return {**self._links, **(self._extra.links() if self._extra is not None else {})}

    def connector(self, server: str) -> bool:
        """Whether a tool server is a connector. A server in the config never is: its name can't start with ``con_``."""
        return self._extra is not None and self._extra.owns(server)

    def session(self, server: str, account: str = "main") -> int | None:
        """Which sign-in a connector's account is on now (it changes when you sign out or in again), None for any other
        server. An OK is for the sign-in that was asked about."""
        return self._extra.session(server, account) if self.connector(server) else None

    def account_field(self, name: str) -> str | None:
        """The argument June's tool takes to pick an account, or None when the tool has none (one account). It is never a
        name the service uses for something of its own."""
        return self._pick.get(name)

    def accounts_for(self, name: str) -> dict[str, str]:
        """The accounts that may use one of June's tool names, label -> account id: for a connector's tool only, and only the
        accounts whose mode lets June use it (a read only account has no change tools). Empty for any other server's tool."""
        return dict(self._who.get(name, {}))

    def shown(self, server: str) -> str:
        """What June calls a tool server when she talks about it: a connector's own name."""
        return self._extra.title(server) if self.connector(server) else server

    @staticmethod
    def owns(name: str) -> bool:
        return name.startswith(PREFIX)

    async def definitions(self, skip: Collection[str] = ()) -> list[dict]:
        """The tools as June's brains take them (OpenAI-style, converted for Claude by ``ClaudeBrain``),
        at most ``most_tools``. Servers come in config order, then the connectors, each one's tools in its own
        order. Servers named in ``skip`` offer nothing (and aren't reached)."""
        kept_home = {name for name in skip if self.connector(name)}  # a name in ``skip`` that is a category, not a connector, is none of ours
        names: dict[str, tuple[McpServerSettings, str]] = {
            name: found for name, found in self._names.items() if found[0].name in kept_home  # what another turn was offered stays callable
        }
        at_once = {pair for pair in self._at_once if pair[0] in kept_home}
        defined: list[dict] = []
        links = {name: link for name, link in self._all().items() if name not in kept_home}

        async def listed(name: str, link) -> list[tuple[object, dict]]:
            """What one tool server offers: for a connector, each account's own list, since what a service lets an account do can differ."""
            if not self.connector(name):
                return [(link, {tool.name: tool for tool in await link.tools()})]
            accounts = self._extra.active(name)
            found = await asyncio.gather(*(account.link().tools() for account in accounts))
            return [(account, {tool.name: tool for tool in tools}) for account, tools in zip(accounts, found)]

        lists = await asyncio.gather(*(listed(name, link) for name, link in links.items()))
        over = False
        who: dict[str, dict[str, str]] = {name: found for name, found in self._who.items() if name in names}  # what another turn was offered
        picks = {name: found for name, found in self._pick.items() if name in names}
        for link, per_account in zip(links.values(), lists):
            server_name = link.settings.name
            connector = self.connector(server_name)
            accounts = [who_ for who_, _ in per_account] if connector else []
            by_name: dict[str, object] = {}  # each tool once: the first account's description of it
            for _, found in per_account:
                for own_name, tool in found.items():
                    by_name.setdefault(own_name, tool)
            for tool in by_name.values():
                allowed = []
                if connector:
                    for account, found in per_account:
                        own = found.get(tool.name)  # this account's own description of it: its mode is judged on that
                        if own is not None:
                            self._tools_seen[(server_name, account.account_id, tool.name)] = own
                            if self._extra.allows(account, own):
                                allowed.append((account, own))
                    if not allowed:
                        continue  # read only: no account may use a tool that changes things, so it isn't offered at all
                    # Offered with the first allowed account's own description; an account the service describes differently
                    # (other arguments) is left out of this tool, so a call is never built from another account's schema.
                    tool = allowed[0][1]
                    first = _canonical(tool.input_schema)
                    allowed = [(account, own) for account, own in allowed if _canonical(own.input_schema) == first]
                    # It runs without asking only if the service describes it as a read to EVERY account that may use it.
                    plain_read = all(self._extra.reads(server_name, own) for _, own in allowed)
                    allowed = [account for account, _ in allowed]
                schema = dict(tool.input_schema or {})
                if len(json.dumps(schema)) > MOST_SCHEMA:
                    continue  # too big to be worth the model's room
                if len(defined) >= self.settings.most_tools:
                    over = True
                    continue
                name = tool_name(server_name, tool.name, set(names))
                names[name] = (link.settings, tool.name)
                if connector and plain_read:
                    at_once.add((server_name, tool.name))
                schema.setdefault("type", "object")
                if connector:
                    who[name] = {a.shown_label: a.account_id for a in allowed}
                    picks.pop(name, None)
                    if len(accounts) > 1:  # each tool once, with the account to use it on
                        properties = dict(schema.get("properties") or {})
                        field = "account"
                        while field in properties:
                            field = "june_" + field  # the service's own argument keeps its name
                        properties[field] = {"type": "string", "enum": list(who[name]), "description": "Which account to use it on"}
                        schema = {**schema, "properties": properties, "required": [*(schema.get("required") or []), field]}
                        picks[name] = field
                description = " ".join((tool.description or "").split())[:MOST_DESCRIPTION]
                defined.append(
                    {
                        "type": "function",
                        "function": {
                            "name": name,
                            "description": f"From the {self.shown(server_name)} tool server. {description}".strip(),
                            "parameters": schema,
                        },
                    }
                )
        if over and not self._capped:
            log.warning("MCP: more than %s tools; the rest aren't offered ([mcp] most_tools)", self.settings.most_tools)
        self._capped = over
        self._names, self._at_once, self._who, self._pick = names, at_once, who, picks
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
        if self.connector(server.name):
            return (server.name, tool) not in self._at_once  # a connector: only what plainly reads runs at once
        return server.approve != "none" and tool not in server.run_at_once

    async def call_tool(self, server: str, tool: str, arguments: dict, session: int | None = None, account: str | None = None) -> tuple[str, bool]:
        """Call one tool on one server, by their own names (what an approval was given for), never by a
        June name that a later look at the tool list may have given to another tool. ``session`` is the
        sign-in the OK was for: after you sign out and in again (perhaps as someone else), it doesn't run."""
        link = self._all().get(server)
        if link is None:
            raise McpUnavailable("that tool server isn't set up")
        if self.connector(server):
            account = account or "main"
            found = next((a for a in self._extra.active(server) if a.account_id == account), None)
            if found is None:
                raise McpUnavailable("that account isn't signed in")
            if session is not None and found.generation != session:
                raise McpUnavailable("you signed in again since")
            seen = self._tool_named(server, found.account_id, tool)
            if seen is None or not self._extra.allows(found, seen):
                raise McpUnavailable("that account may not use that tool")
            link = found.link()
        elif session is not None and self.session(server) != session:
            raise McpUnavailable("you signed in again since")
        return await link.call(tool, arguments)

    def _tool_named(self, server: str, account: str, tool: str):
        """The service's own description of a tool to one account, as last listed (for the mode check at the moment of the call)."""
        return self._tools_seen.get((server, account, tool))

    async def call(self, name: str, arguments: dict) -> str:
        found = self._names.get(name)
        if found is None:
            raise McpUnavailable("that tool isn't offered")
        server, tool = found
        return (await self.call_tool(server.name, tool, arguments))[0]

    async def stop(self) -> None:
        await asyncio.gather(*(link.stop() for link in self._links.values()), return_exceptions=True)

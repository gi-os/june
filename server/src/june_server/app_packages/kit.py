"""``june app``: the developer kit for app packages.

    june app new <dir> [--view] [--tools] [--background]   a new package from a template, with sample data
    june app check <dir> [--catalog] [--no-run]            everything an install checks, and a run on the samples
    june app run <dir> [view|background|tool NAME] [--catalog] [--args JSON] [--action ID --values JSON]
    june app install <dir>                                  hand it to the running June: approve it on the phone
    june app logs <install id> [--part P]                   each run and call, never shown to a model
    june app import-truffle <truffile.yaml or folder> [--out DIR]
    june app catalog                                        what the catalog holds, and whether its signature checks

``run`` and ``check`` give the part a fake June: the data kinds from ``sample/data.json``, ``state`` and ``cache`` from
``sample/state.json`` and ``sample/cache.json``, the settings from ``sample/settings.json`` (a required one must be
there), accounts that hold only stand-ins, and the real app proxy, which plays answers recorded in
``sample/http.jsonl`` (one ``{"host", "method", "path", "status", "body"}`` per line) and enforces the real rules: hosts, methods by part and call, ``requests``, budgets and stand-in swaps. It runs in the workroom
when this machine has one, else as a plain program, with a line saying so.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import ssl
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from ..errors import ApiError
from ..redact import contains_secret
from .manifest import ManifestError, card, classify, read, reads_by_name
from .truffle import TruffleError, import_truffle

GUIDE = Path(__file__).with_name("guide.md")  # written into a new package as AGENTS.md, for a coding agent
NOT_FENCED = "Not fenced: there is no workroom here, so this runs as a plain program on this machine. Use sample data only."
NOT_RUN = "Not run: there is no workroom here. Pass --run-here to run it as a plain program on this machine, only for code you trust."
_ADDRESS = re.compile(r"""https?://([A-Za-z0-9.-]+)""")


# --- templates ---------------------------------------------------------------------------------------

VIEW = '''"""The page: reads the request on standard input, prints blocks (contract 0.9) as one JSON object."""

import json
import sys

request = json.load(sys.stdin)
state = request.get("state") or {}
state["opened"] = state.get("opened", 0) + 1
blocks = [
    {"type": "heading", "text": "NAME"},
    {"type": "text", "text": f"Opened {state['opened']} times"},
]
print(json.dumps({"blocks": blocks, "state": state, "summary": "Ready"}))
'''

BACKGROUND = '''"""Runs on its schedule with no hands: it can only hand June notes, each resting on items from this run."""

import json
import sys

request = json.load(sys.stdin)
cache = request.get("cache") or {}
items = [{"id": "thing:1", "title": "An example", "fields": {"when": "2026-12-04"}}]
notes = [{"key": "example-1", "text": "An example is due 2026-12-04.", "priority": "low", "about": ["thing:1"]}]
print(json.dumps({"notes": notes, "items": items, "cache": cache}))
'''

TOOLS = """\"\"\"Tools June may call: a small MCP server over standard input and output, with the standard library only.

The workroom has Python and its standard library and nothing else, so this needs no package. Each line on standard
input is one JSON-RPC message, and each answer is one line on standard output. To add a tool, write a function, put
it in TOOLS with what its arguments look like (a JSON schema), and list it in app.toml's [[tools.tool]].
\"\"\"

import json
import sys


def say_hello(name: str) -> str:
    \"\"\"Say hello to someone by name.\"\"\"
    return f"Hello, {name}"


TOOLS = {
    "say_hello": (say_hello, {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}),
}


def answer(message: dict) -> dict | None:
    \"\"\"The reply to one message, or None for a notification (it has no id).\"\"\"
    if "id" not in message:
        return None
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "NAME", "version": "0.1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [
            {"name": name, "description": (function.__doc__ or "").strip(), "inputSchema": schema}
            for name, (function, schema) in TOOLS.items()
        ]}
    elif method == "tools/call" and params.get("name") in TOOLS:
        function, _ = TOOLS[params["name"]]
        try:
            text, failed = str(function(**(params.get("arguments") or {}))), False
        except Exception as problem:  # the tool failed: say so, and keep serving
            text, failed = f"{type(problem).__name__}: {problem}", True
        result = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:
        return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": f"No such method or tool: {method}"}}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def main() -> None:
    for line in sys.stdin:
        if line.strip():
            reply = answer(json.loads(line))
            if reply is not None:
                print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
"""


def manifest_for(app_id: str, name: str, *, view: bool, tools: bool, background: bool) -> str:
    lines = [
        "format = 1", "", "[app]", f'id = "{app_id}"', f'name = "{name}"', 'version = "0.1.0"', 'publisher = "You"',
        'does = "Say in one line what it does"', 'pebble = "clay"', "",
    ]  # fmt: skip
    if view:
        lines += ["[view]", 'file = "view.py"', ""]
    if tools:
        lines += ["[tools]", 'run = "tools/server.py"', "", "[[tools.tool]]", 'name = "say_hello"', 'class = "read"', ""]
    if background:
        lines += ["[background]", 'file = "background.py"', 'every = "6h"', ""]
    return "\n".join(lines)


def new(folder: Path, *, view: bool, tools: bool, background: bool) -> list[str]:
    """Write a new package that passes ``check``. Returns the files written."""
    if folder.exists() and any(folder.iterdir()):
        raise SystemExit(f"june app new: {folder} isn't empty")
    if not (view or tools or background):
        view = True
    name = re.sub(r"[^A-Za-z0-9 ]", " ", folder.name).strip().title()[:40] or "My App"
    app_id = "you." + (re.sub(r"[^a-z0-9_-]", "", folder.name.lower()) or "app")[:40]
    files = {"app.toml": manifest_for(app_id, name, view=view, tools=tools, background=background)}
    if view:
        files["view.py"] = VIEW.replace("NAME", name)
    if tools:
        files["tools/server.py"] = TOOLS.replace("NAME", name)
    if background:
        files["background.py"] = BACKGROUND
    files["sample/state.json"] = "{}\n"
    files["sample/cache.json"] = "{}\n"
    files["sample/data.json"] = "{}\n"
    files["sample/http.jsonl"] = ""
    if GUIDE.is_file():
        files["AGENTS.md"] = GUIDE.read_text(encoding="utf-8")  # for a coding agent; left out of the digest
    for path, text in files.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return sorted(files)


# --- the fake June: a dry run in a room ---------------------------------------------------------------


class Recorded:
    """The hosts, played from ``sample/http.jsonl`` over real TLS, with a certificate from the run's own authority."""

    def __init__(self, lines: list[dict], context_for: Callable[[str], ssl.SSLContext]) -> None:
        self.lines = lines
        self.context_for = context_for
        self.seen: list[tuple[str, str, str, int]] = []

    async def connect(self, host: str, port: int):
        async def serve(reader, writer):
            server.close()
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                request = head.decode("latin-1").split("\r\n")
                method, address, _ = request[0].split(" ")
                path = address.split("?")[0]
                size = next((int(line.split(":", 1)[1]) for line in request[1:] if line.lower().startswith("content-length:")), 0)
                await reader.readexactly(size)
                found = next((line for line in self.lines if line.get("host") == host and line.get("method", "GET") == method and line.get("path") == path), None)
                status = int(found.get("status", 200)) if found else 404
                body = (json.dumps(found["body"]) if not isinstance(found.get("body"), str) else found["body"]).encode() if found else b"not in sample/http.jsonl"
                self.seen.append((host, method, path, status))
                writer.write(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n%s" % (status, len(body), body))
                await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=self.context_for(host))
        return await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])


def _sample(folder: Path, name: str, default):
    path = folder / "sample" / name
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default
    except ValueError:
        raise SystemExit(f"june app: sample/{name} isn't JSON") from None


def _backend():
    from ..rooms import mode_of
    from ..workroom import Fake, WorkroomUnavailable, pick_backend

    class _Settings:  # mode_of reads only the switch
        class workroom:  # noqa: N801
            use = "auto"

    if mode_of(_Settings) != "never":
        try:
            return pick_backend(sealed=True), True
        except WorkroomUnavailable:
            pass
    return Fake(Path(tempfile.mkdtemp(prefix="june-app-room-"))), False


def _workroom_here() -> bool:
    """Whether this machine has a workroom to test a package in (``_backend``): not with the switch off, or no back end."""
    backend, fenced = _backend()
    root = getattr(backend, "root", None)
    if not fenced and root:
        shutil.rmtree(root, ignore_errors=True)  # the stand-in's scratch folder
    return fenced


async def dry_run(folder: Path, part: str, *, tool: str = "", arguments: dict | None = None, action: str | None = None,
                  values: dict | None = None, say: Callable[[str], None] = print, backend=None, now=None, catalog: bool = False,
                  here: bool = False) -> dict:  # fmt: skip
    """Run one part of the package in ``folder`` against its samples, with the real app proxy. Returns
    ``{"out": ..., "requests": [...]}``; raises SystemExit with what went wrong."""
    from .. import gate as hands
    from ..gate import Gate
    from ..proposals import Proposals
    from ..sentinel import Sentinel
    from .packages import Packages
    from .proxy import new_stand_in
    from .runtime import RunFailed
    from .store import AccountRecord, Record

    try:
        package = read(folder, trusted=catalog, catalog=catalog)
    except ManifestError as problem:
        raise SystemExit("june app: " + "; ".join(problem.problems)) from None
    m = package.manifest
    # Every sample is read and checked before anything is made on disk, so a bad one leaves nothing behind.
    data = _sample(folder, "data.json", {})
    recorded_lines = []
    if (folder / "sample" / "http.jsonl").is_file():
        for line in (folder / "sample" / "http.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    recorded_lines.append(json.loads(line))
                except ValueError:
                    raise SystemExit("june app: sample/http.jsonl has a line that isn't JSON") from None
    # The settings an owner would set, from sample/settings.json, checked as PATCH /apps/{id} checks them. A required
    # one that is still missing is said before anything runs: an installed app with it unset doesn't run either.
    try:
        settings = Packages._settings(m, _sample(folder, "settings.json", {}))
    except ApiError as problem:
        raise SystemExit(f"june app: sample/settings.json: {problem.message}") from None
    missing = [s.id for s in m.settings if s.required and not settings.get(s.id, "").strip()]
    if missing and part in ("view", "background"):
        raise SystemExit(f"june app: put a value for {', '.join(missing)} in sample/settings.json (a required setting)")
    fenced = backend is None or getattr(backend, "name", "") != "fake"
    made = None  # a fallback back end's folder, made here and removed at the end
    if backend is None:
        backend, fenced = _backend()
        made = getattr(backend, "root", None) if not fenced else None
    if not fenced:
        if not here:
            if made is not None:
                shutil.rmtree(made, ignore_errors=True)
            raise SystemExit(f"june app: {NOT_RUN}")
        say(NOT_FENCED)
    scratch = Path(tempfile.mkdtemp(prefix="june-app-run-"))
    sentinel = Sentinel(scratch / "data")
    gate = Gate(sentinel)
    packages = Packages(
        gate, Proposals(0, None, None), root=scratch / "packages", backend=backend, python="python3" if fenced else sys.executable,
        data_for=lambda kinds: {kind: data.get(kind, {}) for kind in kinds}, **({"now": now} if now else {}),
    )  # fmt: skip
    site = Recorded(recorded_lines, packages.runtime.ca.context_for)
    runtime = packages.runtime
    runtime._connect, runtime._upstream = site.connect, ssl.create_default_context(cadata=runtime.ca.pem().decode())
    now = "2026-12-02T07:00:00+00:00"
    record = Record(
        install_id="app_00000000", package_id=m.id, name=m.name, version=m.version, digest=package.digest, origin="catalog" if catalog else "outside",
        installed_at=now, updated_at=now, hosts=[host.host for host in m.hosts], settings=settings,
        accounts=[AccountRecord(f"{a.id}-1", a.id, "Sample", mode="ask", status="on", stand_in=new_stand_in()) for a in m.accounts],
    )  # fmt: skip
    try:
        packages.store.install(package, record)
        for account in record.accounts:
            packages.store.put_key(record.install_id, account.id, "sample-token-not-real")
            packages.store.save_cache(record.install_id, account.id, _sample(folder, "cache.json", {}))
        if not m.accounts:
            packages.store.save_cache(record.install_id, "", _sample(folder, "cache.json", {}))
        packages.store.save_state(record.install_id, _sample(folder, "state.json", {}))
        if part == "view":
            out = {"blocks": await packages.look(record.install_id, action, values)}
            if packages.store.get(record.install_id).problem:
                raise SystemExit("june app: the view failed. See the errors with june app run's log above.")
        elif part == "background":
            runs = await packages.background(record.install_id, "refresh")
            if not runs:
                raise SystemExit("june app: the background part didn't run to the end.")
            out = {"runs": runs}
        elif part == "tools":  # start the tools program and list its tools, as an install does first
            out = {"tools": sorted(t.name for t in await runtime.list_tools(record, m))}
        elif part == "tool":
            listed = {t.name: t for t in await runtime.list_tools(record, m)}
            if tool not in listed:
                raise SystemExit(f"june app: its tools program has no {tool}")
            spec = m.tool(tool)
            if spec is None:
                raise SystemExit(f"june app: {tool} isn't in app.toml's [[tools.tool]]")
            decision = await gate.check("app.read", f"{record.install_id}/{tool}", count=False)
            sent, failed = await gate.do(decision, hands.app_call(runtime, record, m, record.accounts[0].id if record.accounts else "", spec, arguments or {}))
            out = {"result": sent, "failed": failed}
        else:
            raise SystemExit(f"june app: {part} isn't a part (view, background, tools or tool NAME)")
        out["requests"] = [list(seen) for seen in site.seen]
        log_file = packages.store.folder(record.install_id) / "runs.jsonl"
        out["log"] = [json.loads(line) for line in log_file.read_text().splitlines()] if log_file.is_file() else []
        return out
    except RunFailed as problem:  # the maker's own check: what their program said is theirs to see
        raise SystemExit(f"june app: {problem}" + (f": {problem.said}" if problem.said else "")) from None
    finally:
        await runtime.stop()
        shutil.rmtree(scratch, ignore_errors=True)
        if made is not None:
            shutil.rmtree(made, ignore_errors=True)


# --- check ---------------------------------------------------------------------------------------------


def check(folder: Path, *, catalog: bool = False, run: bool = True, here: bool = False, say: Callable[[str], None] = print) -> int:
    """Everything an install checks, short of installing. 0 only when clean."""
    problems: list[str] = []
    try:
        package = read(folder, trusted=catalog, catalog=catalog)
    except ManifestError as error:
        for problem in error.problems:
            say(f"✗ {problem}")
        return 1
    m = package.manifest
    listed = {host.host for host in m.hosts}
    for file in package.files:
        if not file.text:
            continue
        text = (folder / file.path).read_text(encoding="utf-8", errors="replace")
        if kinds := contains_secret(text):
            problems.append(f"{file.path} holds what looks like a secret ({', '.join(kinds)}). Never put secrets in a package")
        if file.path.endswith(".py") and not file.path.startswith("sample/"):
            for host in sorted({h.lower().rstrip(".") for h in _ADDRESS.findall(text)} - listed):
                problems.append(f"{file.path} names {host}, which isn't one of its hosts")
    for tool in m.tools:
        if tool.klass == "read" and not reads_by_name(tool.name):
            problems.append(f"{tool.name} says it reads, but its name says it changes things: June treats it as a change")
        if classify(tool, tool.name) == "send" and not tool.sends_as_you:
            problems.append(f"{tool.name} sounds like it sends in their name: set sends_as_you = true")
    unrun = False
    if run:
        wanted = [p for p in ("view", "background") if p in m.parts]
        if (wanted or m.tools_run) and not here and not _workroom_here():
            # Not a problem with the package: this machine has nowhere to run it fenced. Said first, with what to do.
            say("No workroom on this machine, so the sample run was skipped. To run it as a plain program here, add --run-here (only for code you trust).")
            wanted, unrun = [], True
        for part in wanted:
            try:
                out = asyncio.run(dry_run(folder, part, say=say, catalog=catalog, here=here))
                say(f"✓ {part} ran on the samples")
                bad = [line for line in out.get("requests", []) if line[3] >= 400]
                for host, method, path, status in bad:
                    problems.append(f"the {part} asked {method} {host}{path} and got {status}")
            except SystemExit as stopped:
                problems.append(f"the {part} didn't run on the samples: {str(stopped.code).removeprefix('june app: ')}")
        if m.tools_run and not unrun:  # an install starts the tools program and lists its tools first: so does the check
            try:
                listed = asyncio.run(dry_run(folder, "tools", say=say, catalog=catalog, here=here))["tools"]
                say(f"✓ tools started and listed {', '.join(listed) or 'none'}")
                if missing := [tool.name for tool in m.tools if tool.name not in listed]:
                    problems.append(f"its tools program doesn't have {', '.join(missing)}, which app.toml lists")
            except SystemExit as stopped:
                problems.append(f"the tools didn't start: {str(stopped.code).removeprefix('june app: ')}")
    for problem in problems:
        say(f"✗ {problem}")
    say("")
    say(card(package, "catalog" if catalog else "outside"))
    if problems:
        say(f"{len(problems)} to fix.")
        return 1
    say(f"Clean{', but not run here' if unrun else ''}. Digest {package.digest}")
    return 0


# --- install, logs, catalog ----------------------------------------------------------------------------


def _data_folder(args) -> Path:
    from ..control import _view
    from ..devices import data_folder

    if args.data_dir is not None:
        return data_folder(None, args.data_dir)
    view = _view(args.config)
    return data_folder(view) if view is not None else Path.cwd() / "data"


WAIT_FOR_JUNE = 12.0  # seconds the command waits to hear what the running server made of a package (it looks every 5)


def _answer(inbox: Path, name: str, wait: float) -> str | None:
    """What the running June made of a package left in her inbox: ``""`` when she took it (the install card is made), her
    words when she refused it, None when she hasn't looked yet."""
    deadline = time.monotonic() + wait
    while True:
        if not (inbox / name).exists():  # she moved it, so what she did with it is on disk: aside, or gone
            refused = inbox / ".refused" / name / "refused.txt"
            if refused.is_file():
                return " ".join(refused.read_text(encoding="utf-8", errors="replace").split()) or "June couldn't install it"
            return ""
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.25)


def install(folder: Path, data: Path, say: Callable[[str], None] = print, wait: float = 0.0) -> int:
    """Hand the package to the running June. She makes the install card; you approve it on the phone. With ``wait``, the
    command waits that long to hear what she made of it, and says so plainly when she can't install it (no workroom here,
    say): 1 then, and nothing to approve."""
    try:
        package = read(folder)
    except ManifestError as error:
        for problem in error.problems:
            say(f"✗ {problem}")
        return 1
    import secrets

    inbox = data / "packages" / ".inbox"
    handed = inbox / f".{package.manifest.id}-{secrets.token_hex(4)}"
    shutil.copytree(folder, handed / "package", ignore=shutil.ignore_patterns(".git", "__pycache__"))
    name = handed.name.lstrip(".")
    handed.rename(inbox / name)  # in one step, so June never reads half of it
    say(f"Sent {package.manifest.name} {package.manifest.version} to June ({package.digest[:19]}).")
    answer = _answer(inbox, name, wait)
    if answer is None:
        say("June hasn't picked it up yet. Is the server running? She makes the install card as soon as she does.")
    elif answer:
        say(f"{answer.rstrip('.')}. It was not installed.")
        return 1
    else:
        say("Approve it on your phone.")
    return 0


def logs(install_id: str, data: Path, part: str = "", say: Callable[[str], None] = print) -> int:
    path = data / "packages" / install_id / "runs.jsonl"
    if not re.fullmatch(r"(app|con)_[a-z0-9]{1,20}", install_id) or not path.is_file():
        say(f"june app: no runs for {install_id}")
        return 1
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if part and entry.get("part") != part:
            continue
        say(f"{entry['at']}  {entry['part']:<10} {entry.get('call') or entry.get('reason', '')}  exit {entry.get('exit')}  {entry.get('seconds')} s  {entry.get('output')} bytes")
        for host, method, path_, status, size in entry.get("requests", []):
            say(f"    {method} {host}{path_} {status} {size} bytes")
        if entry.get("errors"):
            say("    " + entry["errors"].strip().replace("\n", "\n    "))
    return 0


def show_catalog(data: Path, say: Callable[[str], None] = print) -> int:
    from .catalog import CHECKOUT, Catalog

    catalog = Catalog(CHECKOUT if CHECKOUT.is_dir() else None, data / "packages" / ".catalog-serial")
    index = catalog.load()
    if index.problem:
        say(f"The catalog counts as empty: {index.problem}.")
        return 1
    say(f"Catalog serial {index.serial}")
    for package_id in sorted({entry.id for entry in index.entries}):
        entry = index.latest(package_id)
        if entry is not None:
            say(f"  {entry.id} {entry.version}, reviewed {entry.reviewed}")
    return 0


# --- the command line ----------------------------------------------------------------------------------


def run(argv: list[str], say: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(prog="june app", description="Make, check, run and install June app packages.")
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, if it is not where the settings say")
    commands = parser.add_subparsers(dest="command", required=True)
    made = commands.add_parser("new", help="a new package from a template")
    made.add_argument("folder", type=Path)
    for flag in ("view", "tools", "background"):
        made.add_argument(f"--{flag}", action="store_true")
    checked = commands.add_parser("check", help="everything an install checks")
    checked.add_argument("folder", type=Path)
    checked.add_argument("--catalog", action="store_true", help="check it as a catalog app")
    checked.add_argument("--no-run", action="store_true", help="don't run it on the samples")
    checked.add_argument("--run-here", action="store_true", help="with no workroom, run it as a plain program here (only code you trust)")
    ran = commands.add_parser("run", help="run one part on the samples")
    ran.add_argument("folder", type=Path)
    ran.add_argument("part", nargs="?", default="view", choices=("view", "background", "tools", "tool"))
    ran.add_argument("tool", nargs="?", default="")
    ran.add_argument("--args", default="{}", help="the tool's arguments, as JSON")
    ran.add_argument("--action", default=None)
    ran.add_argument("--values", default="{}")
    ran.add_argument("--catalog", action="store_true", help="run it as a catalog app (the bundled examples are)")
    ran.add_argument("--run-here", action="store_true", help="with no workroom, run it as a plain program here (only code you trust)")
    handed = commands.add_parser("install", help="hand it to the running June")
    handed.add_argument("folder", type=Path)
    logged = commands.add_parser("logs", help="each run and call")
    logged.add_argument("install_id")
    logged.add_argument("--part", default="")
    imported = commands.add_parser("import-truffle", help="a Truffle remote connector as a June package")
    imported.add_argument("source", type=Path)
    imported.add_argument("--out", type=Path, default=None)
    commands.add_parser("catalog", help="what the catalog holds")
    args = parser.parse_args(argv)

    if args.command == "new":
        written = new(args.folder, view=args.view, tools=args.tools, background=args.background)
        say(f"Made {args.folder}: {', '.join(written)}. Next: june app check {args.folder}")
        return 0
    if args.command == "check":
        return check(args.folder, catalog=args.catalog, run=not args.no_run, here=args.run_here, say=say)
    if args.command == "run":
        try:
            arguments, values = json.loads(args.args), json.loads(args.values)
        except ValueError:
            say("june app run: --args and --values are JSON")
            return 2
        if args.part == "tool" and not args.tool:
            say("june app run: say which tool: june app run <dir> tool NAME")
            return 2
        try:
            out = asyncio.run(dry_run(args.folder, args.part, tool=args.tool, arguments=arguments, action=args.action, values=values, say=say,
                                      here=args.run_here, catalog=args.catalog))  # fmt: skip
        except SystemExit as stopped:
            say(str(stopped.code))
            return 1
        say(json.dumps({key: value for key, value in out.items() if key != "log"}, indent=2, ensure_ascii=False))
        return 0
    if args.command == "install":
        return install(args.folder, _data_folder(args), say, wait=WAIT_FOR_JUNE)
    if args.command == "logs":
        return logs(args.install_id, _data_folder(args), args.part, say)
    if args.command == "catalog":
        return show_catalog(_data_folder(args), say)
    if args.command == "import-truffle":
        try:
            done = import_truffle(args.source)
        except TruffleError as problem:
            say(f"june app import-truffle: {problem}")
            return 1
        out = args.out or Path(done.package_id.replace(".", "-"))
        if out.exists() and any(out.iterdir()):
            say(f"june app import-truffle: {out} isn't empty")
            return 1
        done.write(out)
        say(f"Made {out}/app.toml ({done.package_id} 0.1.0, publisher \"Imported from Truffle\").")
        say("Truffle doesn't split read scopes from write scopes, so its token can write even when the account is read only.")
        if done.dropped:
            say("Dropped, since June doesn't use them or does them her own way:")
            for name in done.dropped:
                say(f"  {name}")
        say(f"Next: june app check {out}, then june app install {out}")
        return 0
    return 2

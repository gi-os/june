"""``june selftest``: check that June can do her job, not only that she is up.

Five checks, in order (docs/self-repair.md, point 2):

  Config  the settings read the way the server reads them
  Server  /healthz answers at the local address, waiting up to --wait seconds for one that is starting
  State   the JSON state files at the top of the data folder parse (read only, and never shows what is in them)
  Model   the model June uses answers one short request
  Turn    one full chat turn on a throwaway copy of June: a tool that runs at once, an approval card,
          the answer, the command run, and June carrying on after it

The turn runs a separate copy of June in a temporary folder, with built-in settings and a scripted model
on 127.0.0.1, so it is the same every time, touches none of your data and sends nothing anywhere. The model
check sends one word to your own model.

Exit status: 0 everything works. 1 June herself is broken: going back to the last good version may help.
2 something June needs is down, such as the model server: going back won't help. The updater runs it after
a restart and goes back only on 1.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import secrets
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import CONTRACT_VERSION, __version__
from .checks import claude_answers, healthy
from .config import (
    CheckinSettings,
    ClaudeSettings,
    GpuSettings,
    KeyFileError,
    ServerSettings,
    Settings,
    WorkerSettings,
    claude_key,
    load_settings,
)
from .brain_watch import SLOW_SWITCH, SWITCH_FIX, switch_note
from .home import View, load_view, resolve_config
from .probe import models_at
from .sentinel import Sentinel

OK, BROKEN, OUTSIDE = 0, 1, 2
POLICY_FILE, PAUSE_FILE = "sentinel.json", "paused.json"  # the gate's own files, as sentinel.py names them

MODEL_SECONDS = 150.0  # a model server that has to load the model first can take a minute or more
TURN_SECONDS = 60.0  # the whole turn, start to finish
CARRY_ON_SECONDS = 30.0  # from the command finishing to June's next message
MOST_STATE_BYTES = 50_000_000  # a state file bigger than this is named, not read

# What the scripted turn asks for, and what June says when she carries on after the approval.
ASK = "This is June's self-test. Look in your workspace, then ask to make a file there."
COMMAND = "touch selftest-ok"
MADE = "selftest-ok"
SEEN = "selftest-was-here"  # put in the throwaway workspace first: the listing must show it
CARRIED_ON = "Self-test: I carried on after the approval"  # June's style pass may change the end of a reply
SCRIPT_MODEL = "selftest-model"


@dataclass
class Line:
    what: str
    state: str  # "ok", "fail" (June herself), "down" (something she needs), "stuck" (her policy file stops her), "warn" (worth a look, not counted) or "skip"
    text: str


def ok(what: str, text: str) -> Line:
    return Line(what, "ok", text)


def fail(what: str, text: str) -> Line:
    return Line(what, "fail", text)


def down(what: str, text: str) -> Line:
    return Line(what, "down", text)


def skip(what: str, text: str) -> Line:
    return Line(what, "skip", text)


def stuck(what: str, text: str) -> Line:
    return Line(what, "stuck", text)


def warn(what: str, text: str) -> Line:
    return Line(what, "warn", text)


def _complete(base_url: str, model: str, timeout: float) -> str:
    """One short chat request to an OpenAI-compatible server. Empty if it answered, else what went wrong."""
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Say ok."}], "max_tokens": 8, "stream": False})
    request = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions", data=body.encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            answer = json.load(response)
        if not isinstance(answer.get("choices"), list) or not answer["choices"]:
            return "an answer with no choices"
        return ""
    except urllib.error.HTTPError as problem:
        return f"HTTP {problem.code}"
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return f"no answer in {timeout:.0f} s"
    except (ValueError, AttributeError, TypeError):
        return "an answer that isn't JSON"


@dataclass
class Probe:
    """What the self-test uses from outside itself. Tests replace these."""

    say: Callable[[str], None] = lambda text="": print(text, flush=True)
    healthy: Callable[[str, float], bool] = healthy
    models_at: Callable[[str, float], list[str] | None] = models_at
    complete: Callable[[str, str, float], str] = _complete
    claude_answers: Callable = claude_answers
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.monotonic
    turn_seconds: float = TURN_SECONDS
    carry_on_seconds: float = CARRY_ON_SECONDS
    # The Turn check, so a test of the other checks need not run a whole turn. None is the real one.
    turn: Callable[[Probe], Line] | None = None
    # Called with each step of the turn as it passes, so a test can see how far it got.
    progress: Callable[[str], None] = field(default=lambda step: None)


# --- the checks -------------------------------------------------------------------------------------


def server(view: View, wait: float, probe: Probe) -> Line:
    address = view.local_address
    deadline = probe.now() + wait
    while True:
        if probe.healthy(address, 2.0):
            return ok("Server", f"answers at {address}")
        if probe.now() >= deadline:
            waited = f" after {wait:.0f} s" if wait else ""
            return fail("Server", f"does not answer at {address}{waited}")
        probe.sleep(1.0)


def state(folder: Path) -> Line:
    """Every JSON file at the top of the data folder parses. Names only, never contents; ``secrets/`` is never opened."""
    if not folder.is_dir():
        return fail("State", f"no data folder at {folder}")
    bad, skipped, notes, read = [], [], [], 0
    for path in sorted(folder.iterdir()):
        if path.name.startswith(".") or not path.is_file() or path.suffix not in (".json", ".jsonl") or path.name == POLICY_FILE:
            continue  # the policy file has a line of its own
        try:
            if path.stat().st_size > MOST_STATE_BYTES:
                skipped.append(path.name)
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            bad.append(path.name)
            continue
        read += 1
        if path.suffix == ".json":
            try:
                json.loads(text)
            except ValueError:
                bad.append(path.name)
            continue
        # A log: the server skips a line it can't read, so a bad one is a note, not a failure.
        lines = [line for line in text.splitlines() if line.strip()]
        unreadable = 0
        for line in lines:
            try:
                json.loads(line)
            except ValueError:
                unreadable += 1
        if unreadable:
            notes.append(f"{path.name} has {unreadable} line{'' if unreadable == 1 else 's'} it skips")
    if bad:
        return fail("State", f"can't read {', '.join(bad)} in {folder}")
    said = f"{read} file{'' if read == 1 else 's'} read in {folder}"
    extra = notes + ([f"{', '.join(skipped)} too big to check"] if skipped else [])
    return ok("State", said + (f" ({'; '.join(extra)})" if extra else ""))


def policy(folder: Path) -> Line:
    """June's policy file, read the way the gate reads it (``Sentinel._parse_policy``). One it can't read stops her
    entirely, reading included: up and answering, but unable to do anything. That is no model problem, and going
    back to an older version doesn't fix a file, so it has its own state and its own exit sentence."""
    path = folder / POLICY_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("not an object")
        parsed = Sentinel._parse_policy(raw)
    except FileNotFoundError:
        found, paused = "no policy file, so the defaults", None
    except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError) as problem:
        return stuck("Policy", f"{POLICY_FILE} isn't valid ({str(problem)[:160]}), so June does nothing, reading included, until it's fixed")
    else:
        found, paused = f"{POLICY_FILE} reads", parsed.paused
    if paused is not None or (folder / PAUSE_FILE).exists():  # as the Sentinel: "paused": {} is a pause with no reason
        return warn("Policy", f"{found}. June is paused: reading works, nothing else")
    return ok("Policy", found)


def model(view: View, settings: Settings, probe: Probe) -> Line:
    if settings.brain.provider == "claude":  # as the server reads it ("Claude" counts), not the wizard's guess
        try:
            key = claude_key(settings)
        except KeyFileError as problem:  # its words name the file, never its path or what is in it
            return fail("Model", str(problem))
        if not key:
            return fail("Model", "Claude has no API key")
        chat = settings.claude.default_model  # the model that answers chat (State.brain), not the one for calls
        verdict = probe.claude_answers(key, chat)
        if verdict.ok:
            return ok("Model", f"Claude answers ({chat})")
        return down("Model", f"Claude did not answer: {verdict.kind}")
    url, name = settings.gpu.base_url, settings.gpu.main_model
    if not url:
        return fail("Model", "no model server is set up ([machines.gpu] base_url)")
    served = probe.models_at(url, 10.0)
    if served is None:
        return down("Model", f"the model server at {url} does not answer")
    if name not in served:
        return down("Model", f"{name} is not loaded on the model server at {url}")
    started = probe.now()
    problem = probe.complete(url, name, MODEL_SECONDS)
    if problem:
        return down("Model", f"{name} did not answer: {problem}")
    took = probe.now() - started
    slow = ", slow: the model server was probably loading it" if took >= SLOW_SWITCH else ""
    return ok("Model", f"{name} answers at {url} ({took:.1f} s{slow})")


def model_switch(view: View, settings: Settings) -> Line | None:
    """What the running server saw: a slow first answer each time the model server switches models."""
    note = switch_note(view.data_dir) if settings.brain.provider == "local" else None
    return warn("Models", f"{note}. Fix: {SWITCH_FIX}") if note else None


# --- the turn -----------------------------------------------------------------------------------------


class ScriptedModel:
    """A model on 127.0.0.1 that always takes the same turn, so the turn tests June and not the model.

    Before the approval, a request that offers tools gets the next step by how many tool results it holds:
    none, list the workspace; one, ask to run ``COMMAND`` if the listing showed ``SEEN``; more, say the card is up. Once the self-test has
    approved, every request gets ``CARRIED_ON``. Anything else (a title, a summary) gets "ok".
    """

    def __init__(self) -> None:
        self.approved = False
        self.listed = False  # the first tool result showed SEEN
        self.requests = 0
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 (the name http.server wants)
                self._json({"data": [{"id": SCRIPT_MODEL, "object": "model"}]})

            def do_POST(self):  # noqa: N802
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                except ValueError:
                    body = {}
                model.requests += 1
                reply = model.reply(body)
                if body.get("stream"):
                    self._stream(reply)
                else:
                    message = {"role": "assistant", "content": reply} if isinstance(reply, str) else {"role": "assistant", "content": "", **reply}
                    self._json({"choices": [{"index": 0, "message": message, "finish_reason": "stop"}]})

            def _json(self, payload: dict) -> None:
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _stream(self, reply) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if isinstance(reply, str):
                    chunks = [{"content": reply}]
                else:
                    chunks = [{"tool_calls": [{"index": i, **call}]} for i, call in enumerate(reply["tool_calls"])]
                for delta in chunks:
                    self.wfile.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': delta}]})}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/v1"

    def reply(self, body: dict):
        if self.approved:
            return CARRIED_ON
        if not body.get("tools"):
            return "ok"
        results = [m for m in body.get("messages") or [] if isinstance(m, dict) and m.get("role") == "tool"]
        if not results:
            return _call("list_files", path="")
        if len(results) == 1:
            self.listed = SEEN in str(results[0].get("content", ""))
            if not self.listed:
                return "I can't see my workspace."  # no card: the turn stops at the listing
            return _call("run_command", command=COMMAND, why="June's self-test")
        return "The card is up."

    def __enter__(self) -> ScriptedModel:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()


def _call(tool: str, **args) -> dict:
    return {"tool_calls": [{"id": f"call_selftest_{tool}", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}


class _Client:
    """Just enough HTTP for the turn, with urllib, against the throwaway server."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.token = ""

    def request(self, method: str, path: str, body: dict | None = None, timeout: float = 30.0) -> tuple[int, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as problem:
            return problem.code, problem.read().decode("utf-8", "replace")

    def json(self, method: str, path: str, body: dict | None = None, timeout: float = 30.0):
        status, text = self.request(method, path, body, timeout)
        if status != 200:
            raise _Stop(f"{method} {path} answered {status}")
        try:
            return json.loads(text)
        except ValueError:
            raise _Stop(f"{method} {path} did not answer with JSON") from None


class _Stop(Exception):
    """The turn stopped at a step. Its words say where, for the Turn line."""


def _events(body: str) -> list[tuple[str, dict]]:
    """Server-sent events, as (name, data) pairs."""
    found = []
    for block in body.split("\n\n"):
        name, data = "message", []
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            try:
                found.append((name, json.loads("\n".join(data))))
            except ValueError:
                continue
    return found


def _free_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


def turn_settings(folder: Path, model_url: str) -> Settings:
    """Built-in settings for the throwaway copy: its own folder, the scripted model, nothing running by itself,
    and no Claude key, whatever this machine's environment holds."""
    return Settings(
        server=ServerSettings(data_dir=folder / "data"),
        gpu=GpuSettings(base_url=model_url, main_model=SCRIPT_MODEL, fast_model=SCRIPT_MODEL),
        claude=ClaudeSettings(api_key_env="JUNE_SELFTEST_HAS_NO_KEY"),
        checkins=CheckinSettings(enabled=False),
        worker=WorkerSettings(enabled=False),
        pair_code=f"{secrets.randbelow(1_000_000):06d}",
        sample_delay=0,
    )


def turn(probe: Probe) -> Line:
    """One full chat turn on a throwaway copy of June, served by uvicorn on 127.0.0.1 like the real one."""
    # The throwaway June and its tool server log what a server logs ("A device paired."), which isn't
    # news here: only warnings and errors are shown while it runs.
    # (A logger's own level, since starting June's tool server may set up the root logger at INFO.)
    loggers = [logging.getLogger(name) for name in ("june", "june_server", "uvicorn", "mcp")]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.WARNING)
    try:
        return _turn(probe)
    finally:
        for logger, level in zip(loggers, levels, strict=True):
            logger.setLevel(level)


def _turn(probe: Probe) -> Line:
    import uvicorn

    from .app import create_app

    started = probe.now()
    deadline = started + probe.turn_seconds
    with tempfile.TemporaryDirectory(prefix="june-selftest-") as folder, ScriptedModel() as scripted:
        settings = turn_settings(Path(folder), scripted.url)
        workspace = settings.server.data_dir / "workspace"
        workspace.mkdir(parents=True)
        (workspace / SEEN).write_text("June's self-test put this here.\n")
        try:
            app = create_app(settings)
        except Exception as problem:  # noqa: BLE001 (any failure to build June is the answer)
            return fail("Turn", f"June could not be built: {type(problem).__name__}: {problem}"[:300])
        sock = _free_socket()
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="on", timeout_graceful_shutdown=2))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            while not server.started:
                if not thread.is_alive():
                    return fail("Turn", "June stopped while starting (see the lines above)")
                if probe.now() > deadline:
                    return fail("Turn", f"June did not start in {probe.turn_seconds:.0f} s")
                time.sleep(0.05)
            probe.progress("started")
            client = _Client(f"http://127.0.0.1:{sock.getsockname()[1]}")
            try:
                return _turn_steps(client, settings, scripted, Path(folder), probe, deadline, started)
            except _Stop as stop:
                return fail("Turn", str(stop))
            except (OSError, ValueError, KeyError, TypeError) as problem:
                return fail("Turn", f"stopped: {type(problem).__name__}: {problem}"[:300])
        finally:
            server.should_exit = True
            thread.join(10)
            sock.close()


def _turn_steps(client: _Client, settings: Settings, scripted: ScriptedModel, folder: Path, probe: Probe, deadline: float, started: float) -> Line:
    paired = client.json("POST", "/v1/pair", {"code": settings.pair_code, "device_name": "Self-test"})
    client.token = str(paired["token"])
    probe.progress("paired")

    status, body = client.request("POST", "/v1/chat/messages", {"text": ASK, "agent": "local"}, timeout=max(1.0, deadline - probe.now()))
    if status != 200:
        raise _Stop(f"chat answered {status}")
    events = _events(body)
    names = [name for name, _ in events]
    if "error" in names:
        said = next(data for name, data in events if name == "error")
        raise _Stop(f"the chat turn ended with an error: {str(said.get('message') or said)[:160]}")
    tools = [str(data.get("summary", "")) for name, data in events if name == "tool"]
    if not tools:
        raise _Stop("June did not use a tool in the turn")
    if not scripted.listed:
        raise _Stop("June's workspace listing did not show the file the self-test put there")
    probe.progress("tool")
    proposal = next((data for name, data in events if name == "proposal"), None)
    if proposal is None:
        raise _Stop("June did not raise an approval card for the command")
    command = next((d.get("value") for d in proposal.get("details", []) if d.get("id") == "command"), None)
    if command != COMMAND:
        raise _Stop("the approval card does not show the command June asked to run")
    probe.progress("card")
    if not names or names[-1] != "done":
        raise _Stop("the chat turn did not finish")

    scripted.approved = True
    decided = client.json("POST", f"/v1/proposals/{proposal['id']}", {"decision": "approve", "revision": proposal.get("revision", 1)})
    if decided.get("status") not in ("approved", "done"):
        raise _Stop(f"approving the card left it {decided.get('status')}")
    probe.progress("approved")

    while (now := client.json("GET", f"/v1/proposals/{proposal['id']}")).get("status") not in ("done", "failed"):
        if probe.now() > deadline:
            raise _Stop("the approved command did not finish")
        time.sleep(0.1)
    made = folder / "data" / "workspace" / MADE
    if now["status"] != "done" or not made.is_file():
        raise _Stop(f"the approved command did not run ({now.get('result') or now['status']})")
    probe.progress("ran")

    deadline = min(deadline, probe.now() + probe.carry_on_seconds)
    while True:
        history = client.json("GET", "/v1/chat/messages", None)
        if any(message.get("role") == "june" and CARRIED_ON in str(message.get("text", "")) for message in history):
            break
        if probe.now() > deadline:
            raise _Stop("June did not carry on after the approval (no new message from her)")
        time.sleep(0.2)
    probe.progress("carried on")
    return ok("Turn", f"a tool, an approval, the command and June carrying on, in {probe.now() - started:.1f} s")


# --- the command --------------------------------------------------------------------------------------


MARKS = {"ok": "ok ", "fail": "!! ", "down": "!! ", "stuck": "!! ", "warn": "?? ", "skip": "-- "}


def run(argv: list[str], probe: Probe | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="june selftest",
        description="Check that June can do her job: the server, her files, her policy, the model, and one full chat turn. "
        "Exits 0 when everything works, 1 when June herself is broken, 2 when something she needs is down or her policy file stops her.",
    )
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it, else in ~/.june)")
    parser.add_argument("--wait", type=float, default=5.0, help="seconds to wait for a server that is starting (default 5)")
    parser.add_argument("--no-server", action="store_true", help="don't look at the running server or its data (to test a checkout)")
    parser.add_argument("--no-model", action="store_true", help="don't ask the model")
    args = parser.parse_args(argv)
    probe = probe or Probe()
    say = probe.say
    say(f"June {__version__}, API contract v{CONTRACT_VERSION}")

    lines: list[Line] = []

    def show(line: Line) -> None:
        lines.append(line)
        say(f"{MARKS[line.state]} {line.what:<8} {line.text}")

    path = resolve_config(args.config)
    view = settings = None
    if path is None or not path.is_file():
        if args.no_server and args.no_model:
            show(skip("Config", "no settings file, so only the code is tested"))
        else:
            show(fail("Config", "no settings file found (june setup makes one)"))
    else:
        try:
            settings = load_settings(path)
            view = load_view(path)
            settings = dataclasses.replace(settings, server=dataclasses.replace(settings.server, data_dir=view.data_dir))
            show(ok("Config", str(path)))
        except (OSError, ValueError, TypeError) as problem:
            show(fail("Config", f"cannot read {path}: {problem}"[:300]))

    if args.no_server:
        show(skip("Server", "not looked at (--no-server)"))
        show(skip("State", "not looked at (--no-server)"))
    elif view is None:
        show(skip("Server", "no settings to find it"))
        show(skip("State", "no settings to find it"))
    else:
        show(server(view, max(0.0, args.wait), probe))
        show(state(view.data_dir))
        if view.data_dir.is_dir():
            show(policy(view.data_dir))

    if args.no_model:
        show(skip("Model", "not asked (--no-model)"))
    elif view is None or settings is None:
        show(skip("Model", "no settings to find it"))
    else:
        show(model(view, settings, probe))
        if not args.no_server and (note := model_switch(view, settings)) is not None:
            show(note)

    show((probe.turn or turn)(probe))

    if any(line.state == "fail" for line in lines):
        say("June is broken. Going back to the last version that worked may help.")
        return BROKEN
    if any(line.state == "stuck" for line in lines):
        say("June's policy file stops her, reading included. Going back to an older version won't help: fix the file.")
        return OUTSIDE
    if any(line.state == "down" for line in lines):
        say("Something June needs is down. Going back to an older version won't help.")
        return OUTSIDE
    say("June can do her job.")
    return OK

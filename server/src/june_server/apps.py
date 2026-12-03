"""Apps: small programs June writes for the owner, drawn on the phone from a fixed set of blocks (contract 0.9).

One app is a folder in ``<data_dir>/apps/app_xxxxxxxx/``:

- ``app.py``: the code a model wrote. It is the only file the app can read.
- ``app.json``: the title, pebble, the kinds of data it may read, times, and the last summary.
- ``state.json``: the app's own data (limits the owner set, a list they keep). The app gets it on
  every run and sends the new one back; the server keeps it, the app never writes a file.
- ``view.json``: the last good view, so a run that fails still shows something.

**A run** starts the code in the sandbox (``sandbox.app_profile``): no network, no files but its own
folder, no other program, about ten seconds, and a cap on what it can print. It reads one JSON object
on stdin and answers with one on stdout::

    in:  {"state": {...}, "data": {"money": {...}}, "today": "2026-12-02", "action": "set_limit"?, "values": {...}?}
    out: {"blocks": [...], "state": {...}?, "summary": "$412 left this month"?, "message": "Saved"?}

Everything it answers is checked (``app_models``): bad blocks are dropped, a bad ``state`` fails the
run, and a failed run keeps the last good view and state. ``data`` holds only the kinds the owner
allowed when the app was made (``DATA_KINDS``). An app never reaches outside itself: an answer with
a ``proposal`` is refused in this version.

**Privacy.** What an app reads and shows stays on this machine. Nothing here is returned to a model:
the tools that make and change apps get "made", "changed" or a short reason a run failed (the kind of
error and its line, never its message, which could hold a number from the data).
"""

from __future__ import annotations

import builtins
import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from . import clock, sandbox
from .app_models import ActionResult, AppSummary, AppView, actions_in, check_values, clean_blocks, plain
from .errors import ApiError, not_found
from .models import iso
from .redact import contains_secret

log = logging.getLogger("june.apps")

# The data an app can be allowed to read. Keep this short and explicit: each kind is a promise about
# what an app can see. ``data[kind]`` is built by the server (``State.app_data``).
DATA_KINDS = {
    "money": "Money: your accounts and transactions",
}
PEBBLES = ("clay", "ochre", "sage", "mist", "lilac")

APP_ID = re.compile(r"^app_[0-9a-f]{8}$")
MOST_APPS = 20
MOST_CODE = 60_000
MOST_TITLE = 40
MOST_STATE = 256_000
MOST_INPUT = 3_000_000
MOST_OUTPUT = 500_000
MOST_DEPTH = 200  # lists and objects inside each other: far more than any app needs, and below Python 3.12's own limit
RUN_SECONDS = 10.0
MOST_SUMMARY = 120
MOST_MESSAGE = 200
COULDNT = "Couldn't refresh"
NOT_YET = "Apps can't do that yet"


# A string, closed or not, is one token, so the scan is one pass over the text whatever it holds (an unclosed
# string full of escaped quotes included); a bracket is a token of its own.
_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"?|[\[\]{}]')


def nested_too_deep(text: str, most: int = MOST_DEPTH) -> bool:
    """Whether JSON text nests lists and objects more than ``most`` deep (strings don't count). The parser's own limit
    depends on the Python and the thread's stack; this one doesn't. One pass: about 30 ms for the most an app may print."""
    depth = 0
    for token in _TOKENS.finditer(text):
        found = token.group()
        if found[0] == '"':
            continue
        depth += 1 if found in "[{" else -1
        if depth > most:
            return True
    return False


class AppError(ValueError):
    """The app can't be made or changed as asked. The message says why, for the model to read. It never holds app data."""


# --- running code in the sandbox -----------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """What a run came to: the app's answer, or a short reason it didn't give one. The reason holds no app data."""

    output: dict | None = None
    problem: str = ""


_TRACE_LINE = re.compile(r'File "[^"]*app\.py", line (\d{1,5})\b')
_TRACE_TYPE = re.compile(r"^([A-Za-z_][\w.]*)(?::|$)")


def where_it_failed(stderr: bytes) -> str:
    """"KeyError on line 12", from a Python traceback: the kind of error and the line in the app's code.

    Never the message, which can hold a number or a name from the data. The kind is only a built-in
    one (anything else is "Error"), so code can't choose the words that come out of here."""
    text = stderr[-20_000:].decode("utf-8", "replace")
    lines = _TRACE_LINE.findall(text)
    last = next((line for line in reversed(text.strip().splitlines()) if line.strip()), "")
    kind = _TRACE_TYPE.match(last)
    if not (kind and lines):
        return "it stopped with an error"
    name = kind.group(1).rsplit(".", 1)[-1]
    found = getattr(builtins, name, None)
    known = isinstance(found, type) and issubclass(found, BaseException)
    return f"{name if known else 'Error'} on line {lines[-1]}"


class SandboxRunner:
    """Runs ``app.py`` in the Seatbelt sandbox with the interpreter this server runs on. Where the sandbox can't
    run (not a Mac, or inside another sandbox) nothing runs at all: model-written code never runs outside it."""

    def __init__(self, seconds: float = RUN_SECONDS, most_output: int = MOST_OUTPUT) -> None:
        self.seconds = seconds
        self.most_output = most_output
        # The program itself, not a virtual environment's link to it: the profile lets it read the install only.
        self.python = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
        self.install = Path(sys.base_prefix).resolve()

    def ready(self) -> bool:
        return sandbox.available()

    def command(self, folder: Path) -> list[str]:
        """The program to start, inside the sandbox profile for apps."""
        return sandbox.wrap_app([str(self.python), "-I", "-S", "-B", "app.py"], folder=folder, python=self.python, python_home=self.install)

    def run(self, folder: Path, request: dict) -> Outcome:
        if not self.ready():
            return Outcome(problem="the sandbox isn't available on this machine")
        try:
            payload = json.dumps(request, allow_nan=False).encode()
        except (TypeError, ValueError, RecursionError):
            return Outcome(problem="its data couldn't be sent")
        if len(payload) > MOST_INPUT:
            return Outcome(problem="there is too much data for an app")
        argv = self.command(folder)
        # Nothing of the server's own environment goes in: no keys, no paths, no home folder.
        env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            with subprocess.Popen(
                argv, cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
            ) as process:  # the pipes close on the way out: the server runs with few open files to spare
                out, err, status = self._talk(process, payload)
        except OSError:
            return Outcome(problem="it couldn't be started")
        if status == "late":
            return Outcome(problem=f"it took longer than {self.seconds:g} seconds")
        if status == "big":
            return Outcome(problem="it printed too much")
        if status < 0:
            return Outcome(problem=f"it was stopped (signal {-status})")
        if status != 0:
            return Outcome(problem=where_it_failed(err) if err else f"it didn't start (exit {status})")
        try:
            text = out.decode("utf-8")
            if nested_too_deep(text):  # not JSON we take, on any Python (3.14 parses far deeper than 3.12)
                return Outcome(problem="its answer wasn't JSON")
            output = json.loads(text, parse_constant=_no_constants)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return Outcome(problem="its answer wasn't JSON")
        if not isinstance(output, dict):
            return Outcome(problem="its answer wasn't a JSON object")
        return Outcome(output=output)

    def _talk(self, process: subprocess.Popen, payload: bytes) -> tuple[bytes, bytes, int | str]:
        """Feed the input, read the answer in pieces, and stop the app if it runs long or prints too much."""
        out, err = bytearray(), bytearray()
        too_big = threading.Event()

        def feed() -> None:
            try:
                process.stdin.write(payload)  # a big input must not wait for the app to read it
            except OSError:
                pass  # the app ended without reading it all
            finally:
                with contextlib.suppress(OSError):
                    process.stdin.close()

        def drain(stream, sink: bytearray, most: int) -> None:
            try:
                while chunk := stream.read1(65536):
                    if len(sink) + len(chunk) > most:
                        too_big.set()
                        return
                    sink += chunk
            except (OSError, ValueError):
                pass

        threads = [
            threading.Thread(target=feed, daemon=True),
            threading.Thread(target=drain, args=(process.stdout, out, self.most_output), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, err, 20_000), daemon=True),
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + self.seconds
        status: int | str | None = None
        while process.poll() is None:
            if too_big.is_set():
                status = "big"
            elif time.monotonic() > deadline:
                status = "late"
            if status:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)  # its own group: nothing it started survives
                break
            too_big.wait(0.02)
        code = process.wait()
        for thread in threads:
            thread.join(timeout=2)
        if status is None and too_big.is_set():
            status = "big"  # it printed a lot and then ended: still too much
        return bytes(out), bytes(err), status or code


def _no_constants(name: str):
    raise ValueError(f"{name} isn't JSON")


# --- the folder an app lives in --------------------------------------------------------------------


@dataclass
class Meta:
    id: str
    title: str
    pebble: str
    reads: list[str]
    created_at: str
    updated_at: str
    summary: str | None = None
    digest: str = ""  # of the data and the day the last good view was made from
    failed: str = ""  # the same, for a run that failed: it isn't tried again until the data changes
    problem: str = ""  # what the phone shows while the last run is the one that failed
    status: str = "ready"  # "suggested": June made it on her own and offers it. Until it is kept it only shows its view
    why: str = ""  # one line: why June made it, or what she wants to change in an app you kept
    proposal_id: str = ""  # the proposal that keeps it, or makes the change
    origin: str = "home"  # who wrote the code now: "home" (the model at home, or you), "cloud" (a cloud model) or "shipped"


def _stage(path: Path, text: str) -> Path:
    """Write ``text`` to a file beside ``path``, to take its place later. Mode 600: it holds numbers the owner keeps.
    Nothing is left behind if it can't be written whole."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
        raise
    return temporary


def _write(path: Path, text: str) -> None:
    """Replace a file whole, or leave it as it was."""
    temporary = _stage(path, text)
    try:
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def revision(code: str) -> str:
    """A short fingerprint of an app's source, so a change can say which source it was written for."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:16]


def _digest(data: dict, today: dt.date) -> str:
    return hashlib.sha256(json.dumps({"data": data, "today": today.isoformat()}, sort_keys=True, default=str).encode()).hexdigest()[:24]


@dataclass
class Ran:
    """One run, for whoever asked: the view to show, the app's message, and why it failed (for the model, never data)."""

    view: AppView
    message: str | None = None
    problem: str = ""
    ok: bool = True


@dataclass
class Apps:
    root: Path
    data: Callable[[str], dict]  # the data of one kind, as the server has it
    runner: object = field(default_factory=SandboxRunner)
    on_removed: Callable[[Meta], None] | None = None  # told when an app is removed, from whatever thread did it

    def __post_init__(self) -> None:
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._slots = threading.BoundedSemaphore(3)  # a few apps run at once, not a crowd of them

    # --- reading ---

    def _lock(self, app_id: str) -> threading.Lock:
        """The lock of one app. Only an app that is there gets one, so ids made up in a request cost nothing."""
        self._folder(app_id)
        if not (self.root / app_id / "app.json").is_file():
            raise not_found("App")
        with self._guard:
            return self._locks.setdefault(app_id, threading.Lock())

    def _folder(self, app_id: str) -> Path:
        if not APP_ID.match(app_id):  # an id comes in a URL: it never reaches a path unless it's one of ours
            raise not_found("App")
        return self.root / app_id

    def _meta(self, app_id: str) -> Meta:
        path = self._folder(app_id) / "app.json"
        try:
            return Meta(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            raise not_found("App") from None

    def _save_meta(self, meta: Meta) -> None:
        _write(self.root / meta.id / "app.json", json.dumps(asdict(meta), indent=1))

    def _state(self, app_id: str) -> dict:
        try:
            state = json.loads((self._folder(app_id) / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}

    def _blocks(self, app_id: str) -> list[dict]:
        try:
            raw = json.loads((self._folder(app_id) / "view.json").read_text(encoding="utf-8"))
            return clean_blocks(raw)[0]
        except (OSError, ValueError):
            return []

    def _view(self, meta: Meta, problem: str = "") -> AppView:
        return AppView(
            id=meta.id,
            title=meta.title,
            pebble=meta.pebble,
            status=meta.status,
            updated_at=dt.datetime.fromisoformat(meta.updated_at),
            blocks=self._blocks(meta.id),
            problem=problem or None,
            why=meta.why or None,
            proposal_id=meta.proposal_id or None,
        )

    def ids(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(path.name for path in self.root.iterdir() if APP_ID.match(path.name) and (path / "app.json").is_file())

    def all(self) -> list[Meta]:
        found = []
        for app_id in self.ids():
            with contextlib.suppress(ApiError):
                found.append(self._meta(app_id))
        return sorted(found, key=lambda meta: meta.updated_at, reverse=True)

    def summaries(self) -> list[AppSummary]:
        return [
            AppSummary(
                id=m.id, title=m.title, pebble=m.pebble, status=m.status, summary=m.summary, why=m.why or None,
                proposal_id=m.proposal_id or None, updated_at=dt.datetime.fromisoformat(m.updated_at),
            )
            for m in self.all()
        ]

    def code(self, app_id: str) -> str:
        self._meta(app_id)
        return (self._folder(app_id) / "app.py").read_text(encoding="utf-8")

    def meta(self, app_id: str) -> Meta:
        return self._meta(app_id)

    # --- making, changing, removing (the owner approved these) ---

    @staticmethod
    def check(title: str, pebble: str, code: str, reads: list[str]) -> tuple[str, str, str, list[str]]:
        """The app as it would be made, or an ``AppError`` saying what to fix."""
        title = " ".join(clean(title).split())
        if not title or len(title) > MOST_TITLE:
            raise AppError(f"title: a short name, up to {MOST_TITLE} characters, like Budget")
        if pebble not in PEBBLES:
            raise AppError(f"pebble: one of {', '.join(PEBBLES)}")
        kinds = list(dict.fromkeys(reads or []))
        unknown = [kind for kind in kinds if kind not in DATA_KINDS]
        if unknown:
            raise AppError(f"reads: an app can read only {', '.join(DATA_KINDS)} (not {', '.join(map(str, unknown))})")
        return title, pebble, Apps.check_code(code), kinds

    @staticmethod
    def check_code(code: str) -> str:
        code = str(code).replace("\r\n", "\n")
        if not code.strip() or len(code) > MOST_CODE:
            raise AppError(f"code: the whole program, up to {MOST_CODE} characters")
        if "\x00" in code:
            raise AppError("code: text only")
        try:
            compile(code, "app.py", "exec")
        except SyntaxError as problem:
            raise AppError(f"code: {type(problem).__name__} on line {problem.lineno}: {problem.msg}") from None
        if contains_secret(code):
            raise AppError("code: this looks like it holds a key, a password or a card number. Apps never keep secrets; leave it out")
        return code if code.endswith("\n") else code + "\n"

    def make(
        self, title: str, pebble: str, code: str, reads: list[str], *, app_id: str | None = None, state: dict | None = None,
        status: str = "ready", why: str = "", origin: str = "home",
    ) -> Meta:
        """Write a new app. It has no view until it runs once. ``app_id`` and ``state`` are for the sample server's own app;
        ``status`` "suggested" and ``why`` for one June made on her own."""
        title, pebble, code, reads = self.check(title, pebble, code, reads)
        with self._guard:
            self.ensure_room(title, cloud=origin == "cloud")
            app_id = app_id or "app_" + secrets.token_hex(4)
            if not APP_ID.match(app_id) or (self.root / app_id).exists():
                raise AppError("that id is taken")
            folder = self.root / app_id
            folder.mkdir(parents=True, mode=0o700)
            now = iso(clock.now())
            meta = Meta(id=app_id, title=title, pebble=pebble, reads=reads, created_at=now, updated_at=now, status=status, why=clean(why)[:200], origin=origin)
            _write(folder / "app.py", code)
            _write(folder / "state.json", json.dumps(state or {}))
            self._save_meta(meta)
        return meta

    def create(
        self, title: str, pebble: str, code: str, reads: list[str], *, status: str = "ready", why: str = "", origin: str = "home"
    ) -> tuple[Meta, Ran]:
        """Make an app and run it once. An app that doesn't run is not kept: ``Ran.ok`` says so."""
        meta = self.make(title, pebble, code, reads, status=status, why=why, origin=origin)
        ran = self.first_run(meta.id)
        if not ran.ok:
            self.remove(meta.id, tell=False)
        return meta, ran

    def change(self, app_id: str, code: str, *, base: str | None = None, origin: str = "home") -> Ran:
        """Put new code in place and run it. If it doesn't run, or anything goes wrong on the way, the old code, view
        and state stay as they were. ``base`` is the ``revision`` of the source the change was written for: an app
        that was changed since is refused (``AppError``), so an older approval can't undo a newer edit."""
        code = self.check_code(code)
        with self._lock(app_id):
            meta = self._meta(app_id)
            old = self.code(app_id)
            if base is not None and revision(old) != base:
                raise AppError("the app was changed after this was asked, so it wasn't applied. Ask again from the app as it is now")
            before, folder = replace(meta), self._folder(app_id)
            try:
                # Who wrote it goes down first: a reader that sees the new code must not see the old author with it.
                meta.failed, meta.origin = "", origin  # new code: it runs on the same data again
                self._save_meta(meta)
                _write(folder / "app.py", code)
                ran = self._run(meta, *self._snapshot(meta))
            except BaseException:
                self._put_back(folder, old, before)
                raise
            if not ran.ok:
                self._put_back(folder, old, before)
                return Ran(view=self._view(before, before.problem), problem=ran.problem, ok=False)
            return ran

    def _put_back(self, folder: Path, code: str, meta: Meta) -> None:
        """The code and the metadata as they were. Best effort: a failure here is logged, and doesn't hide the first one."""
        for write in (lambda: _write(folder / "app.py", code), lambda: self._save_meta(meta)):
            try:
                write()
            except OSError as problem:
                log.warning("Couldn't put an app back as it was (%s)", type(problem).__name__)

    def ensure_room(self, title: str, cloud: bool = False) -> None:
        """Say so (before anyone is asked) if there's no room for another app or the title is taken. A cloud model is
        only told about a title taken by an app it may see (``origin`` cloud or shipped): what it learns from this
        is no more than ``list_apps`` shows it, and an id is never in it."""
        existing = self.all()
        if len(existing) >= MOST_APPS:
            raise AppError(f"there are already {MOST_APPS} apps. Remove one first")
        wanted = " ".join(title.split()).lower()
        same = next((m for m in existing if m.title.lower() == wanted and (not cloud or m.origin in ("cloud", "shipped"))), None)
        if same:
            raise AppError("there's already an app with that title. Change that one (list_apps shows its id), or pick another title")

    def remove(self, app_id: str, *, tell: bool = True) -> Meta:
        """Delete the app and what it saved. Returns what it was, and tells ``on_removed`` unless ``tell`` is off."""
        with self._lock(app_id):
            meta = self._meta(app_id)
            shutil.rmtree(self._folder(app_id), ignore_errors=True)
        with self._guard:
            self._locks.pop(app_id, None)
        if tell and self.on_removed is not None:
            self.on_removed(meta)
        return meta

    # --- apps June offers on her own ---

    def keep(self, app_id: str) -> Meta:
        """You kept a suggested app: from now on it is an app like any other."""
        with self._lock(app_id):
            meta = self._meta(app_id)
            meta.status, meta.why, meta.proposal_id = "ready", "", ""
            self._save_meta(meta)
            return meta

    def mark(self, app_id: str, proposal_id: str, why: str) -> Meta:
        """Say which proposal is about this app (keeping it, or a change to it) and why."""
        with self._lock(app_id):
            meta = self._meta(app_id)
            meta.proposal_id, meta.why = proposal_id, clean(why)[:200]
            self._save_meta(meta)
            return meta

    def unmark(self, app_id: str, proposal_id: str | None = None) -> None:
        """The proposal about this app is decided: it no longer points at one. (Only if it is still the one named.)"""
        with contextlib.suppress(ApiError), self._lock(app_id):
            meta = self._meta(app_id)
            if proposal_id is None or meta.proposal_id == proposal_id:
                meta.proposal_id = ""
                if meta.status == "ready":
                    meta.why = ""
                self._save_meta(meta)

    # --- using (no approval: the owner is just looking at their own app) ---

    def _snapshot(self, meta: Meta) -> tuple[dict, str]:
        """The data the app may read now, and the fingerprint of it and of the day."""
        data = {kind: self.data(kind) for kind in meta.reads if kind in DATA_KINDS}
        return data, _digest(data, clock.today())

    def get(self, app_id: str) -> AppView:
        """The view. An app that has never run, or whose data changed since (or a new day), runs first."""
        with self._lock(app_id):
            meta = self._meta(app_id)
            if meta.status == "suggested" and meta.digest:
                return self._view(meta, meta.problem)  # it runs only to show its view, and not again by itself
            data, digest = self._snapshot(meta)
            if digest not in (meta.digest, meta.failed):
                return self._run(meta, data, digest).view
            return self._view(meta, meta.problem if meta.failed == digest else "")

    def refresh(self, app_id: str) -> AppView:
        with self._lock(app_id):
            meta = self._meta(app_id)
            return self._run(meta, *self._snapshot(meta)).view

    def act(self, app_id: str, action_id: str, values: dict | None) -> ActionResult:
        with self._lock(app_id):
            meta = self._meta(app_id)
            if meta.status == "suggested":
                raise ApiError(409, "conflict", "Keep this app to use it")  # not yours until you keep it
            known = actions_in(self._blocks(app_id))
            if action_id not in known:
                raise not_found("Action")
            checked = check_values(known[action_id], values)
            ran = self._run(meta, *self._snapshot(meta), action=action_id, values=checked)
            return ActionResult(view=ran.view, message=ran.message)

    def first_run(self, app_id: str) -> Ran:
        """The run right after an app is made or changed. Its ``problem`` says why it failed, for the model."""
        with self._lock(app_id):
            meta = self._meta(app_id)
            return self._run(meta, *self._snapshot(meta))

    # --- one run ---

    def _run(self, meta: Meta, data: dict, digest: str, action: str | None = None, values: dict | None = None) -> Ran:
        """Run the app (its lock is held). A run that fails keeps the last good view and state, and so does one whose
        result can't be saved: the files are replaced together, or not at all."""
        request = {"state": self._state(meta.id), "data": data, "today": clock.today().isoformat()}
        if action:
            request.update(action=action, values=values or {})
        try:
            with self._slots:
                outcome = self.runner.run(self._folder(meta.id), request)
        except Exception as problem:  # a bug in the runner is a run that failed, not a half-made change
            log.warning("Running app %s went wrong (%s)", meta.id, type(problem).__name__)
            outcome = Outcome(problem="it couldn't be run")
        answer = accept(outcome)
        if answer.problem:
            return self._failed(meta, digest, answer.problem, refused=answer.refused)
        updated = replace(meta, updated_at=iso(clock.now()), summary=answer.summary, digest=digest, failed="", problem="")
        try:
            files = {}
            if answer.state is not None:
                files["state.json"] = json.dumps(answer.state, allow_nan=False)
            files["view.json"] = json.dumps(answer.blocks)
            files["app.json"] = json.dumps(asdict(updated), indent=1)
            self._commit(meta.id, files)
        except (OSError, TypeError, ValueError, RecursionError) as problem:
            log.warning("App %s ran, but its result couldn't be saved (%s)", meta.id, type(problem).__name__)
            return self._failed(meta, digest, "its result couldn't be saved")
        meta.__dict__.update(asdict(updated))
        return Ran(view=self._view(meta), message=answer.message)

    def _failed(self, meta: Meta, digest: str, problem: str, refused: bool = False) -> Ran:
        log.warning("App %s didn't run: %s", meta.id, problem)  # the reason holds no app data
        public = NOT_YET if refused else COULDNT
        meta.failed, meta.problem = digest, public
        with contextlib.suppress(OSError):
            self._save_meta(meta)
        return Ran(view=self._view(meta, public), problem=problem, ok=False)

    def _commit(self, app_id: str, files: dict[str, str]) -> None:
        """Replace several files together, or none of them. Every new file is written whole first, so a full disk
        fails here, with the old ones untouched. Then each takes its place by a rename, which needs no free space,
        after a link keeps the old one: if a rename fails, the old ones come back the same way, by renames."""
        folder = self._folder(app_id)
        staged: dict[str, Path] = {}
        try:
            for name, text in files.items():
                staged[name] = _stage(folder / name, text)
        except BaseException:
            for temporary in staged.values():
                with contextlib.suppress(FileNotFoundError):
                    temporary.unlink()
            raise
        replaced: list[tuple[Path, Path | None]] = []  # (the file, the link that holds what it was)
        links: list[Path] = []
        try:
            for name, temporary in staged.items():
                target, backup = folder / name, folder / f".{name}.was"
                held = None
                if target.exists():
                    backup.unlink(missing_ok=True)
                    os.link(target, backup)
                    links.append(backup)
                    held = backup
                os.replace(temporary, target)
                replaced.append((target, held))
        except BaseException:
            for target, held in reversed(replaced):
                with contextlib.suppress(OSError):
                    if held is not None:
                        os.replace(held, target)
                    else:
                        target.unlink(missing_ok=True)
            for temporary in staged.values():
                with contextlib.suppress(FileNotFoundError):
                    temporary.unlink()
            raise
        finally:
            for backup in links:
                with contextlib.suppress(FileNotFoundError):
                    backup.unlink()


@dataclass
class Answer:
    """An app's answer, checked. ``problem`` is empty when it is good."""

    blocks: list[dict] = field(default_factory=list)
    state: dict | None = None
    summary: str | None = None
    message: str | None = None
    problem: str = ""
    refused: bool = False  # it asked to reach outside the app: not a crash, but never done


def accept(outcome: Outcome) -> Answer:
    """Check what an app printed. Bad blocks are dropped; a bad shape, state or request fails the run."""
    if outcome.output is None:
        return Answer(problem=outcome.problem or "it gave no answer")
    output = outcome.output
    if output.get("proposal"):
        return Answer(problem="it asked to do something outside the app, which apps can't do yet", refused=True)
    try:
        blocks, dropped = clean_blocks(output.get("blocks"))
    except ValueError:
        return Answer(problem="its answer had no list of blocks")
    if dropped and not blocks:
        return Answer(problem="none of its blocks fit the contract")
    state = output.get("state")
    if state is not None:
        try:
            if not isinstance(state, dict):
                return Answer(problem="its state wasn't an object")
            if len(json.dumps(state, allow_nan=False)) > MOST_STATE:
                return Answer(problem="its state is too big")
        except (TypeError, ValueError, RecursionError):
            return Answer(problem="its state wasn't plain JSON")
    summary, message = output.get("summary"), output.get("message")
    return Answer(
        blocks=blocks,
        state=state,
        summary=(" ".join(summary.split())[:MOST_SUMMARY] or None) if isinstance(summary, str) else None,
        message=(" ".join(message.split())[:MOST_MESSAGE] or None) if isinstance(message, str) else None,
    )


def clean(value) -> str:
    """Plain text from whatever a model sent: no control or direction-changing characters."""
    try:
        return plain(value)
    except ValueError:
        return ""


def sample_root() -> tempfile.TemporaryDirectory:
    """A folder that goes away with the process, for the sample server's one app."""
    return tempfile.TemporaryDirectory(prefix="june-sample-apps-")

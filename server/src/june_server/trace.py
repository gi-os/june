"""June's trace: what her loop does, step by step, so you can watch it and understand it (``june trace``).

One JSON line per step in ``<data_dir>/trace.jsonl``: a turn starting and ending (a chat reply, a wake-up after
a card, or a Desk task), each model round, each tool call, each change in a card's status, each wake-up, and
each error by kind. A line holds times, sizes, counts, ids, kinds and the names of tools and models. It never
holds what was said: no words from a message, mail, page, command, tool result or secret.

What June Did (``activity.py``, contract 0.9) is the record of what changed, for the app. This is the loop's own
record, for understanding why a turn went the way it did. The file is private (mode 600) and stays near
``MOST_BYTES``: when it grows past that, it moves to ``trace.jsonl.1`` and a new one starts.

    {"at": "2026-12-02T14:02:12.020Z", "step": "tool", "turn": "t_3f2a9c", "kind": "chat", "round": 1,
     "tool": "run_command", "ms": 4, "size": 160, "card": "prop_cmd_1_ab12cd34"}
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import contextvars
import datetime as dt
import functools
import json
import logging
import os
import secrets
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("june.trace")

FILE = "trace.jsonl"
MOST_BYTES = 5_000_000  # then it moves to trace.jsonl.1, and the one before that goes
DECIDED = ("approved", "denied", "done", "failed")


@dataclass
class Turn:
    """One turn of the loop: a chat reply, a wake-up after a card, or a Desk task."""

    kind: str
    id: str = field(default_factory=lambda: f"t_{secrets.token_hex(3)}")
    started: float = field(default_factory=time.monotonic)
    last: float = field(default_factory=time.monotonic)
    round: int = 0
    tools: int = 0

    def lap(self) -> int:
        """Milliseconds since this turn's last step, which is what the step in between took."""
        now = time.monotonic()
        took, self.last = now - self.last, now
        return round(took * 1000)


_TURN: contextvars.ContextVar[Turn | None] = contextvars.ContextVar("june_trace_turn", default=None)
_CARD: contextvars.ContextVar[str | None] = contextvars.ContextVar("june_trace_card", default=None)


class Trace:
    """Writes the trace. With no folder (a sample server) it writes nothing."""

    def __init__(self, folder: Path | None) -> None:
        self.path = folder / FILE if folder is not None else None
        self._lock = threading.Lock()
        self._failed = False

    def write(self, step: str, **fields) -> None:
        """One line. Fields that are None are left out. A trace that can't be written never stops June."""
        if self.path is None:
            return
        turn = _TURN.get()
        line = {"at": dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"), "step": step}
        if turn is not None:
            line |= {"turn": turn.id, "kind": turn.kind}
        line |= {key: value for key, value in fields.items() if value is not None}
        data = (json.dumps(line, ensure_ascii=False) + "\n").encode()
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with contextlib.suppress(FileNotFoundError):
                    if self.path.stat().st_size + len(data) > MOST_BYTES:
                        os.replace(self.path, self.path.with_name(FILE + ".1"))
                handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(handle, data)
                finally:
                    os.close(handle)
            self._failed = False
        except OSError as problem:
            if not self._failed:  # said once, not on every step
                log.warning("Couldn't write the trace: %s", problem.strerror or type(problem).__name__)
            self._failed = True

    # --- the steps ---

    def round(self, calls: int, said: str | None) -> None:
        """The model answered: how long it took, how many tools it asked for, and how long its words were."""
        turn = _TURN.get()
        if turn is None:
            return
        turn.round += 1
        self.write("round", round=turn.round, ms=turn.lap(), calls=calls, size=len(said or ""))

    def card(self, proposal) -> None:
        """A card was made or its status changed. Its result's length, never its words."""
        if proposal.status in DECIDED:
            _CARD.set(proposal.id)  # so a wake-up that follows says which card it came from
        self.write(
            "card", card=proposal.id, status=proposal.status, revision=proposal.revision if proposal.revision > 1 else None,
            size=len(proposal.result) if proposal.result else None,
        )

    def wake(self, size: int = 0, skipped: str | None = None) -> None:
        """June is woken to carry on in a new message (``size``: characters handed to her), or isn't (``skipped``: why)."""
        self.write("wake", card=_CARD.get(), size=size or None, skipped=skipped)


def traced(cls):
    """For ``State``: its chat turns (``think``), its tools (``_use_tool``) and its Desk tasks (``_work_on``) write the trace."""
    cls.think = traced_turn(cls.think)
    cls._use_tool = traced_tool(cls._use_tool)
    cls._work_on = traced_task(cls._work_on)
    return cls


def traced_turn(think):
    """For ``State.think``: a turn's start, its end, and its error, if any. A turn that runs in one of the tasks
    ``State._carrying`` holds is June waking up after a card; any other is a chat reply."""

    @functools.wraps(think)
    async def tracing(self, text: str, *args, **kwargs):
        brain = kwargs.get("brain") or (args[0] if args else None) or self.brain
        turn = Turn("wake" if asyncio.current_task() in getattr(self, "_carrying", ()) else "chat")
        before = _TURN.get()
        _TURN.set(turn)
        self.trace.write("start", where=getattr(brain, "where", None), model=getattr(brain, "model", None), size=len(text))
        ended = False
        try:
            async with contextlib.aclosing(think(self, text, *args, **kwargs)) as items:
                async for item in items:
                    if item[0] == "done":
                        ended = True
                        message = item[1]
                        self.trace.write(
                            "end", ms=round((time.monotonic() - turn.started) * 1000), rounds=turn.round,
                            tools=turn.tools, cards=len(message.proposals or []) or None, size=len(message.text),
                        )
                    yield item
        except BaseException as problem:
            if not ended:  # an error, or "stop" when the app went away mid-turn
                self.trace.write(
                    "error" if isinstance(problem, Exception) else "stop", error=type(problem).__name__,
                    ms=round((time.monotonic() - turn.started) * 1000),
                )
            raise
        finally:
            if _TURN.get() is turn:
                _TURN.set(before)

    return tracing


def traced_task(work):
    """For ``State._work_on``: a Desk task is a turn of its own, with many rounds."""

    @functools.wraps(work)
    async def tracing(self, run, brain, *args, **kwargs):
        turn = Turn("task")
        _TURN.set(turn)  # the task runs in a task of its own: nothing else reads this
        self.trace.write("start", where=getattr(brain, "where", None), model=getattr(brain, "model", None), task=run.task.id)
        try:
            await work(self, run, brain, *args, **kwargs)
        except BaseException as problem:
            self.trace.write(
                "error" if isinstance(problem, Exception) else "stop", error=type(problem).__name__,
                ms=round((time.monotonic() - turn.started) * 1000),
            )
            raise
        self.trace.write("end", ms=round((time.monotonic() - turn.started) * 1000), rounds=turn.round, tools=turn.tools)

    return tracing


def traced_tool(use_tool):
    """For ``State._use_tool``: which tool, how long it took, how long its result was, and the card it made."""

    @functools.wraps(use_tool)
    async def tracing(self, call: dict, *args, **kwargs):
        name = _plain(str((call.get("function") or {}).get("name", "")))[:80]
        turn = _TURN.get()
        if turn is not None:
            turn.tools += 1
            turn.lap()  # from here, the time is the tool's
        started = time.monotonic()
        try:
            result = await use_tool(self, call, *args, **kwargs)
        except BaseException as problem:
            self.trace.write("tool", round=turn.round if turn else None, tool=name, ms=round((time.monotonic() - started) * 1000), error=type(problem).__name__)
            raise
        said, _, _, proposal = result
        if turn is not None:
            turn.lap()
        self.trace.write(
            "tool", round=turn.round if turn else None, tool=name, ms=round((time.monotonic() - started) * 1000),
            size=len(said or ""), card=proposal.id if proposal is not None else None,
        )
        return result

    return tracing


# --- `june trace`: follow it in plain lines ---


def _plain(text: str) -> str:
    """Text with no control or format characters, which a terminal would act on (a tool's name comes from the model)."""
    return "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")


def readable(line: dict) -> str:
    """One step as a line a person can read."""
    at = str(line.get("at", ""))
    clock = at[11:23] if len(at) >= 23 else at
    who = f"{line.get('kind', ''):<4} {line.get('turn', '')[2:]:<6}" if line.get("turn") else " " * 11
    step = line.get("step", "")
    parts: list[str] = []

    def chars(key: str = "size") -> str:
        return f"{line.get(key, 0)} chars"

    if step == "start":
        parts = [line.get("where"), line.get("model"), f"asked {chars()}" if "size" in line else None, line.get("task")]
    elif step == "round":
        calls = line.get("calls", 0)
        parts = [f"#{line.get('round')}", f"{line.get('ms')} ms", f"{calls} tool call{'s' if calls != 1 else ''}" if calls else "no tools", chars()]
    elif step == "tool":
        parts = [line.get("tool"), f"{line.get('ms')} ms"]
        parts += [f"failed: {line['error']}"] if "error" in line else [chars()]
        parts += [f"card {line['card']}"] if "card" in line else []
    elif step == "card":
        parts = [line.get("card"), line.get("status"), f"rev {line['revision']}" if "revision" in line else None, f"result {chars()}" if "size" in line else None]
    elif step == "wake":
        parts = [f"after {line['card']}" if "card" in line else None, f"not woken: {line['skipped']}" if "skipped" in line else f"hands over {chars()}" if "size" in line else None]
    elif step == "end":
        parts = [f"said {chars()}", f"{line.get('rounds', 0)} rounds", f"{line.get('tools', 0)} tools", f"{line.get('cards')} cards" if line.get("cards") else None, f"{line.get('ms', 0) / 1000:.1f} s"]
    elif step in ("error", "stop"):
        parts = [line.get("error"), f"after {line.get('ms', 0) / 1000:.1f} s" if "ms" in line else None]
    return _plain(f"{clock}  {who}  {step:<5}  " + " · ".join(str(part) for part in parts if part))


def _parsed(raw: str) -> dict | None:
    try:
        line = json.loads(raw)
    except ValueError:
        return None  # half a line, or something that isn't a step: skipped
    return line if isinstance(line, dict) else None


def _show(raws: list[str], out) -> None:
    for line in map(_parsed, raws):
        if line is not None:
            print(readable(line), file=out, flush=True)


def _read_from(path: Path, start: int) -> tuple[str, int, int | None]:
    """What a file holds from ``start``, where it ends, and which file it is (None if it isn't there)."""
    try:
        with path.open(encoding="utf-8", errors="replace") as file:
            file.seek(start)
            return file.read(), file.tell(), os.fstat(file.fileno()).st_ino
    except FileNotFoundError:
        return "", 0, None


def follow(path: Path, last: int = 20, keep_going: bool = True, out=None, step: float = 0.5, stop=None) -> int:
    """Print the last ``last`` steps, then each new one as it comes (until Ctrl-C, or ``stop()`` says so).
    When the trace moves aside to ``trace.jsonl.1``, what was left to read there is read first."""
    out = out or sys.stdout
    older = path.with_name(FILE + ".1")
    text, seen, inode = _read_from(path, 0)
    if inode is None and not keep_going:
        print(f"No trace yet at {path}. It starts with June's next turn.", file=out)
        return 0
    *whole, pending = text.split("\n")  # a line still being written waits for its end
    shown = [line for line in map(_parsed, whole) if line is not None]
    if last and len(shown) < last:  # just after a move aside, the steps before it are in trace.jsonl.1
        shown = [line for line in map(_parsed, _read_from(older, 0)[0].split("\n")) if line is not None] + shown
    for line in shown[-last:] if last else []:
        print(readable(line), file=out, flush=True)
    if not keep_going:
        return 0
    if not shown:
        print(f"Waiting for June's next turn ({path})...", file=out, flush=True)
    try:
        while stop is None or not stop():
            try:
                file = path.open(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                file = None
            if file is not None:
                with file:  # what was opened decides, not an earlier look: the file can move in between
                    info = os.fstat(file.fileno())
                    if inode is not None and info.st_ino != inode:
                        rest, _, moved = _read_from(older, seen)  # the one being read moved aside: finish it first
                        if moved == inode:
                            _show((pending + rest).split("\n"), out)
                        seen, pending = 0, ""
                    elif info.st_size < seen:
                        seen, pending = 0, ""  # started over in place
                    inode = info.st_ino
                    if info.st_size > seen:
                        file.seek(seen)
                        rest = file.read()
                        seen = file.tell()
                        *whole, pending = (pending + rest).split("\n")
                        _show(whole, out)
            time.sleep(step)
    except KeyboardInterrupt:
        pass
    return 0


def run(argv: list[str]) -> int:
    """``june trace``: follow what June's loop does, in plain lines."""
    from .devices import data_folder
    from .home import load_view, resolve_config

    parser = argparse.ArgumentParser(prog="june trace", description="Follow what June's loop does, step by step. Sizes and kinds only, never what was said.")
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it, else in ~/.june)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, for a server started by hand from another folder")
    parser.add_argument("-n", "--lines", type=int, default=20, help="how many past steps to show first (default 20)")
    parser.add_argument("--no-follow", action="store_true", help="show the past steps and stop")
    args = parser.parse_args(argv)
    try:
        found = resolve_config(args.config)  # the settings as `june devices` finds them
        view = load_view(found) if found is not None and found.is_file() else None
    except ValueError as problem:
        print(f"june trace: {problem}")
        return 1
    folder = data_folder(view, args.data_dir) if view is not None or args.data_dir is not None else Path.cwd() / "data"
    return follow(folder / FILE, max(args.lines, 0), keep_going=not args.no_follow)

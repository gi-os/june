"""Which model should June use at home? Run candidates on June's own tasks and count.

Run it from ``server/``::

    uv run python evals/bakeoff.py --base-url http://127.0.0.1:1234/v1 --models model-a,model-b

Each model gets the same scripted tasks (``evals/bakeoff_tasks.json``) with June's
real tool definitions (``brain.TOOLS``), the same system prompt chat builds, and
the same tool loop. The tools are fake: a task says what each one returns, and
nothing is read, written, run or sent. Per model it reports:

- tool calls that were valid (a tool that exists, arguments that are a JSON object),
- tool calls whose arguments fit the tool's schema (required fields, types, choices, no extra fields),
- tasks finished (the right tools called with arguments that fit the schema and
  the right words in them, a final
  reply, and the reply says what the task wanted),
- seconds to the first word, and words per second while the reply streams.

A task is an object in the JSON file::

    {"id": "lookup-birthday",
     "prompt": "When is Maya's birthday?",
     "expect_tools": {"search_memory": ["maya"]},   # tool name -> words its arguments must hold (any case)
     "results": {"search_memory": "Maya: birthday is 14 March."},   # what the fake tool returns
     "answer_contains": ["14 March"]}                # any one of these in the final reply (optional)

Optional: ``tools`` (names to offer; default all), ``forbid_tools`` (a call to one of
these fails the task), ``answer_excludes`` (a reply holding any one of these fails, like
"I can't"), ``answer_cites`` (the reply must name where it came from with one of these, like
"release notes"), ``max_rounds`` (default: as many as chat gives that message).

``evals/hustle_tasks.json`` holds the asks where June used to give up (``--tasks evals/hustle_tasks.json``).
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import datetime as dt
import json
import re
import statistics
import sys
import time
import unicodedata
from pathlib import Path

from june_server import brain

HERE = Path(__file__).resolve().parent
DEFAULT_TASKS = HERE / "bakeoff_tasks.json"
SCHEMAS = {tool["function"]["name"]: tool["function"].get("parameters") or {} for tool in brain.TOOLS}

_TYPES = {
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
    "object": dict,
    "array": list,
}


# --- tasks -------------------------------------------------------------------------------


class TaskFileError(ValueError):
    pass


@dataclasses.dataclass
class Task:
    id: str
    prompt: str
    expect_tools: dict[str, list[str]]
    results: dict[str, str]
    answer_contains: list[str]
    tools: list[str] | None
    forbid_tools: list[str]
    max_rounds: int
    answer_excludes: list[str] = dataclasses.field(default_factory=list)
    answer_cites: list[str] = dataclasses.field(default_factory=list)


def _check_names(names, where: str) -> None:
    for name in names:
        if name not in SCHEMAS:
            raise TaskFileError(f"{where}: June has no tool called {name!r}")


def load_tasks(path: Path) -> list[Task]:
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError:
        raise TaskFileError(f"{path} is not JSON") from None
    if not isinstance(rows, list) or not rows:
        raise TaskFileError(f"{path} must hold a list of tasks")
    tasks, seen = [], set()
    for number, row in enumerate(rows, start=1):
        where = f"{path}, task {number}"
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("prompt"), str):
            raise TaskFileError(f"{where}: needs id and prompt, as text")
        if row["id"] in seen:
            raise TaskFileError(f"{where}: id {row['id']!r} is used twice")
        seen.add(row["id"])
        expect = row.get("expect_tools", {})
        if isinstance(expect, list):  # a bare list of names means no words to check
            expect = {name: [] for name in expect}
        if not isinstance(expect, dict) or not all(isinstance(words, list) and all(isinstance(w, str) for w in words) for words in expect.values()):
            raise TaskFileError(f"{where}: expect_tools maps a tool name to a list of words")
        results = row.get("results", {})
        if not isinstance(results, dict) or not all(isinstance(value, str) for value in results.values()):
            raise TaskFileError(f"{where}: results maps a tool name to the text it returns")
        tools = row.get("tools")
        forbid = row.get("forbid_tools", [])
        _check_names([*expect, *results, *(tools or []), *forbid], where)
        contains = row.get("answer_contains", [])
        if not isinstance(contains, list) or not all(isinstance(item, str) for item in contains):
            raise TaskFileError(f"{where}: answer_contains is a list of text")
        excludes = row.get("answer_excludes", [])
        if not isinstance(excludes, list) or not all(isinstance(item, str) for item in excludes):
            raise TaskFileError(f"{where}: answer_excludes is a list of text")
        cites = row.get("answer_cites", [])
        if not isinstance(cites, list) or not all(isinstance(item, str) for item in cites):
            raise TaskFileError(f"{where}: answer_cites is a list of text")
        rounds = int(row.get("max_rounds", brain.rounds_for(row["prompt"])))
        tasks.append(Task(row["id"], row["prompt"], {k: v for k, v in expect.items()}, results, contains, tools, forbid, rounds, excludes, cites))
    return tasks


# --- checking a tool call ------------------------------------------------------------------


def schema_problems(schema: dict, value, path: str = "arguments") -> list[str]:
    """What is wrong with ``value`` for a JSON schema of the kind ``brain.TOOLS`` uses (empty if it fits)."""
    kind = schema.get("type")
    if kind:
        expected = _TYPES[kind]
        # bool is an int in Python, but never what a schema means by a number
        if not isinstance(value, expected) or (isinstance(value, bool) and kind in ("integer", "number")):
            return [f"{path} should be {kind}"]
    problems = []
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path} should be one of {', '.join(map(str, schema['enum']))}")
    if kind == "object":
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                problems.append(f"{path}.{name} is missing")
        for name, item in value.items():
            if name not in properties:
                problems.append(f"{path}.{name} is not a field of this tool")
            else:
                problems += schema_problems(properties[name], item, f"{path}.{name}")
    return problems


def check_call(call: dict) -> tuple[bool, bool, list[str], dict]:
    """(valid, fits the schema, what is wrong, the parsed arguments) for one tool call a model made."""
    function = call.get("function") or {}
    name = function.get("name", "")
    if name not in SCHEMAS:
        return False, False, [f"no tool called {name!r}"], {}
    raw = function.get("arguments", "")
    try:
        arguments = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return False, False, ["the arguments are not JSON"], {}
    if not isinstance(arguments, dict):
        return False, False, ["the arguments are not a JSON object"], {}
    problems = schema_problems(SCHEMAS[name], arguments)
    return True, not problems, problems, arguments


# --- one task -------------------------------------------------------------------------------


@dataclasses.dataclass
class Outcome:
    task: str
    finished: bool
    calls: int = 0
    valid: int = 0
    fitting: int = 0
    why: list[str] = dataclasses.field(default_factory=list)
    reply: str = ""
    first_word: list[float] = dataclasses.field(default_factory=list)  # seconds, one per turn that wrote text
    speeds: list[float] = dataclasses.field(default_factory=list)  # words per second, one per such turn
    error: str | None = None


class FakeTools:
    """Answers a task's tool calls from the task's own script. Nothing real is touched."""

    def __init__(self, task: Task) -> None:
        self.task = task

    def run(self, name: str, arguments: dict) -> str:
        return self.task.results.get(name, "Done.")


async def run_task(model, task: Task, *, soul: str = "", today: dt.date | None = None) -> Outcome:
    today = today or dt.date.today()
    offered = [tool for tool in brain.TOOLS if task.tools is None or tool["function"]["name"] in task.tools]
    # A task's prompt stands for the owner's own message, so it gets what chat gives it (a long one, its list of asks).
    system = brain.system_prompt(soul, today, [], message=task.prompt, skills=[], their_words=True)
    messages = [{"role": "system", "content": system}, *brain.conversation([], task.prompt)]
    outcome = Outcome(task.id, False)
    fake = FakeTools(task)
    seen: dict[str, list[dict]] = {}  # tool name -> arguments of each call that fit the schema: only these count
    tried: set[str] = set()  # every tool name asked for, however badly: a forbidden tool called wrongly is still called
    for _ in range(task.max_rounds):
        started = time.perf_counter()
        first = last = None
        words = 0
        message = None
        try:
            async for kind, piece in model.turn(messages, offered):
                if kind == "text":
                    if first is None:
                        first = time.perf_counter()
                    last = time.perf_counter()
                    words += len(piece.split())
                else:
                    message = piece
        except brain.ModelError as problem:
            outcome.error = str(problem)
            return outcome
        if first is not None and brain.tidy(message["content"]):
            outcome.first_word.append(first - started)
            if last - first > 0 and words > 1:
                outcome.speeds.append(words / (last - first))
        messages.append(message)
        calls = message.get("tool_calls") or []
        if not calls:
            outcome.reply = brain.tidy(message.get("content") or "")
            break
        for call in calls:
            outcome.calls += 1
            valid, fits, problems, arguments = check_call(call)
            outcome.valid += valid
            outcome.fitting += fits
            name = call.get("function", {}).get("name", "")
            tried.add(name)
            if fits:
                seen.setdefault(name, []).append(arguments)
            outcome.why += [f"{name or '?'}: {problem}" for problem in problems]
            # A call that doesn't fit gets an error back, as June's own tool handler would give, not a made-up success.
            content = fake.run(name, arguments) if fits else f"Error: {'; '.join(problems)}"
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": content})
    else:
        outcome.why.append(f"no final reply after {task.max_rounds} rounds")
    outcome.finished = settled(task, outcome, seen, tried)
    return outcome


def plain(text: str) -> str:
    """Text as the checks compare it: lower case, curly quotes made straight, and every kind of space (a no-break or
    narrow no-break space between "14" and "March" is common in real model output) made one plain space."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.translate({0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"'})
    return re.sub(r"\s+", " ", text)  # runs of space become one, but the ends stay: a task may ask for "150 "


def argument_leaves(value) -> list[str]:
    """Every field name and every scalar value of a call's arguments, one by one, decoded (no JSON escapes, so a quote
    or a tab in a value is the character itself) and made plain. A required text must be inside one of them: two
    list items or two fields side by side ("Alex", "Kim") never make one text ("Alex Kim")."""
    if isinstance(value, dict):
        return [leaf for key, item in value.items() for leaf in [plain(str(key)), *argument_leaves(item)]]
    if isinstance(value, list):
        return [leaf for item in value for leaf in argument_leaves(item)]
    return [plain(value if isinstance(value, str) else json.dumps(value))]


def settled(task: Task, outcome: Outcome, seen: dict[str, list[dict]], tried: set[str]) -> bool:
    """Did the task get done: the tools it needs called (with arguments that fit) and with the words it needs, nothing
    forbidden even by a bad call, a reply that says it."""
    ok = bool(outcome.reply)
    if not ok and not any("no final reply" in why for why in outcome.why):
        outcome.why.append("the model ended without a reply")
    for name in task.forbid_tools:
        if name in tried:
            outcome.why.append(f"called {name}, which this task forbids")
            ok = False
    for name, words in task.expect_tools.items():
        tried = [argument_leaves(arguments) for arguments in seen.get(name, [])]
        if not tried:
            outcome.why.append(f"never called {name} with arguments that fit")
            ok = False
        elif words and not any(all(any(plain(word) in leaf for leaf in leaves) for word in words) for leaves in tried):
            outcome.why.append(f"{name} was called without {', '.join(words)}")
            ok = False
    if task.answer_contains and not any(plain(item) in plain(outcome.reply) for item in task.answer_contains):
        outcome.why.append("the reply does not say " + " or ".join(repr(item) for item in task.answer_contains))
        ok = False
    if task.answer_cites and not any(plain(item) in plain(outcome.reply) for item in task.answer_cites):
        outcome.why.append("the reply doesn't say where it came from (" + " or ".join(repr(item) for item in task.answer_cites) + ")")
        ok = False
    said = [item for item in task.answer_excludes if plain(item) in plain(outcome.reply)]
    if said:
        outcome.why.append("the reply says " + " and ".join(repr(item) for item in said))
        ok = False
    return ok


# --- all models ----------------------------------------------------------------------------


def summarize(outcomes: list[Outcome]) -> dict:
    first = [seconds for o in outcomes for seconds in o.first_word]
    speeds = [speed for o in outcomes for speed in o.speeds]
    calls = sum(o.calls for o in outcomes)
    return {
        "tasks": len(outcomes),
        "finished": sum(o.finished for o in outcomes),
        "calls": calls,
        "valid_calls": sum(o.valid for o in outcomes),
        "fitting_calls": sum(o.fitting for o in outcomes),
        "seconds_to_first_word": round(statistics.median(first), 2) if first else None,
        "words_per_second": round(statistics.median(speeds), 1) if speeds else None,
        "errors": sum(1 for o in outcomes if o.error),
    }


async def run_model(base_url: str, name: str, tasks: list[Task], *, soul: str, today: dt.date, timeout: float, effort: str, progress=None) -> dict:
    model = brain.LocalModel(base_url, name, timeout=timeout, effort=effort)
    outcomes = []
    for task in tasks:
        outcome = await run_task(model, task, soul=soul, today=today)
        outcomes.append(outcome)
        if progress:
            progress(name, outcome)
    return {"model": name, "summary": summarize(outcomes), "tasks": [dataclasses.asdict(o) for o in outcomes]}


def render_table(models: list[dict]) -> str:
    head = ["model", "valid calls", "fit schema", "tasks done", "first word (s)", "words/s"]
    rows = [head]
    for entry in models:
        s = entry["summary"]
        rows.append(
            [
                entry["model"],
                f"{s['valid_calls']}/{s['calls']}",
                f"{s['fitting_calls']}/{s['calls']}",
                f"{s['finished']}/{s['tasks']}",
                "-" if s["seconds_to_first_word"] is None else f"{s['seconds_to_first_word']:.2f}",
                "-" if s["words_per_second"] is None else f"{s['words_per_second']:.1f}",
            ]
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(head))]
    lines = []
    for number, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(widths[0]) if i == 0 else cell.rjust(widths[i]) for i, cell in enumerate(row)))
        if number == 0:
            lines.append("  ".join("-" * width for width in widths))
    for entry in models:
        lines += [f"{entry['model']}: {o['error']}" for o in entry["tasks"] if o["error"]][:3]
    return "\n".join(lines)


def new_report(folder: Path, stem: str, text: str) -> Path:
    """Write a report to a file that did not exist: ``stem.json``, or ``stem-2.json`` and so on when
    another run finished in the same second."""
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(1, 10_000):
        path = folder / (f"{stem}.json" if number == 1 else f"{stem}-{number}.json")
        try:
            with path.open("x", encoding="utf-8") as handle:  # "x": never replaces a file
                handle.write(text)
        except FileExistsError:
            continue
        return path
    raise SystemExit(f"Could not find a free file name for {stem} in {folder}.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run scripted tasks with June's tools against candidate models.")
    parser.add_argument("--base-url", required=True, help="an OpenAI-compatible address, like http://127.0.0.1:1234/v1")
    parser.add_argument("--models", required=True, type=lambda text: [part.strip() for part in text.split(",") if part.strip()], help="model ids, separated by commas")
    parser.add_argument("--tasks", type=Path, default=DEFAULT_TASKS, help="the tasks file (default: evals/bakeoff_tasks.json)")
    parser.add_argument("--soul", type=Path, help="a file with the personality text to put first in the prompt (default: none)")
    parser.add_argument("--today", type=dt.date.fromisoformat, default=None, help="the date put in the prompt, YYYY-MM-DD (default: today)")
    parser.add_argument("--effort", default="medium", help="reasoning effort sent with each request (default medium, what chat uses)")
    parser.add_argument("--timeout", type=float, default=300.0, help="seconds to wait on the model server for one turn")
    parser.add_argument("--only", help="run only the tasks whose id has this text in it")
    parser.add_argument("--out", type=Path, help="where to write the JSON, replacing any file there (default: a new bakeoff-<time>.json in the current folder)")
    parser.add_argument("--quiet", action="store_true", help="no line per task")
    args = parser.parse_args(argv)
    args.today = args.today or dt.date.today()
    return args


async def run(args) -> dict:
    tasks = load_tasks(args.tasks)
    if args.only:
        tasks = [task for task in tasks if args.only in task.id]
        if not tasks:
            raise SystemExit(f"No task has {args.only!r} in its id.")
    soul = args.soul.read_text(encoding="utf-8") if args.soul else ""
    progress = None
    if not args.quiet:

        def progress(model: str, outcome: Outcome) -> None:
            print(f"  {model:24} {outcome.task:24} {'done' if outcome.finished else 'FAILED'}  {'; '.join(outcome.why[:2]) or outcome.error or ''}", file=sys.stderr)

    models = [
        await run_model(args.base_url, name, tasks, soul=soul, today=args.today, timeout=args.timeout, effort=args.effort, progress=progress)
        for name in args.models
    ]
    return {
        "when": dt.datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "today": args.today.isoformat(),
        "tasks_file": args.tasks.name,
        "models": models,
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = asyncio.run(run(args))
    except TaskFileError as problem:
        raise SystemExit(str(problem)) from None
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        out = args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        out = new_report(Path("."), f"bakeoff-{dt.datetime.now():%Y-%m-%dT%H%M%S}", text)
    print(render_table(report["models"]))
    print(f"\nWritten to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

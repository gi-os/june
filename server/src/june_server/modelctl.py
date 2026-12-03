"""``june models``: see, choose, measure and fetch the models June thinks with.

    june models list            what the runtime has, what June uses, license, size, and whether it fits
    june models use ID [--fast] check the runtime answers with that model, then save it in the config
    june models test [ID ...]   run a quick set of June's own tool tasks and print how the model did
    june models pull ID         fetch a model through the runtime, or print the command that does

Nothing here downloads a model unless you ask for ``pull`` and answer yes, and then only through the runtime's own
command. The speeds ``test`` prints are saved, and ``/status`` shows them to the phone.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import importlib.util
import ipaddress
import json
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from . import brain, tomlwrite
from .catalog import (
    UNKNOWN,
    Catalog,
    CatalogError,
    Entry,
    context_for,
    fit,
    llama_command,
    load,
    memory_gb,
    size_text,
)
from .config import GpuSettings
from .home import View, load_view, resolve_config
from .probe import BAKEOFF_FOLDER, Seen, look_at
from .wizard import LEMONADE, LLAMACPP, runtime_of

# A quick set: a lookup, a save, a command, no tool at all and a two-step job. The full file has more.
QUICK_TASKS = ("lookup-birthday", "remember-fact", "disk-space", "no-tool-needed", "two-steps")
SERVER_FOLDER = Path(__file__).resolve().parents[2]
BAKEOFF_PATHS = (SERVER_FOLDER / "evals" / "bakeoff.py", Path(__file__).with_name("evals") / "bakeoff.py")
OPEN_HELP = "the license is not on June's list of open ones"

Say = Callable[[str], None]


class Problem(Exception):
    """Something to tell the person running the command, in plain words."""


def _config(explicit: Path | None) -> View:
    path = resolve_config(explicit)
    if path is None or not path.is_file():
        raise Problem("There is no June config yet. Run june setup first.")
    try:
        return load_view(path)
    except ValueError as problem:
        raise Problem(str(problem)) from None


def _gpu(view: View) -> tuple[str, str, str]:
    """(address of the model runtime, main model, fast model) as the server reads them."""
    gpu, defaults = view.gpu, GpuSettings()
    main = str(gpu.get("main_model") or defaults.main_model)
    return str(gpu.get("base_url") or ""), main, str(gpu.get("fast_model") or main)


def _need_runtime(view: View) -> tuple[str, str, str]:
    base_url, main, fast = _gpu(view)
    if not base_url:
        raise Problem("No model server is set in the config. Run june setup and pick a model server.")
    return base_url, main, fast


def _why_not_answering(seen: Seen, base_url: str) -> str:
    if seen.state == "loading":
        return f"The model server at {base_url} is still loading its model. Wait a moment and try again."
    if seen.state == "needs key":
        return f"The model server at {base_url} asks for an API key, and June does not send one to it yet."
    return f"The model server at {base_url} does not answer. Start it first (see server/docs/models.md)."


# --- list ------------------------------------------------------------------------------------


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = []
    for number, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
        if number == 0:
            lines.append("  ".join("-" * width for width in widths))
    return lines


def list_models(view: View, catalog: Catalog, total: float | None, say: Say, *, look=look_at) -> int:
    base_url, main, fast = _gpu(view)
    seen = look(base_url, timeout=5.0) if base_url else None
    if seen is None:
        say("Model server: not set in the config.")
    elif seen.models is None:
        say(f"Model server: {base_url} does not answer.")
    else:
        say(f"Model server: {base_url} ({runtime_of(base_url).name}) answers with {len(seen.models)} model{'' if len(seen.models) == 1 else 's'}.")
    say(f"Memory: {total:g} GB on this computer." if total else "Memory: could not be read on this computer.")
    say("")

    served = list(seen.models or []) if seen else []
    order = [*served, *(name for name in (main, fast) if name not in served)]
    order = list(dict.fromkeys(order))
    known = {catalog.find(name).id for name in order if catalog.find(name)}
    rows = [["model", "runtime", "June uses", "license", "size", "memory", "fits"]]
    for name in order:
        entry = catalog.find(name)
        uses = ", ".join(role for role, wanted in (("main", main), ("fast", fast)) if wanted == name)
        rows.append(_row(name, entry, catalog, total, has="yes" if name in served else "no", uses=uses or "-"))
    for entry in catalog.entries:
        if entry.id not in known:
            rows.append(_row(entry.id, entry, catalog, total, has="no", uses="-"))
    for line in _table(rows):
        say(line)
    say("")
    say("License is what the model's own page said when June's list was last checked "
        f"({catalog.checked}). \"memory\" is the least that runs it with the context June needs ({catalog.context_tokens:,} tokens).")
    say("Choose one with: june models use ID    Fetch one with: june models pull ID")
    return 0


def _row(name: str, entry: Entry | None, catalog: Catalog, total: float | None, *, has: str, uses: str) -> list[str]:
    if entry is None:
        return [name, has, uses, "unknown", "unknown", "unknown", UNKNOWN]
    memory = "unknown" if entry.least_memory_gb is None else f"{entry.least_memory_gb:g} GB"
    return [name, has, uses, entry.license, size_text(entry.size_gb), memory, fit(entry, total, catalog)]


# --- use -------------------------------------------------------------------------------------


async def _say_hello(base_url: str, model: str) -> None:
    local = brain.LocalModel(base_url, model, timeout=120.0)
    async for _ in local.turn([{"role": "user", "content": "Say hello in one word."}], None, max_tokens=64):
        pass


def check_model(base_url: str, model: str, *, look=look_at, hello=_say_hello) -> None:
    """Raise ``Problem`` unless the runtime is up, lists this model and answers a chat with it."""
    seen = look(base_url, timeout=5.0)
    if seen.models is None:
        raise Problem(_why_not_answering(seen, base_url))
    if model not in seen.models:
        have = ", ".join(seen.models[:8]) or "no models"
        extra = "llama-server serves one model: start it with --alias " + model + "." if runtime_of(base_url) is LLAMACPP else "Fetch it first: june models pull " + model
        raise Problem(f"The model server does not have {model}. It has: {have}. {extra}")
    try:
        asyncio.run(hello(base_url, model))
    except brain.ModelError as problem:
        raise Problem(f"The model server did not answer a chat with {model}: {problem}") from None


def use_model(view: View, model: str, fast: bool, say: Say, *, look=look_at, hello=_say_hello) -> int:
    base_url, _, _ = _need_runtime(view)
    check_model(base_url, model, look=look, hello=hello)
    key = "fast_model" if fast else "main_model"
    try:
        tomlwrite.update_file(view.path, {"machines": {"gpu": {key: model}}})  # the writer `june setup` uses
    except (ValueError, OSError) as problem:
        raise Problem(f"Could not write {view.path}: {getattr(problem, 'strerror', None) or problem}") from None
    say(f"The {'fast' if fast else 'main'} model is now {model}. Saved in {view.path}.")
    say("Restart June to use it: june restart")
    return 0


# --- test ------------------------------------------------------------------------------------


def load_bakeoff():
    """The bake-off script. A checkout has it in ``evals/``; an installed copy carries it inside the package."""
    if "bakeoff" in sys.modules:
        return sys.modules["bakeoff"]
    path = next((p for p in BAKEOFF_PATHS if p.is_file()), None)
    if path is None:
        raise Problem("The bake-off is not in this copy of June. Run it from a checkout: cd server && uv run june models test")
    spec = importlib.util.spec_from_file_location("bakeoff", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["bakeoff"] = module
    spec.loader.exec_module(module)
    return module


def test_models(view: View, names: list[str], full: bool, timeout: float, say: Say, *, look=look_at) -> int:
    base_url, main, fast = _need_runtime(view)
    seen = look(base_url, timeout=5.0)
    if seen.models is None:
        raise Problem(_why_not_answering(seen, base_url))
    names = names or list(dict.fromkeys([main, fast]))
    missing = [name for name in names if name not in seen.models]
    if missing:
        raise Problem(f"The model server does not have {', '.join(missing)}. It has: {', '.join(seen.models[:8]) or 'no models'}.")
    bakeoff = load_bakeoff()
    try:
        tasks = bakeoff.load_tasks(bakeoff.DEFAULT_TASKS)
    except bakeoff.TaskFileError as problem:
        raise Problem(str(problem)) from None
    if not full:
        tasks = [task for task in tasks if task.id in QUICK_TASKS]
    say(f"Running {len(tasks)} of June's tool tasks on {len(names)} model{'' if len(names) == 1 else 's'}. This can take a few minutes.")
    today = dt.date.today()

    def progress(model: str, outcome) -> None:
        say(f"  {model}: {outcome.task} {'done' if outcome.finished else 'not done'}")

    async def go() -> list[dict]:
        return [await bakeoff.run_model(base_url, name, tasks, soul="", today=today, timeout=timeout, effort="medium", progress=progress) for name in names]

    entries = asyncio.run(go())
    say("")
    for entry in entries:
        for line in describe(entry):
            say(line)
    folder = view.data_dir / BAKEOFF_FOLDER
    slim = [
        {
            "model": e["model"],
            "summary": e["summary"],
            "tasks": [{"task": t["task"], "finished": t["finished"], "why": t["why"][:3], "error": t["error"]} for t in e["tasks"]],
        }
        for e in entries
    ]
    report = {
        "kind": "june-models-test",
        "version": 1,
        "when": dt.datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "date": today.isoformat(),
        "tasks_file": bakeoff.DEFAULT_TASKS.name,
        "quick": not full,
        "models": slim,
    }
    try:
        saved = bakeoff.new_report(folder, f"test-{dt.datetime.now():%Y-%m-%dT%H%M%S}", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        say(f"Saved in {saved}. The phone shows these speeds once a model has tried 10 tasks.")
    except OSError as problem:
        say(f"Could not save the result: {problem.strerror or problem}.")
    return 0


def describe(entry: dict) -> list[str]:
    s = entry["summary"]
    lines = [entry["model"]]
    if s["calls"]:
        lines.append(f"  valid tool calls   {s['valid_calls']} of {s['calls']}")
    else:
        lines.append("  valid tool calls   none made")
    lines.append(f"  tasks done         {s['finished']} of {s['tasks']}")
    lines.append("  first word         " + ("not measured" if s["seconds_to_first_word"] is None else f"{s['seconds_to_first_word']:.1f} seconds"))
    lines.append("  speed              " + ("not measured" if s["words_per_second"] is None else f"{s['words_per_second']:.1f} words per second"))
    errors = [t["error"] for t in entry["tasks"] if t["error"]]
    if errors:
        lines.append(f"  errors             {len(errors)}, the first: {errors[0]}")
    return lines


# --- pull ------------------------------------------------------------------------------------


def _is_this_computer(base_url: str) -> bool:
    """True when the address points at this computer: localhost, a loopback address, or an address of its own."""
    host = (urlparse(base_url).hostname or "").casefold()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False  # a name June cannot place: treat it as another computer
    if address.is_loopback:
        return True
    # An address on one of this computer's own network interfaces: it can be bound here, another computer's cannot.
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.bind((host, 0))
        return True
    except OSError:
        return False


def _repo_name(name: str) -> bool:
    owner, _, repo = name.partition("/")
    return bool(owner and repo and "/" not in repo and " " not in name)


def pull_model(
    view: View,
    catalog: Catalog,
    name: str,
    total: float | None,
    say: Say,
    *,
    accept_license: bool,
    yes: bool,
    ask: Callable[[str], str] = input,
    program: Callable = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> int:
    base_url, _, _ = _need_runtime(view)
    entry = catalog.find(name)
    if entry is None and not _repo_name(name):
        raise Problem(f"June does not know a model called {name}. Run june models list, or give a Hugging Face name like owner/model.")
    license_name = entry.license if entry else None
    if not (license_name and catalog.is_open(license_name)) and not accept_license:
        what = f"{name} has the license {license_name}" if license_name else f"June does not know the license of {name}"
        raise Problem(
            f"{what}, and {OPEN_HELP}. Read the license on the model's own page, then add --accept-license if you accept it. "
            "June's list of open licenses: " + ", ".join(catalog.open_licenses) + "."
        )
    repo = (entry.lemonade if entry else name) if runtime_of(base_url) is LEMONADE else (entry.llamacpp if entry else name)
    shown = entry.id if entry else name
    say(f"{shown}: license {license_name or 'unknown'}, download about {size_text(entry.size_gb if entry else None)}.")
    if entry and entry.least_memory_gb is not None:
        say(f"It needs about {entry.least_memory_gb:g} GB of memory with June's context. This computer: {fit(entry, total, catalog)}" + (f" ({total:g} GB)." if total else "."))
    if repo is None:
        raise Problem(f"No download of {shown} that June has checked. Look for a GGUF of it on its Hugging Face page, then use that name.")

    runtime = runtime_of(base_url)
    if runtime is LEMONADE:
        if not _is_this_computer(base_url):
            # The lemonade program here would fill this computer's own Lemonade, not the one June is set to use.
            say("Lemonade runs on another computer. Run this there:")
            say(f"  lemonade pull {repo}")
            say("Then run june models use NAME here.")
            return 0
        if not which("lemonade"):
            say("The lemonade program is not on this computer. Run this where Lemonade is installed:")
            say(f"  lemonade pull {repo}")
            return 0
        if not yes and ask(f"Download {shown} through Lemonade? [y/N]: ").strip().lower() not in ("y", "yes"):
            say("Nothing was downloaded.")
            return 0
        done = program(["lemonade", "pull", repo])
        if done.returncode:
            raise Problem(f"lemonade pull stopped with code {done.returncode}.")
        say("Done. Run june models list to see the name Lemonade gave it, then june models use NAME.")
        return 0
    if runtime is LLAMACPP:
        sized = context_for(entry, total, catalog) if entry and total else None
        context, slots = sized or (catalog.context_tokens, 2)
        say("llama-server fetches a model when it starts, so there is nothing to download first. Start it with:")
        say("  " + (llama_command(entry, context=context, slots=slots) if entry and entry.llamacpp else f"llama-server -hf {repo} --alias NAME --jinja -c {context} -np {slots} --cache-reuse 256 --host 127.0.0.1 --port 9931"))
        say("The first start downloads the model and keeps it. Then: june models use " + shown)
        return 0
    say(f"June cannot fetch models for {runtime.name}. Get {shown} in its own app or command, then run: june models use NAME")
    return 0


# --- the command -----------------------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="june models", description="See, choose, measure and fetch the models June thinks with.")
    top.add_argument("--config", type=Path, help="settings file (default: found like the server finds it)")
    sub = top.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="the models the runtime has, which June uses, license, size and whether they fit")
    use = sub.add_parser("use", help="check the runtime answers with a model, then save it as June's model")
    use.add_argument("id")
    use.add_argument("--fast", action="store_true", help="set the fast model (calls and check-ins) instead of the main one")
    test = sub.add_parser("test", help="run June's tool tasks on a model: valid tool calls, seconds to first word, words per second")
    test.add_argument("ids", nargs="*", metavar="id", help="models to test (default: the main and fast models)")
    test.add_argument("--full", action="store_true", help="run every task, not the quick set")
    test.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for one answer (default 300)")
    pull = sub.add_parser("pull", help="fetch a model through the runtime, or print the command that does")
    pull.add_argument("id")
    pull.add_argument("--yes", action="store_true", help="do not ask before downloading")
    pull.add_argument("--accept-license", action="store_true", help="fetch a model whose license is not on June's list of open ones, after you read it")
    return top


def run(argv: list[str], *, say: Say = print, ask: Callable[[str], str] = input) -> int:
    args = parser().parse_args(argv)
    try:
        view = _config(args.config)
        catalog = load()
        if args.action == "list":
            return list_models(view, catalog, memory_gb(), say)
        if args.action == "use":
            return use_model(view, args.id, args.fast, say)
        if args.action == "test":
            return test_models(view, args.ids, args.full, args.timeout, say)
        return pull_model(view, catalog, args.id, memory_gb(), say, accept_license=args.accept_license, yes=args.yes, ask=ask)
    except (Problem, CatalogError) as problem:
        print(f"june models: {problem}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nStopped.", file=sys.stderr)
        return 1

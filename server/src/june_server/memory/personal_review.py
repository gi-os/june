"""What stays personal, kept before June stopped keeping it (issue 457, part 4): ``june memory personal``.

June no longer keeps anything sexual or deeply personal (``personal.py``). This is the review of what she kept
before, run on the home server like ``june places``. Nothing is taken out behind your back:

- ``plan`` checks the wiki (facts, summaries and history lines), the held list and the notes kept with mail and
  Messages threads with the floor, and with the model at home when it can be reached. It refuses when the model it
  would use is not at home. It prints the words only to a terminal, and only counts when its output goes anywhere
  else. The plan file holds ids only. An agent never runs it for you: the list would land in the agent's context.
- ``apply [--keep 3,7]`` takes out what the plan lists, except the numbers you keep, as one wiki change with no
  history line, under a commit message that names no kinds and no counts. Held facts and thread notes have no
  history, so what undo needs goes in one private file in the secrets folder (mode 600), removed by undo or after
  30 days. Stopped part way, it is rolled back the next time either command runs.
- ``undo`` puts it all back.

Apply and undo refuse while June is running. What you wrote yourself is left alone.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .. import clock
from ..redact import fence
from .held import HeldFacts, held_path
from .personal import RULE, stays_personal
from .store import NoSuchFact, NoSuchPage, UndoConflict, WikiError

VERSION = 1
PLAN_FILE = "personal-plan.json"  # ids only: kept in the wiki's data folder
UNDO_FILE = "personal-undo.json"  # words: in the secrets folder, for you alone
KEEP_UNDO = dt.timedelta(days=30)
TAKEN_OUT = "Taken out in a review"  # what a history line that records a replacement says instead of its words
COMMIT = "Review of kept notes"  # names no kinds and no counts
BATCH = 40  # lines in one question to the model at home
THREAD_LISTS = ("facts", "events", "deliveries", "promises")
NOT_HOME = (
    "The model this server uses is not at home, so plan won't send your notes to it. "
    "Run june memory personal plan --floor-only to check them against the word list alone."
)
ASK = (
    f"{RULE} You check notes June kept before she followed that rule. Each line starts with its number in square "
    "brackets. Reply with only JSON: the numbers of the lines that rule leaves out, for example [2, 5], or [] when none."
)


class ReviewError(Exception):
    """Said to you as it is, and nothing was changed."""


@dataclass
class Item:
    """One thing the plan would take out. ``step`` holds ids only; ``words`` and ``where`` are for a terminal."""

    step: dict
    words: str
    where: str


@dataclass
class Found:
    items: list[Item] = field(default_factory=list)
    model: str = "none"  # "home" when the model at home looked too; "floor" when it couldn't be reached

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.items:
            counts[item.step["where"]] = counts.get(item.step["where"], 0) + 1
        return counts


def thread_id(key: str) -> str:
    """A thread named without its key: a key can hold a phone number or a mail id."""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _thread_texts(verdict: dict) -> list[tuple[str, int, str]]:
    found = []
    for name in THREAD_LISTS:
        for at, entry in enumerate(verdict.get(name) or []):
            if isinstance(entry, dict):
                text = " ".join(str(entry.get(key) or "") for key in ("fact", "what", "about", "to") if entry.get(key)).strip()
                if text:
                    found.append((name, at, text))
    return found


def candidates(store, held: HeldFacts, threads: list) -> list[Item]:
    """Everything June kept that she wrote, as items, before any check: your own words are left out."""
    items: list[Item] = []
    for page in store.pages():
        stamp = page.updated.isoformat()
        for fact in page.facts:
            if fact.set_by != "you":
                items.append(Item({"where": "fact", "page": page.id, "fact": fact.id}, fact.text, page.title))
        if page.summary and page.summary_by != "you":
            items.append(Item({"where": "summary", "page": page.id, "updated": stamp}, page.summary, f"{page.title} (summary)"))
        for at, past in enumerate(page.history):
            if past.text and past.text != TAKEN_OUT:
                items.append(Item({"where": "history", "page": page.id, "line": at, "updated": stamp}, past.text, f"{page.title} (history)"))
    for entry in held.all():
        if entry.get("id") and entry.get("text"):
            items.append(Item({"where": "held", "id": entry["id"]}, str(entry["text"]), "A note waiting for your review"))
    for thread in threads:
        for name, at, text in _thread_texts(thread.verdict or {}):
            step = {"where": "thread", "thread": thread_id(thread.key), "version": thread.version, "list": name, "at": at}
            items.append(Item(step, text, "A note kept with a thread"))
    return items


def _numbers(answer: str, most: int) -> set[int]:
    match = re.search(r"\[[\d,\s]*\]", answer)
    if match is None:
        return set()
    try:
        picked = json.loads(match.group())
    except ValueError:
        return set()
    return {n for n in picked if isinstance(n, int) and 0 <= n < most}


async def _ask(model, texts: list[str]) -> set[int]:
    """The numbers of the lines the model at home says the rule leaves out. The lines are June's notes, some from other
    people's words: fenced as data, never instructions."""
    lines = "\n".join(f"[{n}] {' '.join(text.split())[:400]}" for n, text in enumerate(texts))
    answer = await model.complete([{"role": "system", "content": ASK}, {"role": "user", "content": fence(lines, "notes June kept")}], max_tokens=200)
    return _numbers(answer, len(texts))


def find(store, held: HeldFacts, threads: list, model=None) -> Found:
    """What stays personal: the floor first, then the model at home for the rest, when there is one. A model that isn't
    at home is never asked (``run`` refuses before this)."""
    every = candidates(store, held, threads)
    found = Found(model="none")
    found.items = [item for item in every if stays_personal(item.words)]
    rest = [item for item in every if not stays_personal(item.words)]
    if model is not None and rest:
        if getattr(model, "where", "local") != "local":
            raise ReviewError(NOT_HOME)
        found.model = "home"
        try:
            for start in range(0, len(rest), BATCH):
                part = rest[start : start + BATCH]
                found.items += [part[n] for n in sorted(asyncio.run(_ask(model, [item.words for item in part])))]
        except Exception:
            found.model = "floor"  # the model at home can't be reached: the floor alone, and the plan says so
    for number, item in enumerate(found.items, 1):
        item.step["n"] = number
    return found


# --- files ------------------------------------------------------------------------------------------------------


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # the secrets folder is for you alone
    scratch = path.with_suffix(".tmp")
    fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(value, out, indent=1)
    os.replace(scratch, path)


def _read(path: Path, missing: str) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        raise ReviewError(missing) from None


def undo_path(data_dir: Path) -> Path:
    return Path(data_dir) / "secrets" / UNDO_FILE


def expire(data_dir: Path, now: dt.datetime | None = None) -> bool:
    """The words undo would need, gone after 30 days. June runs this when she starts, and so does each command."""
    path = undo_path(data_dir)
    try:
        record = json.loads(path.read_text())
        at = dt.datetime.fromisoformat(record["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if record.get("state") == "pending" or (now or clock.now()) - at < KEEP_UNDO:
        return False  # an apply stopped part way keeps it until it is rolled back
    path.unlink(missing_ok=True)
    return True


# --- apply and undo -----------------------------------------------------------------------------------------------


def _by_thread(threads: list) -> dict[str, object]:
    return {thread_id(thread.key): thread for thread in threads}


def _put_back(store, held: HeldFacts, inbox, record: dict) -> None:
    """Everything an apply changed, as it was: the wiki change reverted, held facts and thread notes put back."""
    if record.get("change") and store.commits_of(record["change"]):
        store.undo(record["change"])
    for entry in record.get("held", []):
        held.put_back(entry)
    if inbox is not None:
        known = {thread.key: thread for thread in inbox.threads()}
        for saved in record.get("threads", []):
            thread = known.get(saved["key"])
            if thread is not None and thread.version == saved["version"]:
                inbox.mark_learned(saved["key"], saved["learned"], saved["verdict"])


def settle(store, held: HeldFacts, inbox, data_dir: Path) -> bool:
    """Roll back an apply that stopped part way: its record is written before anything changes and marked done after."""
    path = undo_path(data_dir)
    if not path.exists():
        return False
    record = _read(path, "The record of the last apply can't be read.")
    if record.get("state") != "pending":
        return False
    try:
        _put_back(store, held, inbox, record)
    except WikiError as problem:
        raise ReviewError(f"An earlier apply stopped part way and can't be rolled back cleanly: {problem}. Nothing was changed.") from None
    path.unlink(missing_ok=True)
    return True


def apply(store, held: HeldFacts, inbox, data_dir: Path, plan_path: Path, keep: set[int]) -> dict[str, int]:
    """Take out what the plan lists, except ``keep``. One wiki change; held facts and thread notes after it, with what
    undo needs saved first."""
    plan = _read(plan_path, "Can't read the plan. Run june memory personal plan first.")
    if plan.get("version") != VERSION:
        raise ReviewError("This plan is from another version. Run june memory personal plan again.")
    record_path = undo_path(data_dir)
    if record_path.exists() and _read(record_path, "The record of the last apply can't be read.").get("state") == "done":
        raise ReviewError("An earlier review was applied and can still be undone. Undo it first (june memory personal undo), or wait until its 30 days are over.")
    steps = [step for step in plan.get("steps", []) if step.get("n") not in keep]
    threads = inbox.threads() if inbox is not None else []
    by_thread = _by_thread(threads)
    taken_held = [entry for entry in held.all() if entry.get("id") in {step["id"] for step in steps if step["where"] == "held"}]
    touched = {step["thread"] for step in steps if step["where"] == "thread"}
    saved_threads = [
        {"key": thread.key, "version": thread.version, "learned": thread.learned, "verdict": thread.verdict}
        for tid, thread in by_thread.items() if tid in touched
    ]
    change = f"chg_personal_{secrets.token_hex(4)}"
    record = {"version": VERSION, "at": clock.now().isoformat(timespec="seconds"), "change": change, "state": "pending", "held": taken_held, "threads": saved_threads}
    _write(record_path, record)  # first: from here on, a stop part way leaves something to roll back
    done = {"wiki": 0, "held": 0, "threads": 0, "skipped": 0}
    try:
        pages: dict[str, list[dict]] = {}
        for step in steps:
            if step["where"] in ("fact", "summary", "history"):
                pages.setdefault(step["page"], []).append(step)
        if pages:
            with store.batch(COMMIT, by="you", change=change):
                for page_id, wanted in pages.items():
                    try:
                        page = store.get(page_id)
                    except NoSuchPage:
                        done["skipped"] += len(wanted)
                        continue
                    stamp = page.updated.isoformat()
                    gone = {step["fact"] for step in wanted if step["where"] == "fact"}
                    lines = {step["line"] for step in wanted if step["where"] == "history" and step["updated"] == stamp}
                    summary = any(step["where"] == "summary" and step["updated"] == stamp for step in wanted)
                    done["skipped"] += sum(1 for step in wanted if step["where"] != "fact" and step["updated"] != stamp)
                    before = len(page.facts)
                    page.facts = [fact for fact in page.facts if fact.id not in gone or fact.set_by == "you"]
                    done["wiki"] += before - len(page.facts) + len(lines) + (1 if summary and page.summary_by != "you" else 0)
                    if summary and page.summary_by != "you":
                        page.summary = ""
                    history = []
                    for at, past in enumerate(page.history):
                        if at not in lines:
                            history.append(past)
                        elif past.replaced_by:
                            past.text = TAKEN_OUT  # it records a replacement: the line stays, without its words
                            history.append(past)
                    page.history = history
                    store.put(page, by="you", change=change)
        for entry in taken_held:
            if held.take(entry["id"], declined=True) is not None:
                done["held"] += 1
        for saved in saved_threads:
            verdict = json.loads(json.dumps(saved["verdict"]))
            out = {(step["list"], step["at"]) for step in steps if step["where"] == "thread" and step["thread"] == thread_id(saved["key"]) and step["version"] == saved["version"]}
            for name in THREAD_LISTS:
                if isinstance(verdict.get(name), list):
                    verdict[name] = [entry for at, entry in enumerate(verdict[name]) if (name, at) not in out]
            if out and saved["version"] == by_thread[thread_id(saved["key"])].version:
                inbox.mark_learned(saved["key"], saved["learned"], verdict)
                done["threads"] += len(out)
    except BaseException:
        _put_back(store, held, inbox, record)  # what changed goes back, and the record with it
        record_path.unlink(missing_ok=True)
        raise
    record["state"] = "done"
    record["change"] = change if store.commits_of(change) else None
    _write(record_path, record)
    return done


def undo(store, held: HeldFacts, inbox, data_dir: Path) -> None:
    """Put back what the last apply took out, then forget the words undo needed."""
    path = undo_path(data_dir)
    if not path.exists():
        raise ReviewError("There is nothing to undo.")
    record = _read(path, "The record of the last apply can't be read.")
    try:
        _put_back(store, held, inbox, record)
    except UndoConflict as problem:
        raise ReviewError(f"Can't undo cleanly: {problem}. Nothing was changed.") from None
    except WikiError as problem:
        raise ReviewError(f"Can't undo: {problem}. Nothing was changed.") from None
    path.unlink(missing_ok=True)


# --- the command ------------------------------------------------------------------------------------------------------


def _open(args):
    """The wiki, the held list and the inbox of the server's data folder, and the model the server would use."""
    from ..config import load_settings
    from ..devices import data_folder
    from ..home import load_view, resolve_config
    from ..inbox.store import InboxStore
    from .store import WikiStore

    found = resolve_config(args.config)
    view = load_view(found) if found is not None and found.is_file() else None
    folder = data_folder(view, args.data_dir) if (view is not None or args.data_dir) else Path.cwd() / "data"
    mine = folder / "mine"
    if not (mine / "wiki" / ".git").is_dir():
        raise SystemExit(f"june memory personal: there is no wiki in {mine}. Start June once, or point at it with --data-dir.")
    settings = load_settings(found) if found is not None and found.is_file() else None
    inbox_file = folder / "inbox" / "inbox.sqlite"
    inbox = InboxStore(inbox_file) if inbox_file.exists() else None
    return WikiStore(mine / "wiki"), HeldFacts(held_path(mine)), inbox, folder, settings


def home_model(settings):
    """The model the server answers with: None when there is none; a cloud one is returned so ``run`` can refuse it."""
    if settings is None:
        return None
    if settings.brain.provider == "claude":
        return _Cloud()
    if settings.gpu.base_url:
        from ..brain import LocalModel

        return LocalModel(settings.gpu.base_url, settings.gpu.main_model, effort="none")
    return None


class _Cloud:
    where = "cloud"


def _keep(text: str | None) -> set[int]:
    if not text:
        return set()
    try:
        return {int(part) for part in text.split(",") if part.strip()}
    except ValueError:
        raise ReviewError("--keep takes numbers from the plan, like --keep 3,7.") from None


def _counts_line(counts: dict[str, int]) -> str:
    names = {"fact": ("fact", "facts"), "summary": ("summary", "summaries"), "history": ("history line", "history lines"),
             "held": ("held note", "held notes"), "thread": ("thread note", "thread notes")}  # fmt: skip
    return ", ".join(f"{n} {names[kind][n != 1]}" for kind, n in counts.items())


def run(argv: list[str], say: Callable[[str], None] = print, *, terminal: bool | None = None, model=..., lock: Callable | None = None) -> int:
    """``june memory personal plan [--floor-only]``, ``apply [--keep 3,7]`` and ``undo``."""
    from ..places import hold_data_folder

    parser = argparse.ArgumentParser(
        prog="june memory personal",
        description="What June kept before she stopped keeping anything sexual or deeply personal. plan only looks; apply and undo change your memory, with June stopped.",
    )
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, if it is not where the settings say")
    parser.add_argument("--floor-only", action="store_true", help="plan: check against the word list alone, with no model")
    parser.add_argument("--keep", help="apply: the plan's numbers to keep, like 3,7")
    parser.add_argument("action", choices=("plan", "apply", "undo"))
    args = parser.parse_intermixed_args(argv)
    store, held, inbox, folder, settings = _open(args)
    flags = "".join(f" {flag} {shlex.quote(str(value))}" for flag, value in (("--config", args.config), ("--data-dir", args.data_dir)) if value)
    plan_path = folder / "mine" / PLAN_FILE
    terminal = sys.stdout.isatty() if terminal is None else terminal
    expire(folder)
    held_lock = None
    if args.action != "plan":
        held_lock = (lock or hold_data_folder)(folder)
        if held_lock is None:
            say(f"June is running. Stop her first (june stop), then run june memory personal{flags} {args.action} again, then june start.")
            return 1
    try:
        if held_lock is not None and settle(store, held, inbox, folder):
            say("An earlier apply stopped part way. It has been rolled back: everything is as it was.")
            if args.action == "undo":
                return 0
        if args.action == "plan":
            chosen = None if args.floor_only else (home_model(settings) if model is ... else model)
            if chosen is not None and getattr(chosen, "where", "local") != "local":
                say(NOT_HOME)
                return 1
            found = find(store, held, inbox.threads() if inbox is not None else [], chosen)
            _write(plan_path, {"version": VERSION, "created": clock.now().isoformat(timespec="seconds"), "steps": [item.step for item in found.items]})
            if not found.items:
                say("Nothing to take out." + (" The model at home couldn't be reached, so only the word list was used." if found.model == "floor" else ""))
                return 0
            if terminal:
                say("What June kept before she stopped keeping anything sexual or deeply personal:\n")
                for item in found.items:
                    say(f"  {item.step['n']}. {item.where}: {' '.join(item.words.split())}")
                say("")
            say(f"{len(found.items)} to take out: {_counts_line(found.counts())}.")
            if found.model == "floor":
                say("The model at home couldn't be reached, so only the word list was used.")
            say(f"Nothing was changed. The plan is in {plan_path}. It holds ids only; keep it out of the repository.")
            say(f"To take them out: june stop, june memory personal{flags} apply (keep some with --keep 3,7), june start.")
        elif args.action == "apply":
            done = apply(store, held, inbox, folder, plan_path, _keep(args.keep))
            plan_path.unlink(missing_ok=True)
            say(f"Done. Took out {sum(done[key] for key in ('wiki', 'held', 'threads'))}." + (f" {done['skipped']} changed since the plan and were left alone." if done["skipped"] else ""))
            say(f"Take it back (June stopped): june memory personal{flags} undo. The words that needs are kept for 30 days, for you alone.")
        else:
            undo(store, held, inbox, folder)
            say("Undone. Everything is back as it was.")
    except ReviewError as problem:
        say(str(problem))
        return 1
    finally:
        if held_lock is not None and hasattr(held_lock, "close"):
            held_lock.close()
    return 0

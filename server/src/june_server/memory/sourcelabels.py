"""Source labels in the wiki's history: ``june sources plan`` looks, ``june sources apply`` cleans.

A fact on a page ends with its source's label ("[chat: ...](src:...)"). What a label may hold is decided in one place
(``pagefile.source_title``), and the page writer applies it, so no new label can carry a code, a card number or a
password. June also rewrites the labels already on the pages when she starts (``WikiStore.clean_source_titles``).

What that cannot reach is the wiki's own git history: the commit that wrote a label as it came is still there, and so is the
line in every older copy of the page. Rewriting history is the owner's decision, so June never does it by herself:

- ``june sources plan`` only looks. It counts the commits of the wiki whose pages held a label that is cleaned now, and prints
  counts, never the words.
- ``june sources apply --yes`` (with June stopped) copies the whole wiki folder first, next to it, then rewrites every commit
  so the labels are the clean ones, and drops the old copies git keeps of them (its backup refs, the reflog, unreachable
  objects). The copy keeps the old history, labels included: delete it once the new history looks right.

It never touches a fact's words, only a source's label.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from . import pagefile

# A source label in a page line: " [chat: the label](src:src_abc)". A ] or \ inside the label is written \] or \\.
LABEL = re.compile(r" \[(\w+): ((?:\\.|[^\]\\])*)\]\((src:src_[A-Za-z0-9_]+)\)")


def clean_line(line: str) -> str:
    """The line with each source label in it as ``source_title`` would write it."""

    def one(found: re.Match) -> str:
        kind, title = found.group(1), pagefile._unescape(found.group(2))
        return f" [{kind}: {pagefile._escape(pagefile.source_title(title, kind))}]({found.group(3)})"

    return LABEL.sub(one, line)


def filter_tree(root: str = ".") -> None:
    """The step ``git filter-branch --tree-filter`` runs in the checked-out files of each commit: every page's labels."""
    for path in Path(root).rglob("*.md"):
        if ".git" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if " [" not in text or "](src:" not in text:
            continue
        fixed = "".join(clean_line(line) for line in text.splitlines(keepends=True))
        if fixed != text:
            path.write_text(fixed, encoding="utf-8")


def _git(root: Path, *args: str, env: dict | None = None) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, env={**os.environ, **(env or {})})
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed")
    return done.stdout


class AfterRewrite(RuntimeError):
    """The history was rewritten, but a step after it failed: the old objects may still be in the repository."""


def plan(root: Path) -> dict:
    """What ``apply`` would change: counts only. ``commits`` is how many commits of the wiki wrote a label that is cleaned
    now; ``labels`` how many different labels; ``now`` how many labels on the pages today (the start of June cleans these);
    ``all`` how many commits the wiki has (``apply`` goes through each of them)."""
    commits: set[str] = set()
    labels: set[tuple[str, str]] = set()
    current = ""
    for line in _git(root, "log", "--all", "-p", "-U0", "--no-color", "--format=%x00%H").splitlines():
        if line.startswith("\x00"):
            current = line[1:]
        elif line.startswith("+") and not line.startswith("+++"):
            for found in LABEL.finditer(line):
                kind, title = found.group(1), pagefile._unescape(found.group(2))
                if pagefile.source_title(title, kind) != title:
                    commits.add(current)
                    labels.add((kind, title))
    now = 0
    for path in root.rglob("*.md"):
        if ".git" not in path.parts:
            for found in LABEL.finditer(path.read_text(encoding="utf-8")):
                now += pagefile.source_title(pagefile._unescape(found.group(2)), found.group(1)) != pagefile._unescape(found.group(2))
    return {"commits": len(commits), "labels": len(labels), "now": now, "all": int(_git(root, "rev-list", "--all", "--count").strip() or 0)}


def apply(root: Path, copy_to: Path) -> dict:
    """Copy the wiki folder to ``copy_to``, rewrite its history so every label is the clean one, and drop what git keeps of
    the old history. Raises ``RuntimeError`` (and changes nothing) when the wiki has changes that are not committed."""
    if _git(root, "status", "--porcelain").strip():
        raise RuntimeError("the wiki has changes that are not committed")
    before = plan(root)
    shutil.copytree(root, copy_to, symlinks=True)
    src = Path(__file__).resolve().parents[2]  # works from a checkout too, where the package is not installed
    step = f"{shlex.quote(sys.executable)} -I -c {shlex.quote(f'import sys; sys.path.insert(0, {str(src)!r}); from june_server.memory.sourcelabels import filter_tree; filter_tree()')}"
    _git(root, "filter-branch", "-f", "--tree-filter", step, "--", "--all", env={"FILTER_BRANCH_SQUELCH_WARNING": "1"})
    try:
        for ref in _git(root, "for-each-ref", "--format=%(refname)", "refs/original/").split():
            _git(root, "update-ref", "-d", ref)
        _git(root, "reflog", "expire", "--expire=now", "--all")
        _git(root, "gc", "--prune=now", "-q")
    except RuntimeError as problem:
        raise AfterRewrite(str(problem)) from None  # the commits are rewritten: say so, not "nothing was changed"
    return {"before": before, "after": plan(root)}


def run(argv: list[str], say: Callable[[str], None] = print, lock: Callable | None = None) -> int:
    """``june sources plan`` and ``june sources apply --yes``."""
    from ..devices import data_folder
    from ..home import load_view, resolve_config
    from ..places import hold_data_folder

    parser = argparse.ArgumentParser(
        prog="june sources",
        description="Source labels in your notes: plan only looks; apply rewrites the wiki's history, with June stopped, after copying it.",
    )
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, if it is not where the settings say")
    parser.add_argument("action", choices=("plan", "apply"))
    parser.add_argument("--yes", action="store_true", help="apply: go ahead (a copy of the wiki is made first)")
    args = parser.parse_args(argv)
    found = resolve_config(args.config)
    view = load_view(found) if found is not None and found.is_file() else None
    folder = data_folder(view, args.data_dir) if (view is not None or args.data_dir) else Path.cwd() / "data"
    root = folder / "mine" / "wiki"
    if not (root / ".git").is_dir():
        raise SystemExit(f"june sources: there is no wiki in {folder / 'mine'}. Start June once, or point at it with --data-dir.")
    flags = "".join(f" {flag} {shlex.quote(str(value))}" for flag, value in (("--config", args.config), ("--data-dir", args.data_dir)) if value)
    if args.action == "plan":
        counts = plan(root)
        say(f"Commits of the wiki that wrote a source label with something private in it: {counts['commits']} ({counts['labels']} different labels).")
        say(f"Labels on the pages now that June will clean when she starts: {counts['now']}.")
        say(f"The wiki has {counts['all']} commits; apply goes through each of them, about a second for each.")
        say("Nothing was changed. The words are not printed.")
        if counts["commits"]:
            say(f"To rewrite the history: june stop, june sources{flags} apply --yes, june start. A copy of the wiki is made first.")
        return 0
    if not args.yes:
        say(f"This rewrites the history of your wiki so old source labels are the clean ones. Run june sources{flags} plan first, stop June, then june sources{flags} apply --yes.")
        return 1
    held = (lock or hold_data_folder)(folder)
    if held is None:
        say(f"June is running. Stop her first (june stop), then run june sources{flags} apply --yes again, then june start.")
        return 1
    try:
        copy_to = folder / "mine" / f"wiki.copy-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        try:
            result = apply(root, copy_to)
        except AfterRewrite as problem:
            say(f"The history was rewritten, but cleaning up after it failed ({problem}). Old copies of the commits may still be in the wiki folder: run june sources apply --yes again.")
            say(f"The whole wiki, as it was, is in {copy_to}.")
            return 1
        except RuntimeError as problem:
            say(f"Nothing was changed: {problem}.")
            return 1
    finally:
        close = getattr(held, "close", None)
        if close is not None:
            close()
    say(f"Done: {result['before']['commits']} commits rewritten, {result['after']['commits']} left with a label that is cleaned now.")
    say(f"The whole wiki, as it was, is in {copy_to}. It still holds the old labels: delete it when the new history looks right.")
    say("Start June again: june start.")
    return 0

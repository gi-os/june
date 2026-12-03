"""Skills June writes for itself.

A skill is a folder with a ``SKILL.md``, in the AgentSkills format OpenClaw
and Claude use: front matter with a ``name`` and a ``description``, then
plain instructions. June reads the list each turn (so a new skill counts from
the next message on, with no restart), opens a skill when a message needs it,
and writes or fixes one when it has worked out how to do something that will
come up again, or when you say "learn this".

They live in ``<data_dir>/skills/``, a git repository of their own, so every
version is kept. A new skill can be removed and a changed one put back from
Learned on the phone. Removing archives it under ``.archive/``; nothing is
deleted.

What a skill may hold is checked before it's saved: a short name, a one-line
description, instructions of a sane length, and nothing that looks like a
key, a password or a private key.

Each skill says where it came from in its front matter (``origin``, as for a
wiki fact). One June saves with ``save_skill`` is ``yours``: the gate holds
that tool back once a turn has read anything from outside, so its steps come
from your chat. The skills that came with June count as yours too. A skill
saved before June kept track has no origin, and counts as outside.
"""

from __future__ import annotations

import os
import hashlib
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, replace
from pathlib import Path

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
# Skills that come with the server, like OpenClaw's bundled ones. Read-only; a skill
# June writes with the same name wins.
BUNDLED = Path(__file__).parent / "bundled_skills"
MOST_DESCRIPTION = 300
MOST_INSTRUCTIONS = 20_000
ARCHIVE = ".archive"
ORIGINS = ("yours", "your_data", "outside")

# Things a skill must never hold. Checked on every save.
_SECRETS = [
    ("an API key", re.compile(r"\b(?:sk-ant-|sk-proj-|sk-|ghp_|gho_|github_pat_|tskey-|xox[bp]-)[\w-]{8,}")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a password", re.compile(r"(?i)\b(?:password|passwd|pwd)\s*[:=]\s*\S{4,}")),
    ("a token", re.compile(r"(?i)\b(?:token|secret|api[_-]?key)\s*[:=]\s*['\"]?[\w./+=-]{16,}")),
]


class SkillError(ValueError):
    """The skill can't be saved as asked. The message says why, for the model to read."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    instructions: str
    origin: str | None = None  # one of ORIGINS; None: saved before June kept track ("from before")


def render(skill: Skill) -> str:
    origin = f"origin: {skill.origin}\n" if skill.origin else ""
    return f"---\nname: {skill.name}\ndescription: {skill.description}\n{origin}---\n\n{skill.instructions.strip()}\n"


def parse(text: str) -> Skill | None:
    match = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not match:
        return None
    head = dict(
        (key.strip(), value.strip()) for key, _, value in (line.partition(":") for line in match.group(1).splitlines()) if key.strip()
    )
    if not head.get("name") or not head.get("description"):
        return None
    origin = head.get("origin") if head.get("origin") in ORIGINS else None
    return Skill(name=head["name"], description=head["description"], instructions=match.group(2).strip(), origin=origin)


class SkillStore:
    def __init__(self, root: Path, bundled: Path | None = BUNDLED) -> None:
        self.root = root
        self.bundled = bundled
        self._lock = threading.Lock()
        root.mkdir(parents=True, exist_ok=True)
        if not (root / ".git").is_dir():
            self._git("init", "--quiet")
            self._git("commit", "--quiet", "--allow-empty", "-m", "Start June's skills")

    # --- git ---

    def _git(self, *args: str) -> str:
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "June",
            "GIT_AUTHOR_EMAIL": "june",
            "GIT_COMMITTER_NAME": "June",
            "GIT_COMMITTER_EMAIL": "june",
        }
        done = subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgsign=false", "-C", str(self.root), *args],
            env=env,
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            raise SkillError(f"git {args[0]} failed: {done.stderr.strip() or done.stdout.strip()}")
        return done.stdout

    def _commit(self, message: str) -> str:
        self._git("add", "--all")
        if self._git("status", "--porcelain").strip():
            self._git("commit", "--quiet", "-m", message)
        return self._git("rev-parse", "HEAD").strip()

    # --- reading ---

    def _path(self, name: str) -> Path:
        return self.root / name / "SKILL.md"

    @staticmethod
    def _read(folder: Path | None) -> dict[str, Skill]:
        found = {}
        for path in sorted(folder.glob("*/SKILL.md")) if folder and folder.is_dir() else []:
            skill = parse(path.read_text(encoding="utf-8"))
            if skill is not None and skill.name == path.parent.name:
                found[skill.name] = skill
        return found

    def shipped(self) -> dict[str, Skill]:
        """The skills that came with June, as they shipped. They are part of June, so they count as yours."""
        return {name: replace(skill, origin=skill.origin or "yours") for name, skill in self._read(self.bundled).items()}

    def all(self) -> list[Skill]:
        """Every skill in use, by name: the bundled ones, then June's own (which win). Read
        from disk each time, so a change counts at once."""
        skills = {**self.shipped(), **self._read(self.root)}
        return [skills[name] for name in sorted(skills)]

    def get(self, name: str) -> Skill | None:
        path = self._path(name)
        if path.is_file():
            return parse(path.read_text(encoding="utf-8"))
        return self.shipped().get(name)

    def fingerprint(self, name: str) -> str | None:
        """A hash of June's own file for a skill, exactly as it is on disk (None when there is none), to tell
        later whether it was changed. Read as bytes: ``get`` turns CRLF into LF."""
        try:
            return hashlib.sha256(self._path(name).read_bytes()).hexdigest()
        except OSError:
            return None

    # --- writing ---

    @staticmethod
    def check(name: str, description: str, instructions: str, origin: str | None = "yours") -> Skill:
        name, description, instructions = name.strip().lower(), " ".join(description.split()), instructions.strip()
        if not NAME.match(name):
            raise SkillError("name: lowercase letters, digits and dashes, up to 48, like weekly-review")
        if not description or len(description) > MOST_DESCRIPTION:
            raise SkillError(f"description: one line saying when to use it, up to {MOST_DESCRIPTION} characters")
        if not instructions or len(instructions) > MOST_INSTRUCTIONS:
            raise SkillError(f"instructions: the steps, up to {MOST_INSTRUCTIONS} characters")
        for what, pattern in _SECRETS:
            if pattern.search(description) or pattern.search(instructions):
                raise SkillError(f"this looks like it holds {what}. Skills never keep secrets; leave it out")
        if origin is not None and origin not in ORIGINS:
            raise SkillError(f"origin: one of {', '.join(ORIGINS)}")
        return Skill(name=name, description=description, instructions=instructions, origin=origin)

    def save(self, name: str, description: str, instructions: str, origin: str | None = "yours") -> tuple[Skill, bool, str]:
        """Write a skill, new or changed. Returns it, whether it's new, and the commit to undo.

        ``origin`` is ``yours`` for June's own ``save_skill`` (see the module's notes). Anything that brings a
        skill in from elsewhere says ``outside``."""
        skill, new, commit, _ = self.save_noting(name, description, instructions, origin)
        return skill, new, commit

    def save_noting(self, name: str, description: str, instructions: str, origin: str | None = "yours") -> tuple[Skill, bool, str, bool]:
        """Like ``save``, and says whether it changed anything, decided under the write lock (the same words again
        change nothing, and then the commit is the one that was already there). What shows a change, and offers to
        undo it, goes by this, not by what the skill looked like earlier."""
        skill = self.check(name, description, instructions, origin)
        with self._lock:
            path = self._path(skill.name)
            new = not path.is_file()
            if not new and self.get(skill.name) == skill:
                return skill, False, self._git("rev-parse", "HEAD").strip(), False
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render(skill), encoding="utf-8")
            commit = self._commit(f"{'New' if new else 'Change'} skill: {skill.name}")
            return skill, new, commit, True

    def archive(self, name: str) -> bool:
        """Put a skill away. It stops being used, and its folder moves to .archive/."""
        with self._lock:
            folder = self.root / name
            if not self._path(name).is_file():
                return False
            target = self.root / ARCHIVE / name
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            folder.rename(target)
            self._commit(f"Remove skill: {name}")
            return True

    def put_back(self, name: str, commit: str) -> bool:
        """Undo a change: the skill as it was just before ``commit``."""
        with self._lock:
            try:
                before = self._git("show", f"{commit}^:{name}/SKILL.md")
            except SkillError:
                return False
            self._path(name).write_text(before, encoding="utf-8")
            self._commit(f"Put back skill: {name}")
            return True

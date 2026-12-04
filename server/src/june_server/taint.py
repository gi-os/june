"""What outside text June has in front of her model, and where it came from.

The gate's taint flag (``Gate.taint`` and ``Gate.tainted`` in ``gate.py``) is set on a turn once it has read words
someone other than the owner wrote. This module keeps what lets the flag carry on past one turn and come from every
source, not only from a tool's answer:

- **Messages.** A reply June wrote in a tainted turn may quote, or be steered by, what she read. It is marked here,
  and a later turn whose history still holds it starts tainted. The taint ends when the message leaves the history
  the model is sent (``brain.HISTORY_TURNS`` messages), never because the model says so. A check-in always counts:
  its inputs are the calendar, mail and Desk results.
- **Files.** A file in June's workspace is hers only when she wrote it in a turn that read nothing from outside (or
  it was there before this record began). One written in a tainted turn, or by a command (a download, a clone), or
  put there by anything else, is outside text when read.
- **Skills.** A skill's own ``origin`` (``brain.skill_counts_as``) says whether it is the owner's: one followed or
  opened that isn't taints the turn.
- **Wiki facts.** A recalled fact counts as outside unless its origin is the owner's own words (``yours``): mail, a
  message, an invite, a web page or a connector's answer, and the owner's other data too.
- **Jobs.** A reminder or a scheduled task set up in a tainted turn carries the taint to when it fires.

All of it is in one small file only the owner can read: ``<data_dir>/outside.json``.

``LinkFilter`` is the last step of a tainted turn: an address in what June says that she put together herself (it
wasn't, unchanged, in the owner's words or in what she read) is left out, so a link can't carry what she knows off.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import re
import shlex
import stat
import string
import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

log = logging.getLogger("june.taint")

# Taint that a tool's answer set in this very turn, against taint the turn started with (what is in its prompt).
READ_NOW = frozenset({"page", "tool", "command", "read", "mail", "messages", "calendar", "file", "lookup", "skill_opened", "research", "activity"})
STANDING = frozenset({"earlier", "memory", "skill", "checkin", "schedule"})
CHECKIN_PREFIX = "msg_checkin_"
OWN_ORIGIN = "yours"
OWN_SOURCE_KINDS = frozenset({"chat"})  # before facts carried an origin: what the owner said to June
MOST_KEPT_MESSAGES = 2000
MOST_WALK = 2000  # files looked at under one folder before it all counts as outside
MOST_HASHED = 1_000_000  # bytes: a bigger file is never June's own (she writes smaller ones)
# What a safe command reads, and whether it shows file contents or only names.
SHOWS_CONTENT = frozenset({"cat", "head", "tail"})
SHOWS_NAMES = frozenset({"ls", "du", "wc"})
GIT_CONTENT = frozenset({"log", "show", "diff"})
GIT_NAMES = frozenset({"status", "branch"})


def text_hash(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


# --- wiki facts ---------------------------------------------------------------------------------


def fact_outside(fact, alone=None) -> bool:
    """Whether a wiki fact is outside text: anything but the owner's own words, except their own data that only they can
    have written, when ``alone(fact)`` says so (their photos and visits, a reminder in a list of theirs alone: see
    ``Importer.written_alone``)."""
    origin = getattr(fact, "origin", None)
    if origin is not None:
        if origin == "your_data" and alone is not None and alone(fact):
            return False
        return origin != OWN_ORIGIN
    if getattr(fact, "set_by", "june") == "you":
        return False
    source = getattr(fact, "source", None)
    if source is None:
        return False  # a fact from before sources were kept; the memory's own origins decide these from now on
    return getattr(source, "kind", "") not in OWN_SOURCE_KINDS


def pages_outside(pages: Iterable, alone=None) -> bool:
    """Whether any of these wiki pages holds outside text. A page's summary is written from all its facts, so one
    outside fact anywhere on the page counts, shown or not. ``alone`` as for ``fact_outside``."""
    return any(fact_outside(fact, alone) for page in pages for fact in getattr(page, "facts", ()))


# --- notes from outside that come up by themselves (issue 534) -------------------------------------------

# The turn a tool call belongs to, for the cards it raises: set around each tool call (``State._use_tool``) and read where
# a card is made (``Proposals.add``), which looks at the notes from outside that came up in it (``State._note_recalled``).
RECALLED: contextvars.ContextVar[dict | None] = contextvars.ContextVar("june_recalled", default=None)
# Outside text that is only notes June recalled, or found in her own notes: the turn read nothing else.
ONLY_RECALLED = frozenset({"memory", "lookup"})
# What the card names as where a note came from, by the kind of its source.
NOTE_KINDS = {
    "mail": "mail", "message": "messages", "calendar": "calendar", "web": "web", "chat": "claude", "task": "reminders",
    "note": "notes", "photo": "photos", "meeting": "meetings", "file": "files", "app": "apps",
}  # fmt: skip

_NUMBER = re.compile(r"\d(?:[ -]?\d){3,}")  # four digits or more, maybe in groups
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_NAME = re.compile(r"\b[A-Z][\w'’-]+(?: [A-Z][\w'’-]+)+")  # two or more words with capitals: "Sam Rivera"


def note_kind(fact) -> str:
    source = getattr(fact, "source", None)
    return NOTE_KINDS.get(getattr(source, "kind", ""), "notes")


def note_of(turn: dict | None) -> str | None:
    """For a card raised in ``turn``: the kind of the first note from outside that came up by itself, when that is all
    the outside text the turn had in front of it (nothing read in it, no earlier reply); else None."""
    if not turn or not turn.get("notes"):
        return None
    if any(turn.get(flag) for flag in ("browsed", "fetched", "read")):
        return None  # the older flags for a page, a fetch or a read (``gate.TAINT_FLAGS``): outside text read in the turn
    sources = set(turn.get("sources") or ())
    if not sources and isinstance(turn.get("tainted"), str):
        sources = {turn["tainted"]}
    return turn["notes"][0][0] if sources and sources <= ONLY_RECALLED else None


def _values(text: str) -> set[str]:
    """The values in some words that a card could act on: numbers (by their digits), addresses, links and full names."""
    text = text or ""
    found = {re.sub(r"[ -]", "", number) for number in _NUMBER.findall(text)}
    found |= {address.lower() for address in _EMAIL.findall(text)}
    found |= {url.lower().rstrip("/") for url in urls(text)}
    return found | set(_NAME.findall(text))


def from_note(value: str, notes, said: str) -> str | None:
    """Where a value on a card came from, when it is in a note from outside that came up and not in what the owner
    wrote: the kind of that note's source. None when there is no such value."""
    wanted = _values(value) - _values(said)
    if wanted:
        for kind, text in notes:
            if wanted & _values(text):
                return kind
    return None


# --- links ----------------------------------------------------------------------------------------

_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,15}://|www\.|mailto:)[^\s<>()\[\]{}\"'`]+")
_MARKDOWN = re.compile(r"\[([^\]\n]{0,300})\]\(\s*([^)\s]+)\s*\)")
_TRAILING = ".,;:!?*_~"
LEFT_OUT = "(link left out)"


def _clean_url(url: str) -> str:
    return url.rstrip(_TRAILING)


def urls(text: str) -> set[str]:
    """The addresses in some text, as they are written."""
    found = {_clean_url(match.group(0)) for match in _URL.finditer(text or "")}
    found |= {_clean_url(match.group(2)) for match in _MARKDOWN.finditer(text or "")}
    return {url for url in found if url}


class LinkFilter:
    """Leaves out each address June put together herself. ``seen`` holds the addresses that may stay: the ones in the
    owner's words and in what she read, unchanged. ``feed`` works on a stream: it holds back a word until it ends."""

    def __init__(self, seen: Iterable[str] = ()) -> None:
        self.seen = set(seen)
        self.left_out = 0
        self._held = ""

    def see(self, text: str) -> None:
        self.seen |= urls(text)

    def _keep(self, url: str) -> bool:
        return _clean_url(url) in self.seen

    def check(self, text: str) -> str:
        def markdown(match: re.Match) -> str:
            if self._keep(match.group(2)):
                return match.group(0)
            self.left_out += 1
            return f"{match.group(1)} {LEFT_OUT}".strip()

        def bare(match: re.Match) -> str:
            url = match.group(0)
            core = _clean_url(url)
            if self._keep(core):
                return url
            self.left_out += 1
            return LEFT_OUT + url[len(core):]

        return _URL.sub(bare, _MARKDOWN.sub(markdown, text or ""))

    def feed(self, chunk: str) -> str:
        """Part of a streamed answer: what can be shown now. The last word waits, since it may be half an address."""
        self._held += chunk or ""
        cut = max(self._held.rfind(" "), self._held.rfind("\n"))
        if cut < 0:
            return ""
        ready, self._held = self._held[: cut + 1], self._held[cut + 1 :]
        return self.check(ready)

    def flush(self) -> str:
        ready, self._held = self._held, ""
        return self.check(ready)


# --- the record -----------------------------------------------------------------------------------


class Outside:
    """The record: which of June's messages, files and jobs hold outside text."""

    def __init__(self, path: Path | None, workspace: Path) -> None:
        self.path = path
        self.workspace = Path(workspace)
        self._lock = threading.RLock()
        self.messages: dict[str, str] = {}
        self.files: dict[str, list[str]] = {}  # path -> hashes of the versions that are June's own
        self.jobs: dict[str, str] = {}
        first = not (path and path.is_file())
        self._load()
        if first:
            self._begin()

    def _load(self) -> None:
        if not (self.path and self.path.is_file()):
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as problem:
            # Nothing is the owner's then: every file counts as outside until June writes it again.
            log.warning("outside.json can't be read (%s); everything counts as outside", type(problem).__name__)
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        self.messages = {str(k): str(v) for k, v in (raw.get("messages") or {}).items()}
        self.files = {str(k): list(v) for k, v in (raw.get("files") or {}).items() if isinstance(v, list)}
        self.jobs = {str(k): str(v) for k, v in (raw.get("jobs") or {}).items()}

    def _begin(self) -> None:
        """The first start with this record: what is already there was put there before outside text was tracked,
        so it counts as the owner's. From now on only what June writes in a clean turn does."""
        if self.workspace.is_dir():
            for path in self._walk(self.workspace):
                if (text := _plain_text(path)) is not None:
                    self.files[self._key(path)] = [text_hash(text)]
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        body = {"messages": self.messages, "files": self.files, "jobs": self.jobs}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, scratch = tempfile.mkstemp(dir=self.path.parent, prefix=".outside.", suffix=".tmp")
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(body, handle, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(scratch, 0o600)
                os.replace(scratch, self.path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(scratch)
                raise
        except OSError as problem:
            log.warning("Couldn't keep what holds outside text: %s", type(problem).__name__)

    # --- messages ---

    def mark(self, message_id: str, source: str) -> None:
        """A message June wrote after reading outside text."""
        if not message_id:
            return
        with self._lock:
            self.messages[message_id] = source or "outside"
            if len(self.messages) > MOST_KEPT_MESSAGES:
                for old in list(self.messages)[: len(self.messages) - MOST_KEPT_MESSAGES]:
                    del self.messages[old]
            self._save()

    def source_of(self, message) -> str | None:
        """Why a message is outside text, or None."""
        if getattr(message, "role", "") == "you":
            return None
        message_id = getattr(message, "id", "") or ""
        if message_id.startswith(CHECKIN_PREFIX):
            return "checkin"
        return self.messages.get(message_id)

    def carried(self, history: Iterable) -> str | None:
        """Whether the history a turn sends its model holds a message written after outside text: why, or None."""
        for message in history:
            if self.source_of(message):
                return "earlier"
        return None

    # --- files ---

    def _key(self, path: Path) -> str:
        try:
            return str(Path(path).resolve().relative_to(self.workspace.resolve()))
        except ValueError:
            return str(path)

    def _walk(self, folder: Path) -> list[Path]:
        found = []
        for root, folders, names in os.walk(folder):
            folders[:] = [name for name in folders if name != ".git"]
            for name in names:
                found.append(Path(root) / name)
                if len(found) > MOST_WALK:
                    return found
        return found

    def wrote(self, path: str, content: str, *, own: bool) -> None:
        """June wrote a file. In a clean turn it is hers; in a tainted one, it is outside text when read."""
        target = self.workspace / path
        with self._lock:
            key = self._key(target)
            if own:
                kept = self.files.setdefault(key, [])
                digest = text_hash(content)
                if digest not in kept:
                    kept.append(digest)
                    del kept[:-20]
            else:
                self.files.pop(key, None)
            self._save()

    def file_outside(self, path: Path) -> bool:
        """Whether a file holds outside text: anything but a version June wrote herself in a clean turn."""
        path = Path(path)
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                return path.is_symlink()  # a link may lead anywhere; a folder, a pipe or a device holds no text of its own
        except OSError:
            return False
        with self._lock:
            kept = self.files.get(self._key(path))
        if not kept:
            return True
        text = _plain_text(path)
        return text is None or text_hash(text) not in kept

    def any_outside(self, paths: Iterable[Path]) -> bool:
        """Whether any of these files, or any file in these folders, holds outside text. A folder with more files
        than June looks through counts as outside."""
        for path in paths:
            path = Path(path)
            if path.is_dir():
                found = self._walk(path)
                if len(found) > MOST_WALK or any(self.file_outside(item) for item in found):
                    return True
            elif self.file_outside(path):
                return True
        return False

    def command_reads_outside(self, command: str, folder: Path) -> bool:
        """Whether a safe command shows outside text: the contents or names of files that aren't June's own, or a
        git history (which can hold anyone's words). Commands that only say how the machine is don't."""
        for part in re.split(r"&&|\|\||;", command):
            try:
                words = shlex.split(part)
            except ValueError:
                return True
            if not words:
                continue
            program, args = words[0], [w for w in words[1:] if not w.startswith("-")]
            if program == "git":
                sub = args[0] if args else ""
                if sub in GIT_CONTENT:
                    return True
                if sub in GIT_NAMES and self.any_outside([folder]):
                    return True
                continue
            if program in SHOWS_CONTENT or program in SHOWS_NAMES:
                named = [folder / arg for arg in args if not arg.isdigit()]
                if self.any_outside(named or [folder]):
                    return True
        return False

    # --- jobs ---

    def mark_job(self, job_id: str, source: str) -> None:
        if not job_id:
            return
        with self._lock:
            self.jobs[job_id] = source or "outside"
            self._save()

    def job(self, job_id: str | None) -> str | None:
        with self._lock:
            return self.jobs.get(job_id or "")


def _plain_text(path: Path) -> str | None:
    """A regular file's text, or None: never a pipe, a device or a link (opening one can block or lead anywhere),
    nor a file too big to be one June wrote."""
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MOST_HASHED:
            return None
        return path.read_bytes().decode("utf-8", "replace")
    except OSError:
        return None


def scalars(value: Any) -> list[str]:
    """Every string and number in some JSON arguments, as text."""
    if isinstance(value, dict):
        return [text for item in value.values() for text in scalars(item)]
    if isinstance(value, list | tuple):
        return [text for item in value for text in scalars(item)]
    if isinstance(value, bool) or value is None:
        return []
    return [str(value)]


_SPACE = re.compile(r"[ \t\r\n]+")  # plain whitespace: space, tab and line breaks, and nothing else
_EDGE = frozenset(" " + string.punctuation)  # where a run may start or end, once whitespace is one space


def said_by_owner(arguments: Any, words: str) -> bool:
    """Whether every value in a tool's arguments is a run of what the owner wrote, as they wrote it: the same characters
    in the same order. A run starts and ends at the ends of their text, at a space, or at an ASCII punctuation character
    (next to the run in their text, or at its own edge), so it is never cut out of the middle of a word, and a
    question's final "?" may be left off. Between words it may have one space where they typed any plain whitespace
    (space, tab, line breaks), or exactly what they typed there; at its ends, none. Nothing else is normalized: other
    words, other capitals, other punctuation, other whitespace or another order ask."""
    said = _SPACE.sub(" ", words or "")
    typed = _SPACE.findall(words or "")  # their whitespace, in order: the k-th is the k-th space of ``said``
    for text in scalars(arguments):
        if text and (text != text.strip(" \t\r\n") or not _a_run_of(text, said, typed)):
            return False
    return True


def _a_run_of(text: str, said: str, typed: list[str]) -> bool:
    run, spaces = _SPACE.sub(" ", text), _SPACE.findall(text)
    start = said.find(run)
    while start != -1:
        end = start + len(run)
        if (start == 0 or said[start - 1] in _EDGE or run[0] in _EDGE) and (end == len(said) or said[end] in _EDGE or run[-1] in _EDGE):
            first = said.count(" ", 0, start)
            if all(space in (" ", typed[first + k]) for k, space in enumerate(spaces)):
                return True
        start = said.find(run, start + 1)
    return False


# Where a sentence of theirs may end: a line break, or marks with space after them (``_sentences`` decides which).
# Text pasted from a mail or a note is often wrapped at a fixed width, so a single line break may fall mid-sentence.
_MAYBE_AN_END = re.compile(r"[ \t]*\n\s*|([.!?\u2026]+)[ \t]+")
MOST_SENTENCES = 200  # a message longer than this in sentences is looked at only this far


def _sentences(words: str) -> list[str]:
    """Their message cut into sentences: at a blank line, after a question or exclamation mark with space after it, and
    after a full stop with space after it when the next word starts with a capital letter or a digit. A single line
    break ends a sentence only after one of those marks or a colon ("Remember this:" and a new line); anywhere else it
    is a space, since wrapped text breaks lines mid-sentence ("I do not want you to" / "share my address with Sam").
    Three dots or "…" never end a sentence ("Give Sam the code... never"), and neither does a full stop before a word
    in lower case ("I never said e.g. share it"): in doubt it is one sentence, so less counts as theirs."""
    text = (words or "").strip()
    parts, start = [], 0
    for found in _MAYBE_AN_END.finditer(text):
        marks = found.group(1)
        if marks is None:
            following = text[found.end() : found.end() + 1]
            if found.group().count("\n") < 2 and not _ends_a_line(text[: found.start()], following):
                continue  # a line wrapped mid-sentence: the break is a space
            cut = found.start()
        else:
            following = text[found.end() : found.end() + 1]
            if "\u2026" in marks or ".." in marks:
                continue
            if marks.endswith(".") and not (following.isupper() or following.isdigit()):
                continue
            cut = found.start(1) + len(marks)  # the marks stay with the sentence they end
        parts.append(text[start:cut])
        start = found.end()
    parts.append(text[start:])
    return [part.strip() for part in parts if part.strip()][:MOST_SENTENCES]


def _ends_a_line(before: str, following: str) -> bool:
    """Whether a single line break after ``before`` ends a sentence: after "!", "?" or a colon, and after a full stop by
    the same rule as within a line (a capital letter or a digit next, never three dots or "…")."""
    before = before.rstrip()
    if before.endswith((":", "!", "?")):
        return True
    if before.endswith("..") or before.endswith("\u2026") or not before.endswith("."):
        return False
    return following.isupper() or following.isdigit()


def _as_noted(text: str) -> str:
    """Words as a note-taker writes them down: one space between words, the first letter in lower case and no full stop
    at the end, so a sentence and its note compare equal."""
    text = " ".join(text.split())
    if text.endswith(".") and not text.endswith(".."):
        text = text[:-1]
    return text[:1].lower() + text[1:]


def in_owners_sentences(fact: str, words: str) -> bool:
    """Whether a fact is one or more whole sentences of what the owner wrote, in order and as they wrote them: it starts
    at the start of their message or after a sentence end (a blank line, or a line break after one), and stops at a sentence end or the end of
    their message (``_sentences`` says where those are). Only the spaces between words, a capital first letter and a
    full stop at the end may differ.

    Stricter than ``in_owners_words`` on purpose. This makes a fact theirs for good, and a part of a sentence can turn its
    meaning round: "never share my address with Sam" holds the run "share my address with Sam"."""
    if not any(ch.isalnum() for ch in fact):
        return False
    sentences = _sentences(words)
    wanted = _as_noted(fact)
    return any(
        _as_noted(" ".join(sentences[start:end])) == wanted for start in range(len(sentences)) for end in range(start + 1, len(sentences) + 1)
    )


def in_owners_words(fact: str, words: str) -> bool:
    """Whether a fact June notes is a run of what the owner wrote (``said_by_owner``), or would be but for the two things a
    note-taker changes without changing a word: a capital first letter, and a full stop at the end. Anything else (another
    word, one more clause, another order) is not their words."""
    if not any(ch.isalnum() for ch in fact):
        return False
    plain = fact if fact.endswith("..") else fact.removesuffix(".")
    return any(said_by_owner(text, words) for text in (fact, plain, plain[:1].lower() + plain[1:]) if text)

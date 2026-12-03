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
import hashlib
import json
import logging
import os
import re
import shlex
import stat
import tempfile
import unicodedata
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

log = logging.getLogger("june.taint")

# Taint that a tool's answer set in this very turn, against taint the turn started with (what is in its prompt).
READ_NOW = frozenset({"page", "tool", "command", "read", "mail", "messages", "calendar", "file", "lookup", "skill_opened", "research"})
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


def fact_outside(fact) -> bool:
    """Whether a wiki fact is outside text: anything but the owner's own words."""
    origin = getattr(fact, "origin", None)
    if origin is not None:
        return origin != OWN_ORIGIN
    if getattr(fact, "set_by", "june") == "you":
        return False
    source = getattr(fact, "source", None)
    if source is None:
        return False  # a fact from before sources were kept; the memory's own origins decide these from now on
    return getattr(source, "kind", "") not in OWN_SOURCE_KINDS


def pages_outside(pages: Iterable) -> bool:
    """Whether any of these wiki pages holds outside text. A page's summary is written from all its facts, so one
    outside fact anywhere on the page counts, shown or not."""
    return any(fact_outside(fact) for page in pages for fact in getattr(page, "facts", ()))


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


_WORD = re.compile(r"[\w@.:/+-]+", re.UNICODE)
# What may stand between the owner's words: spaces and a few plain separators, or what the owner typed between their
# own words (their curly quotes, dashes, ellipses), a short run at a time; or a run exactly as the owner typed it. A
# symbol, an emoji or a mark the owner didn't use is something they didn't say, so a call holding one asks.
_SEPARATORS = frozenset(" \t\n.,:;'\"!?()-/&+#_")
_MOST_BETWEEN = 3
_ELLIPSIS = re.compile(r"\.{2,}")


def said_by_owner(arguments: Any, words: str) -> bool:
    """Whether everything in a tool's arguments is in what the owner asked: each word of each value appears there, and
    what is between the words is the owner's own punctuation or a short run of plain separators.

    Both sides are normalized (NFKC) and only then split into words, the same way, so a value copied from what the owner
    wrote always matches it. Apart from that, a value is read as it will be sent: each character that isn't a letter or
    a digit is a plain separator or one the owner typed (not one that only their text's normal form has), and a piece of
    it that NFKC would change (a full-width form, a decomposed accent, an ellipsis character) passes only where the
    owner typed that very piece, or the choice between the two forms could carry something out."""
    def norm(word: str) -> str:
        return word.strip(".:/+-").lower()

    raw = words or ""
    typed = set(raw)
    said = unicodedata.normalize("NFKC", raw)
    said_words, said_gaps, said_decorations = _scan(said)
    tokens, typed_gaps = set(said_words), set(said_gaps)
    # A decoration is theirs on the word it was on, and on that token's last part after an ellipsis (which is the word
    # it decorates when the ellipsis has no spaces).
    decorated = {(part, decoration) for word, decoration in zip(said_words, said_decorations) if decoration
                 for part in {word, _ELLIPSIS.split(word)[-1]} if part}
    # An ellipsis between two words joins them into one token once it is three dots: each word on its own is theirs too.
    theirs = {norm(part) for word in tokens for part in (word, *_ELLIPSIS.split(word))}
    allowed = _SEPARATORS | {char for gap in typed_gaps for char in gap}
    for text in scalars(arguments):
        if any(not char.isalnum() and char not in _SEPARATORS and char not in typed for char in text):
            return False
        for piece in _pieces(text, typed):
            if unicodedata.normalize("NFKC", piece) != piece and not _typed(piece, raw):
                return False
        plain = unicodedata.normalize("NFKC", text)
        words_in, gaps_in, decorations_in = _scan(plain)
        if any(decoration and (word, decoration) not in decorated for word, decoration in zip(words_in, decorations_in)):
            return False  # a keycap or a variation selector only on a word the owner decorated that very way
        for word in words_in:
            if norm(word) and norm(word) not in theirs:
                return False
            if not norm(word) and len(word) > _MOST_BETWEEN and word not in tokens:  # a run of dots or dashes, as they typed it
                return False
        for gap in gaps_in:
            if gap in typed_gaps:
                continue
            # A mark or a format character (a variation selector, a zero-width joiner) is invisible punctuation at best:
            # between words it passes only in a run exactly as the owner typed it.
            if len(gap) > _MOST_BETWEEN or not set(gap) <= allowed or any(unicodedata.category(char)[0] == "M" or unicodedata.category(char) == "Cf" for char in gap):
                return False
    return True


def _scan(text: str) -> tuple[list[str], list[str], list[str]]:
    """The words of ``text``, what stands between them (one more than the words, as ``re.split`` gives), and each
    word's decoration. A word is letters, digits and ``_@.:/+-``, with the spelling marks that follow them: a vowel
    sign or an accent is part of its word's spelling (Python's ``\\w`` leaves many of them out). The presentation
    marks right after a word (a variation selector, an enclosing keycap) are its decoration, kept apart so the word
    matches as plain and its decoration can be checked with the word it was on. A mark with no word before it stands
    between words."""
    words: list[str] = []
    gaps: list[str] = []
    decorations: list[str] = []
    word = gap = decoration = ""
    for char in text:
        if word and not decoration and _spelling_mark(char):
            word += char
        elif word and unicodedata.category(char).startswith("M"):  # a presentation mark on the word just read
            decoration += char
        elif char.isalnum() or char in "_@.:/+-":
            if word and decoration:  # a word right after a decorated one starts afresh
                words.append(word)
                decorations.append(decoration)
                word = decoration = ""
            if not word:
                gaps.append(gap)
                gap = ""
            word += char
        else:
            if word:
                words.append(word)
                decorations.append(decoration)
                word = decoration = ""
            gap += char
    if word:
        words.append(word)
        decorations.append(decoration)
        gaps.append("")
    else:
        gaps.append(gap)
    return words, gaps, decorations


def _spelling_mark(char: str) -> bool:
    """A mark that is part of a word's spelling: non-spacing or spacing combining, but not a variation selector (which
    only picks how a character is drawn, as in an emoji) nor an enclosing mark (a keycap, a circle)."""
    code = ord(char)
    return unicodedata.category(char) in ("Mn", "Mc") and not (0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF)


def _pieces(text: str, typed: set[str]) -> list[str]:
    """``text`` split where it may be: at spaces, and at punctuation NFKC leaves alone that is a plain separator or one
    the owner typed (a comma joining two copied words). Each piece is then read as sent. A combining mark is never a
    place to split: it stays with the letter it modifies, so a decomposed spelling is read as one piece."""
    pieces, piece = [], ""
    for char in text:
        mark = unicodedata.category(char).startswith("M")
        if char in " \t\r\n" or (not char.isalnum() and not mark and unicodedata.normalize("NFKC", char) == char
                                     and (char in _SEPARATORS or char in typed)):
            pieces.append(piece)
            piece = ""
        else:
            piece += char
    return [*pieces, piece]


def _typed(piece: str, raw: str) -> bool:
    """Whether the owner typed ``piece`` as it is, compatibility characters and all. Plain ASCII punctuation at its
    edges (a sentence's full stop, a comma) may be left off, as word matching ignores it: what is left must still be
    in what they typed, character for character."""
    if piece in raw:
        return True
    core = piece.strip(".,:;!?'\"()")
    return bool(core) and core != piece and core in raw

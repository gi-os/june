"""The wiki: page files in a git repository of their own.

Every change goes through this store, one at a time, and ends in a commit that
says who made it and why. That is what gives the wiki its history, lets any
change June made be undone, and lets the search index find out what changed.

The rules June follows are enforced here, not left to the caller:

- a fact you set, or a summary you wrote, is never changed by June;
- a fact is replaced, not edited: the old words move to the page's history;
- ids are never reused, and titles are unique whatever their case;
- every new fact and summary says where it came from (``origin``, see ``pagefile.py``);
- June never writes anything that stays personal (``personal.py``): new words she brings (a fact, a summary, a page's
  name) that trip the floor are refused before anything changes (``StaysPersonal``). Every page file is written here, by
  ``_write``, and the methods that bring new words are ``add_fact``, ``add_facts``, ``replace_fact``, ``set_summary``,
  ``create``, ``rename`` and ``put``: each asks ``_check_words`` first (``add_facts`` leaves such a fact out and writes
  the others).

Another process may change the wiki too (``june memory review``). Each read and each change first looks
at the commit the wiki is at, and reads the pages again if it moved.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import categories, pagefile, personal
from .pagefile import FOLDERS, ORIGINS, Fact, Image, Page, PageFormatError, Past, Source

try:  # one writer across processes too, where the system can lock a file
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

JOURNAL = "june-writing"  # exists inside .git while a change is half made
REVIEW_FOLDER = "review"  # in the wiki, one file per page: what you decided in the review list (``memory/review.py``)


class WikiError(Exception):
    """Something asked of the wiki that it cannot do."""


class NoSuchPage(WikiError):
    pass


class NoSuchFact(WikiError):
    pass


class TitleTaken(WikiError):
    pass


class OwnersWord(WikiError):
    """June tried to change something you wrote."""


class ChangedSince(WikiError):
    """What a decision was made on is not what the wiki says now."""


class UndoConflict(WikiError):
    """The change cannot be undone cleanly because later changes built on it."""


class StaysPersonal(WikiError):
    """June was about to write down something that stays personal (``personal.py``). Nothing was written, and the message
    names nothing of it."""


class Removed(WikiError):
    """You took these words out in the review list: the same words from the same source on the same page stay out,
    however often their source sends them again."""


# A conflict block as git writes it with ``merge.conflictStyle=diff3``.
_CLASH = re.compile(r"<<<<<<< [^\n]*\n(?P<ours>.*?)\|\|\|\|\|\|\| [^\n]*\n(?P<base>.*?)=======\n(?P<theirs>.*?)>>>>>>> [^\n]*\n", re.DOTALL)


_FACT_END = re.compile(r" \^(fact_[A-Za-z0-9_]+)$")


def _untagged(text: str) -> str:
    """Page lines with the tags part of every fact taken off."""
    return "".join(pagefile.strip_tags(line) + "\n" for line in text.splitlines())


def _header_lines(text: str) -> dict[str, str] | None:
    """The ``key: value`` lines of a block, if every line is a page header line."""
    found = {}
    for line in text.splitlines():
        key, separator, _ = line.partition(": ")
        if not separator or key not in pagefile._HEADER_KEYS:
            return None
        found[key] = line
    return found


def _settle_header(ours: dict[str, str], base: dict[str, str], theirs: dict[str, str]) -> str:
    """Header lines, a key at a time: ``updated`` keeps the later time; a key nobody changed since keeps
    what the undo wants; a key only the later edits changed keeps their value. A key both changed,
    differently, is a real clash (ValueError)."""
    lines = []
    for key in pagefile._HEADER_KEYS:
        o, b, t = ours.get(key), base.get(key), theirs.get(key)
        if key == "updated" or t == b or o == t:
            chosen = o
        elif o == b:
            chosen = t
        else:
            raise ValueError(f"{key} changed on both sides")
        if chosen is not None:
            lines.append(chosen + "\n")
    return "".join(lines)


def _settle(text: str) -> str | None:
    """A page file a revert stopped on, with the clashes that are only page header lines settled; None if
    any other clash is left (a fact added right after the one being taken back, say: later changes built
    on it); a clash where the later edits only added tags to the lines being taken back goes to the undo, or the page would not read back as itself.

    Every edit of a page changes its ``updated:`` line, so any two edits of a page clash there, whatever
    they are about.
    """

    def settle(found: re.Match) -> str:
        headers = [_header_lines(found[name]) for name in ("ours", "base", "theirs")]
        if all(header is not None for header in headers):
            return _settle_header(*headers)
        # Later edits only tagged the facts the undo touches (the background tagger, or you): the undo wins, but
        # a fact that stays keeps the tags it has now.
        if _untagged(found["ours"]) == found["base"]:
            mine = {m[1]: line for line in found["ours"].splitlines() if (m := _FACT_END.search(line))}
            kept = []
            for line in found["theirs"].splitlines():
                tagged = mine.get(m[1]) if (m := _FACT_END.search(line)) else None
                kept.append(tagged if tagged is not None and pagefile.strip_tags(tagged) == line else line)
            return "".join(line + "\n" for line in kept)
        raise ValueError("a clash in more than the header")

    if not _CLASH.search(text):
        return None  # no clash to settle: the file is unmerged for another reason (it was deleted, say)
    try:
        settled = _CLASH.sub(settle, text)
        if re.search(r"^(<<<<<<<|=======|>>>>>>>)", settled, re.MULTILINE):
            return None
        return settled if pagefile.render(pagefile.parse(settled)) == settled else None
    except (ValueError, pagefile.PageFormatError):
        return None


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone().replace(microsecond=0)


def origin_for(by: str, source: Source | None, origin: str | None) -> str:
    """Where a new fact came from. What you set is yours. A caller that knows says so. Otherwise a fact
    from chat is your own words (``State.remember``: the remember tool in a chat turn, which the gate holds
    back once the turn has read anything from outside), and anything else counts as outside."""
    if by == "you":
        return "yours"
    if origin is not None:
        if origin not in ORIGINS:
            raise WikiError(f"origin must be one of {', '.join(ORIGINS)}")
        return origin
    return "yours" if source is not None and source.kind == "chat" else "outside"


def _tagged(fact: Fact, given: list[str] | None) -> list[str] | None:
    """What a new fact is about: what the caller says, else the rules for anything that isn't yours.
    What you wrote yourself is left undecided: it is yours, and nothing holds it back."""
    if given is not None:
        return categories.clean(given)
    return None if fact.origin == "yours" else categories.rules_for(fact)


def _decision_key(source: Source | None, text: str) -> str | None:
    """What a review decision on a page is about: these words, from this source. None for a fact with no source,
    which no source can send again."""
    if source is None:
        return None
    return f"{source.id}:{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def least_trusted(origins) -> str:
    """The origin of something made from several things: outside if any was (or had none), else your data
    if any was, else yours. Nothing at all is outside."""
    found = list(origins)
    if not found or any(origin not in ("yours", "your_data") for origin in found):
        return "outside"
    return "your_data" if "your_data" in found else "yours"


class WikiStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.broken: dict[str, str] = {}  # files that are not readable pages, and why
        self._pages: dict[str, Page] = {}
        self._paths: dict[str, Path] = {}
        self._names: dict[str, str] = {}  # every title and alias, lowercased -> page id
        self._lock = threading.RLock()
        self._batch: dict | None = None
        self._seen = ""  # the commit the pages in memory were read at
        self._changes = 0
        self._open()

    # --- git ---

    def _git(self, *args: str, by: str = "june", check: bool = True) -> str:
        done = self._run(*args, by=by)
        if check and done.returncode != 0:
            raise WikiError(f"git {args[0]} failed: {done.stderr.strip() or done.stdout.strip()}")
        return done.stdout

    def _run(self, *args: str, by: str = "june") -> subprocess.CompletedProcess:
        name = "You" if by == "you" else "June"
        env = {
            **os.environ,
            # The wiki is its own world: no settings, hooks or signing from outside.
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": name,
            "GIT_AUTHOR_EMAIL": name.lower(),
            "GIT_COMMITTER_NAME": "June",
            "GIT_COMMITTER_EMAIL": "june",
        }
        try:
            return subprocess.run(
                [
                    "git",
                    "-c",
                    "core.hooksPath=" + os.devnull,
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "merge.conflictStyle=diff3",
                    "-C",
                    str(self.root),
                    *args,
                ],
                env=env,
                capture_output=True,
                text=True,
            )
        except FileNotFoundError:
            raise WikiError("The wiki needs the git command, and it is not installed") from None

    def _open(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        if not (self.root / ".git").is_dir():
            self._git("init", "--quiet", "--initial-branch=main")
            self._git("commit", "--quiet", "--allow-empty", "-m", "Start the wiki")
        journal = self.root / ".git" / JOURNAL
        # Under the writers' lock: another process (the server, while `june memory` opens the wiki) may be in the
        # middle of a change, and its journal is then no sign of a crash. Once the lock is ours, it is.
        with open(self.root / ".git" / "june.lock", "w") as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            if journal.exists():
                # A change was cut short. Its half-written files are thrown away;
                # whoever was making it will make it again.
                self._git("reset", "--quiet", "--hard")
                self._git("clean", "--quiet", "-fd")
                journal.unlink()
            self._scan()

    def _ref(self) -> str:
        """The commit the wiki is at, read from git's files: cheap enough to ask before every read."""
        git = self.root / ".git"
        try:
            head = (git / "HEAD").read_text().strip()
            if not head.startswith("ref: "):
                return head
            ref = head[5:]
            loose = git / ref
            if loose.is_file():
                return loose.read_text().strip()
            for line in (git / "packed-refs").read_text().splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0]
        except OSError:
            pass
        return ""

    def _fresh(self) -> None:
        """Read the pages again if another process committed since they were read."""
        if self._batch is not None or self._ref() == self._seen:
            return  # inside a change, what is in memory is what is being written
        with self._lock:  # waits for a change this process is making
            if self._batch is None and self._ref() != self._seen:
                self._scan()

    @property
    def version(self) -> int:
        """A number that changes whenever the pages in memory do, also when another process committed. Anything kept
        from reading the pages is out of date when it changes."""
        self._fresh()
        return self._changes

    def _scan(self) -> None:
        self._changes += 1
        self._pages, self._paths, self._names, self.broken = {}, {}, {}, {}
        self._seen = self._ref()
        for folder in FOLDERS.values():
            for path in sorted((self.root / folder).glob("*.md")):
                try:
                    page = pagefile.parse(path.read_text(encoding="utf-8"))
                except PageFormatError as problem:
                    self.broken[str(path.relative_to(self.root))] = str(problem)
                    continue
                self._remember(page, path)

    def _remember(self, page: Page, path: Path) -> None:
        self._changes += 1
        self._forget(page.id)
        self._pages[page.id], self._paths[page.id] = page, path
        for name in (page.title, *page.aliases):
            self._names[name.casefold()] = page.id

    def _forget(self, page_id: str) -> None:
        self._changes += 1
        self._pages.pop(page_id, None)
        self._paths.pop(page_id, None)
        self._names = {name: owner for name, owner in self._names.items() if owner != page_id}

    def head(self) -> str:
        """The commit the wiki is at."""
        return self._git("rev-parse", "HEAD").strip()

    def changed_since(self, commit: str) -> list[str]:
        """The files that differ between an older commit and now."""
        return self._git("diff", "--name-only", commit, "HEAD").split()

    def hand_edits(self) -> list[str]:
        """Files changed outside the store and not committed, such as edits in an editor."""
        return [line[3:] for line in self._git("status", "--porcelain").splitlines()]

    # --- one change, one commit ---

    @contextmanager
    def batch(
        self,
        message: str,
        *,
        by: str = "june",
        job: str | None = None,
        change: str | None = None,
        sources: tuple[str, ...] | list[str] = (),
        undoes: str | None = None,
    ) -> Iterator[None]:
        """Several edits that belong together, made as one commit.

        If anything inside fails, none of it happens.
        """
        with self._lock:
            if self._batch is not None:
                yield  # already inside a batch: its commit covers this too
                return
            journal = self.root / ".git" / JOURNAL
            lock = open(self.root / ".git" / "june.lock", "w")
            try:
                if fcntl:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                if self._ref() != self._seen:
                    self._scan()  # another process changed the wiki: build on what it wrote, not on an older copy
                journal.write_text(message)
                self._batch = {"by": by}
                try:
                    yield
                except BaseException:
                    self._git("revert", "--quit", check=False)  # in case an undo was under way
                    self._git("reset", "--quiet", "--hard")
                    self._git("clean", "--quiet", "-fd")
                    self._scan()
                    raise
                self._git("add", "--all")
                if self._git("status", "--porcelain").strip():
                    trailers = [
                        ("June-Job", job),
                        ("June-Change", change),
                        ("June-Sources", ", ".join(sources)),
                        ("June-Undoes", undoes),
                    ]
                    footer = "\n".join(f"{key}: {value}" for key, value in trailers if value)
                    self._git("commit", "--quiet", "-m", message + ("\n\n" + footer if footer else ""), by=by)
                self._seen = self._ref()
            finally:
                self._batch = None
                journal.unlink(missing_ok=True)
                lock.close()

    def _write(self, page: Page, keep_time: bool = False) -> None:
        if not keep_time:
            page.updated = _now()
        path = self._paths.get(page.id)
        wanted = self.root / FOLDERS[page.kind] / f"{pagefile.slug(page.title)}.md"
        named_for_title = path is not None and re.fullmatch(re.escape(wanted.stem) + r"(-\d+)?", path.stem)
        if path is None or path.parent != wanted.parent or not named_for_title:
            number = 1
            while wanted.exists() and wanted != path:
                number += 1
                wanted = wanted.with_name(f"{pagefile.slug(page.title)}-{number}.md")
            if path is not None and path != wanted:
                wanted.parent.mkdir(parents=True, exist_ok=True)
                self._git("mv", str(path.relative_to(self.root)), str(wanted.relative_to(self.root)))
            path = wanted
        for fact in page.facts:  # the one place a page is written: no caller can put a label in a file as it came
            if fact.source is not None:
                fact.source = pagefile.Source(fact.source.kind, fact.source.id, pagefile.source_title(fact.source.title, fact.source.kind))
        text = pagefile.render(page)  # refuses a page that would not read back
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_suffix(".tmp")
        scratch.write_text(text, encoding="utf-8")
        scratch.replace(path)
        self._remember(page, path)

    # --- reading ---

    def get(self, page_id: str) -> Page:
        self._fresh()
        page = self._pages.get(page_id)
        if page is None:
            raise NoSuchPage(page_id)
        return copy.deepcopy(page)

    def pages(self) -> list[Page]:
        self._fresh()
        return [copy.deepcopy(page) for page in self._pages.values()]

    def clean_source_titles(self) -> int:
        """Rewrite the pages whose source labels ``pagefile.source_title`` changes (a label written when fewer things were
        taken out of one), as one commit with a plain message. Returns how many labels changed; nothing is written, and
        nothing committed, when none do. The history of the wiki still holds the old labels (see ``memory/sourcelabels.py``)."""
        known: dict[tuple[str, str], str] = {}

        def cleaned(source) -> str:
            key = (source.kind, source.title)
            if key not in known:
                known[key] = pagefile.source_title(source.title, source.kind)
            return known[key]

        with self._lock:
            dirty = [page.id for page in self.peek_pages() if any(f.source and cleaned(f.source) != f.source.title for f in page.facts)]
            if not dirty:
                return 0
            count = 0
            with self.batch("Take private details out of source labels"):
                for page_id in dirty:
                    page = self.get(page_id)
                    count += sum(1 for f in page.facts if f.source and cleaned(f.source) != f.source.title)
                    self._write(page)  # the writer cleans each label
            return count

    def find(self, name: str) -> Page | None:
        """The page with this title or alias, whatever its case."""
        self._fresh()
        page_id = self._names.get(name.strip().casefold())
        return self.get(page_id) if page_id else None

    # The three below read without copying, for code that only looks. ``get`` copies the whole page, which on a page of
    # thousands of facts (the calendar, the reminders) is most of what an import costs. A page is never changed once it
    # is kept (a change is made on a copy and kept in its place), so what they return is a picture that stays as it was.
    # Never change it.

    def id_of(self, name: str) -> str | None:
        """The id of the page with this title or alias, whatever its case, or None."""
        self._fresh()
        return self._names.get(name.strip().casefold())

    def peek(self, page_id: str) -> Page:
        """The page as it is kept, for reading only. ``NoSuchPage`` if there is none."""
        self._fresh()
        page = self._pages.get(page_id)
        if page is None:
            raise NoSuchPage(page_id)
        return page

    def peek_pages(self) -> list[Page]:
        """Every page as it is kept, for reading only."""
        self._fresh()
        return list(self._pages.values())

    def path_of(self, page_id: str) -> Path:
        if page_id not in self._paths:
            raise NoSuchPage(page_id)
        return self._paths[page_id]

    # --- changing ---

    def _free(self, name: str, page_id: str | None = None) -> None:
        owner = self._names.get(name.casefold())
        if owner is not None and owner != page_id:
            raise TitleTaken(f"{name!r} is already the name of {self._pages[owner].title!r}")

    @staticmethod
    def _check_words(by: str, *texts: str | None) -> None:
        """Refuse new words from June that stay personal (``personal.py``), before anything changes: a refusal inside a
        change would roll the whole change back. What you write yourself stays as you wrote it."""
        if by != "you" and personal.stays_personal(*texts):
            personal.left_out()
            raise StaysPersonal(personal.REFUSED)

    def _new_id(self, prefix: str, taken) -> str:
        while True:
            fresh = f"{prefix}_{secrets.token_hex(4)}"
            if fresh not in taken:
                return fresh

    def _fact_ids(self, page: Page) -> set[str]:
        """The fact ids on this page, current and replaced, so a new one is new."""
        return {fact.id for fact in page.facts} | {past.replaced_by for past in page.history if past.replaced_by}

    def create(
        self, kind: str, title: str, *, summary: str = "", aliases: tuple[str, ...] | list[str] = (), by: str = "june",
        origin: str | None = None, **commit,
    ) -> Page:
        """A new page. ``origin`` is where its summary came from (see ``origin_for``)."""
        self._check_words(by, title, summary, *aliases)
        with self.batch(f"Add {title}", by=by, **commit):
            for name in (title, *aliases):
                self._free(name)
            page = Page(
                id=self._new_id("pg", self._pages),
                kind=kind,
                title=title,
                created=_now().date(),
                updated=_now(),
                summary=summary,
                summary_by=by,
                summary_origin=origin_for(by, None, origin) if summary else None,
                aliases=list(aliases),
            )
            self._write(page)
            return copy.deepcopy(page)

    def put(self, page: Page, *, by: str = "june", **commit) -> Page:
        """Write a whole page as given: its id, its facts, its times.

        For bringing pages in from somewhere else (the importer, sample data).
        Everyday changes go through the methods below, which keep the rules.
        """
        summary = page.summary if page.summary_by != "you" else ""
        self._check_words(by, page.title, *page.aliases, summary, *(fact.text for fact in page.facts if fact.set_by != "you"))
        with self.batch(f"Write {page.title}", by=by, **commit):
            for name in (page.title, *page.aliases):
                self._free(name, page.id)
            page = copy.deepcopy(page)
            self._write(page, keep_time=True)
            return copy.deepcopy(page)

    def set_images(self, page_id: str, add: list[str], remove: list[str], *, by: str = "june", **commit) -> Page:
        """Add and remove the images shown on a page. Images are named by id; the
        bytes live outside the wiki."""
        page = self.get(page_id)
        kept = [image for image in page.images if image not in remove]
        wanted = kept + [image for image in add if image not in kept]
        if wanted == page.images:
            return page
        with self.batch(f"Change the images on {page.title}", by=by, **commit):
            page = self.get(page_id)  # as it is under the lock: another process may have changed it
            kept = [image for image in page.images if image not in remove]
            page.images = kept + [image for image in add if image not in kept]
            self._write(page)
            return copy.deepcopy(page)

    def add_fact(
        self,
        page_id: str,
        text: str,
        *,
        date: dt.date | None = None,
        by: str = "june",
        source: Source | None = None,
        image: Image | None = None,
        origin: str | None = None,
        categories: list[str] | None = None,
        **commit,
    ) -> Fact:
        """A new fact. ``origin`` says where it came from: see ``origin_for`` for what it is when left out.
        ``categories`` says what it is about (``categories.py``); left out, the rules decide for anything that isn't
        yours."""
        self._check_words(by, text)
        # Read the page and change it as one step. Read before the lock and another writer's batch
        # can commit in between, and this write puts the older copy of the page back.
        with self._lock:
            page = self.get(page_id)
            if by == "june" and source is None:
                raise WikiError("June needs a source for every fact it adds")
            key = _decision_key(source, text) or ""
            if by == "june" and self._decisions(page_id).get(key) == "removed":
                # Refused before any change starts: a refusal inside one would roll the whole change back.
                raise Removed(f"{page.title}: you took these words out in the review list")
            refused = False
            with self.batch(f"Add a fact to {page.title}", by=by, **commit):
                page = self.get(page_id)  # as it is under the lock: another process may have changed it
                decided = self._decisions(page_id).get(key) if by == "june" else None
                if decided == "removed":
                    refused = True  # removed since the check above: nothing is written, and nothing rolls back
                else:
                    fact = Fact(
                        id=self._new_id("fact", self._fact_ids(page)),
                        date=date or _now().date(),
                        text=text,
                        set_by=by,
                        source=source,
                        image=image,
                        origin=origin_for(by, source, origin),
                    )
                    fact.categories = _tagged(fact, categories)
                    fact.kept = decided == "kept"
                    page.facts.append(fact)
                    self._write(page)
            if refused:
                raise Removed(f"{page.title}: you took these words out in the review list")
            return copy.deepcopy(fact)

    def add_facts(self, page_id: str, specs: list[dict], *, by: str = "june", **commit) -> list[Fact | None]:
        """Several new facts on one page, with the page read, rendered and written once, not once for each fact. A spec
        has what ``add_fact`` takes: ``text``, ``date``, ``source``, ``image``, ``origin``, ``categories``. The answer has
        one entry for each spec, in order: the fact made, or ``None`` for one you took out in the review list (``add_fact``
        raises ``Removed`` for that) or one that stays personal (``add_fact`` raises ``StaysPersonal``: counted, and named
        nowhere). Each fact is checked (``pagefile.check_fact``) before anything is written, so one that cannot be written
        stops the lot before any change."""
        refused: set[int] = set()
        for number, spec in enumerate(specs):
            try:
                self._check_words(by, spec["text"])
            except StaysPersonal:
                refused.add(number)  # left out before anything changes; the page's other facts still go in
        with self._lock:
            title = self.peek(page_id).title
            if by == "june" and any(spec.get("source") is None for spec in specs):
                raise WikiError("June needs a source for every fact it adds")
            with self.batch(f"Add facts to {title}", by=by, **commit):
                page = self.get(page_id)  # as it is under the lock: another process may have changed it
                decisions = self._decisions(page_id) if by == "june" else {}
                taken = self._fact_ids(page)
                made: list[Fact | None] = []
                for number, spec in enumerate(specs):
                    if number in refused:
                        made.append(None)  # it stays personal
                        continue
                    source, text = spec.get("source"), spec["text"]
                    decided = decisions.get(_decision_key(source, text) or "")
                    if decided == "removed":
                        made.append(None)  # taken out in the review list: sent again, it stays out
                        continue
                    fact = Fact(
                        id=self._new_id("fact", taken),
                        date=spec.get("date") or _now().date(),
                        text=text,
                        set_by=by,
                        source=source,
                        image=spec.get("image"),
                        origin=origin_for(by, source, spec.get("origin")),
                    )
                    taken.add(fact.id)
                    fact.categories = _tagged(fact, spec.get("categories"))
                    fact.kept = decided == "kept"
                    pagefile.check_fact(fact)
                    page.facts.append(fact)
                    made.append(fact)
                if any(fact is not None for fact in made):
                    self._write(page)
            return [copy.deepcopy(fact) if fact is not None else None for fact in made]

    def _fact(self, page: Page, fact_id: str, by: str) -> Fact:
        fact = next((fact for fact in page.facts if fact.id == fact_id), None)
        if fact is None:
            raise NoSuchFact(fact_id)
        if by == "june" and fact.set_by == "you":
            raise OwnersWord(f"{page.title}: you set this fact, so June leaves it alone")
        return fact

    def replace_fact(
        self,
        page_id: str,
        fact_id: str,
        text: str,
        *,
        date: dt.date | None = None,
        by: str = "june",
        source: Source | None = None,
        origin: str | None = None,
        categories: list[str] | None = None,
        **commit,
    ) -> Fact:
        """A newer version of a fact. The old words move to the page's history."""
        self._check_words(by, text)
        page = self.get(page_id)
        old = self._fact(page, fact_id, by)
        if by == "june" and source is None:
            raise WikiError("June needs a source for every fact it adds")
        with self.batch(f"Update a fact on {page.title}", by=by, **commit):
            page = self.get(page_id)
            old = self._fact(page, fact_id, by)
            new = Fact(
                id=self._new_id("fact", self._fact_ids(page)),
                date=date or _now().date(),
                text=text,
                set_by=by,
                source=source,
                origin=origin_for(by, source, origin),
            )
            new.categories = _tagged(new, categories)
            page.facts[page.facts.index(old)] = new
            page.history.append(Past(date=new.date, text=old.text, replaced_by=new.id))
            self._write(page)
            return copy.deepcopy(new)

    def remove_fact(self, page_id: str, fact_id: str, *, by: str = "june", **commit) -> None:
        page = self.get(page_id)
        fact = self._fact(page, fact_id, by)
        with self.batch(f"Remove a fact from {page.title}", by=by, **commit):
            page = self.get(page_id)
            fact = self._fact(page, fact_id, by)
            page.facts.remove(fact)
            page.history.append(Past(date=_now().date(), text=fact.text))
            self._write(page)

    def forget_fact(self, page_id: str, fact_id: str, *, by: str = "june", **commit) -> None:
        """Take a fact out as if it had never been added: it isn't kept in the page's history as "no longer true",
        and nothing else in the history is touched. For the undo of a fact June just noted."""
        page = self.get(page_id)
        fact = self._fact(page, fact_id, by)
        with self.batch(f"Forget a fact on {page.title}", by=by, **commit):
            page.facts.remove(fact)
            self._write(page)

    def scrub_history(self, page_id: str, texts: set[str], **commit) -> None:
        """Take lines out of a page's history, for facts that must be forgotten rather than kept as "no longer true"."""
        page = self.get(page_id)
        kept = [past for past in page.history if past.replaced_by or past.text not in texts]
        if len(kept) == len(page.history):
            return
        with self.batch(f"Forget old words on {page.title}", **commit):
            page = self.get(page_id)
            kept = [past for past in page.history if past.replaced_by or past.text not in texts]
            page.history = kept
            self._write(page, keep_time=True)

    def set_summary(self, page_id: str, summary: str, *, by: str = "june", origin: str | None = None, **commit) -> Page:
        """``origin`` is where the words came from: for a summary June writes from the page's facts, the
        least trusted of them (``least_trusted``). Left out, a summary June writes counts as outside."""
        self._check_words(by, summary)
        page = self.get(page_id)
        if by == "june" and page.summary_by == "you":
            raise OwnersWord(f"{page.title}: you wrote this summary, so June leaves it alone")
        with self.batch(f"Rewrite the summary of {page.title}", by=by, **commit):
            page = self.get(page_id)
            if by == "june" and page.summary_by == "you":
                raise OwnersWord(f"{page.title}: you wrote this summary, so June leaves it alone")
            page.summary, page.summary_by = summary, by
            page.summary_origin = origin_for(by, None, origin)
            self._write(page)
            return copy.deepcopy(page)

    def set_categories(self, page_id: str, fact_id: str, names: list[str], *, by: str = "you", **commit) -> Fact:
        """Say what a fact is about (``[]``: none of health, money, location). What you decide stays: the tagger
        only looks at facts nobody has decided on."""
        names = categories.clean(names)
        title = self.get(page_id).title
        with self.batch(f"Tag a fact on {title}", by=by, **commit):
            page = self.get(page_id)  # as it is under the lock: another process may have changed it
            fact = self._fact(page, fact_id, by)
            if fact.categories != names:
                fact.categories = names
                self._write(page, keep_time=True)
            return copy.deepcopy(fact)

    def tag_untagged(self, **commit) -> int:
        """Give the rules' tags to every fact nobody has decided on yet, in one commit. Returns how many facts changed.
        The pages are read again under the lock, so a change another process just made (a review decision) is kept."""
        if not any(fact.categories is None and fact.origin != "yours" for page in self.pages() for fact in page.facts):
            return 0  # a hint only: nothing is decided from this look
        changed = 0
        with self.batch("Tag facts by what they are about", **commit):
            for page in self.pages():
                todo = [fact for fact in page.facts if fact.categories is None and fact.origin != "yours"]
                for fact in todo:
                    fact.categories = categories.rules_for(fact)
                if todo:
                    self._write(page, keep_time=True)
                    changed += len(todo)
        return changed

    def _review_file(self, page_id: str) -> Path:
        return self.root / REVIEW_FOLDER / f"{page_id}.json"

    def _decisions(self, page_id: str) -> dict[str, str]:
        """What you decided in the review list about one page's facts, by source and words. One file per page, so
        undoing a change to one page never runs into a review of another."""
        try:
            found = json.loads(self._review_file(page_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(key): str(value) for key, value in found.items()} if isinstance(found, dict) else {}

    def _write_decisions(self, page_id: str, found: dict[str, str]) -> None:
        path = self._review_file(page_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    def _decide(self, page_id: str, fact: Fact, decision: str) -> None:
        """Keep a review decision in the wiki, inside the change it belongs to, so a source that sends the same
        words again (the phone resends the calendar) gets the same answer, and undoing the change undoes it."""
        key = _decision_key(fact.source, fact.text)
        if key is None:
            return
        found = self._decisions(page_id)
        found[key] = decision
        self._write_decisions(page_id, found)

    def _move_decisions(self, from_page: str, to_page: str) -> None:
        """A merge moves facts to another page: what you decided about them goes with them (and comes back with an undo,
        since it is in the same commit). Only the two pages' files change."""
        moved = self._decisions(from_page)
        if moved:
            self._write_decisions(to_page, {**self._decisions(to_page), **moved})

    def keep_fact(self, page_id: str, fact_id: str, *, by: str = "you", **commit) -> Fact:
        """You looked at a fact in the review list and kept it. It still counts as where it came from; it is only
        no longer held back. A fact from before June kept track is kept as outside."""
        with self._lock:
            page = self.get(page_id)
            fact = next((fact for fact in page.facts if fact.id == fact_id), None)
            if fact is None:
                raise NoSuchFact(fact_id)
            if fact.set_by == "you" or fact.kept:
                return copy.deepcopy(fact)
            with self.batch(f"Keep a fact on {page.title}", by=by, **commit):
                page = self.get(page_id)
                fact = next((fact for fact in page.facts if fact.id == fact_id), None)
                if fact is None:
                    raise NoSuchFact(fact_id)
                fact.origin, fact.kept = fact.origin or "outside", True
                self._decide(page_id, fact, "kept")
                self._write(page, keep_time=True)
                return copy.deepcopy(fact)

    def forget_fact(self, page_id: str, fact_id: str, *, by: str = "you", **commit) -> None:
        """Take a fact out and leave no line of it in the page's history: for words that should never have been
        kept, such as an order from someone's mail. Git still has it, as it has every change."""
        with self._lock:
            page = self.get(page_id)
            fact = self._fact(page, fact_id, by)
            with self.batch(f"Forget a fact on {page.title}", by=by, **commit):
                page = self.get(page_id)
                fact = self._fact(page, fact_id, by)
                page.facts.remove(fact)
                self._decide(page_id, fact, "removed")
                self._write(page)

    def link(self, page_id: str, title: str, *, by: str = "june", **commit) -> None:
        """List another page under Links. The other page does not have to exist yet."""
        page = self.get(page_id)
        if title in page.linked_titles():
            return
        with self.batch(f"Link {page.title} to {title}", by=by, **commit):
            page = self.get(page_id)
            if title in page.linked_titles():
                return
            page.links.append(title)
            self._write(page)

    def rename(self, page_id: str, title: str, *, by: str = "june", **commit) -> Page:
        """Give a page a new title. The old one stays as an alias, the file moves,
        and every page that linked to the old title links to the new one."""
        self._check_words(by, title)
        page = self.get(page_id)
        old = page.title
        if title == old:
            return page
        with self.batch(f"Rename {old} to {title}", by=by, **commit):
            self._free(title, page_id)
            page = self.get(page_id)
            old = page.title
            page.aliases = [alias for alias in page.aliases if alias.casefold() != title.casefold()]
            if old.casefold() != title.casefold():
                page.aliases.append(old)
            page.title = title
            self._write(page)
            for other in self.pages():
                if other.id == page_id or old not in other.linked_titles():
                    continue
                marked, renamed = f"[[{old}]]", f"[[{title}]]"
                other.summary = other.summary.replace(marked, renamed)
                for fact in other.facts:
                    fact.text = fact.text.replace(marked, renamed)
                other.links = [title if linked == old else linked for linked in other.links]
                self._write(other)
            return copy.deepcopy(page)

    def merge(self, keep_id: str, drop_id: str, *, by: str = "june", agree=None, **commit) -> tuple[Page, list[str]]:
        """Fold one page into another, as one change. Returns the merged page and the ids of the facts
        that came across.

        The facts, history, links and images of ``drop_id`` come across, its title and aliases stay
        as aliases of ``keep_id`` (so links to it still work), a line in History says so, and its
        file goes. Undoing the change brings both pages back as they were.

        June refuses when either page holds your words: a fact you set, or a summary you wrote.
        Both pages are read and checked inside the store's lock, so an edit saved at the same moment
        is never lost: it is either in the merge or comes after it. ``agree(keep, drop)`` is asked
        there too, with the pages as they are now: if it says no, nothing is merged (ChangedSince).
        That is how a yes given about some pages is only ever used for those pages.
        """
        if keep_id == drop_id:
            raise WikiError("A page can't be merged into itself")
        # Only the commit message is read before the lock; what is merged is decided inside it.
        known = {page_id: self._pages[page_id].title if page_id in self._pages else page_id for page_id in (keep_id, drop_id)}
        with self.batch(f"Merge {known[drop_id]} into {known[keep_id]}", by=by, **commit):
            keep, drop = self.get(keep_id), self.get(drop_id)
            if keep.kind != drop.kind:
                raise WikiError(f"{keep.title} and {drop.title} are different kinds of page")
            if agree is not None and not agree(keep, drop):
                raise ChangedSince(f"{keep.title} and {drop.title} changed since they were looked at")
            if by == "june":
                for page in (keep, drop):
                    if page.summary and page.summary_by == "you":
                        raise OwnersWord(f"{page.title}: you wrote this summary, so June leaves it alone")
                    if any(fact.set_by == "you" for fact in page.facts):
                        raise OwnersWord(f"{page.title}: it holds facts you set, so June leaves it alone")
            taken = self._fact_ids(keep)
            if any(fact.id in taken for fact in drop.facts):
                raise WikiError(f"{keep.title} and {drop.title} share a fact id")
            moved = [fact.id for fact in drop.facts]
            self._move_decisions(drop.id, keep.id)
            keep.facts += drop.facts
            keep.history += [*drop.history, Past(date=_now().date(), text=f'Merged with "{drop.title}".')]
            names = {keep.title.casefold(), *(alias.casefold() for alias in keep.aliases)}
            for name in (drop.title, *drop.aliases):
                if name.casefold() not in names:
                    keep.aliases.append(name)
                    names.add(name.casefold())
            skip = {keep.title.casefold(), drop.title.casefold()}
            for link in drop.links:
                if link.casefold() not in skip and link not in keep.links:
                    keep.links.append(link)
            keep.images += [image for image in drop.images if image not in keep.images]
            keep.merged_from += [drop.id, *drop.merged_from]
            keep.created = min(keep.created, drop.created)
            if not keep.summary and drop.summary:
                keep.summary, keep.summary_by, keep.summary_origin = drop.summary, drop.summary_by, drop.summary_origin
            path = self._paths[drop_id]
            self._forget(drop_id)  # before the write, so the name is no longer taken
            path.unlink(missing_ok=True)
            self._write(keep)
            return copy.deepcopy(keep), moved

    # --- undoing ---

    def commits_of(self, change: str) -> list[str]:
        """The commits that carry this change id, newest first."""
        found = self._git("log", "--format=%H", "--fixed-strings", f"--grep=June-Change: {change}").split()
        # --grep matches anywhere in the message; keep only real trailer lines.
        return [sha for sha in found if f"June-Change: {change}" in self._git("log", "-1", "--format=%B", sha).splitlines()]

    def facts_added_by(self, change: str) -> list[tuple[str, str]]:
        """``(page id, fact id)`` of the facts a change added that are still on their pages: what is left of it, when
        later changes took some away (so reverting the change as a whole can't be clean any more)."""
        added: set[str] = set()
        for sha in self.commits_of(change):
            for line in self._git("show", "--format=", "-U0", sha).splitlines():
                if line.startswith("+") and not line.startswith("+++"):
                    added.update(re.findall(r"\^(fact_[A-Za-z0-9_]+)", line))
        self._fresh()
        return [(page.id, fact.id) for page in self._pages.values() for fact in page.facts if fact.id in added]

    def undo(self, change: str, *, by: str = "you") -> list[str]:
        """Take back everything committed under a change id. Returns the files touched."""
        commits = self.commits_of(change)
        if not commits:
            raise WikiError(f"No change called {change}")
        before = self.head()
        with self.batch(f"Undo {change}", by=by, undoes=change):
            for sha in commits:
                if self._run("revert", "--no-commit", sha).returncode != 0 and not self._settled():
                    # Later changes built on this one. The batch puts everything back.
                    raise UndoConflict(f"{change} cannot be undone cleanly: later changes built on it")
            self._scan()
        return self.changed_since(before)

    def _settled(self) -> bool:
        """After a revert stopped on conflicts: whether they were only page header lines or tags (see ``_settle``),
        now settled so the undo can go on."""
        names = self._git("diff", "--name-only", "--diff-filter=U", check=False).split()
        if not names:
            return False
        for name in names:
            if self._tags_only_delete(name):
                continue
            try:
                settled = _settle((self.root / name).read_text(encoding="utf-8"))
            except OSError:
                return False
            if settled is None:
                return False
            (self.root / name).write_text(settled, encoding="utf-8")
            self._git("add", "--", name)
        self._git("revert", "--quit", check=False)
        return True

    def _tags_only_delete(self, name: str) -> bool:
        """The undo deletes a page that later edits changed only by tagging its facts (git reports a file changed on one
        side and deleted on the other, with no markers in it). The undo wins: the page goes."""
        stages = self._git("ls-files", "-u", "--", name, check=False).split("\n")
        if sorted(line.split()[2] for line in stages if line.strip()) != ["1", "2"]:
            return False
        base, ours = (self._git("show", f":{stage}:{name}", check=False) for stage in ("1", "2"))
        if _untagged(ours) != _untagged(base):
            return False
        self._git("rm", "-q", "-f", "--", name)
        return True

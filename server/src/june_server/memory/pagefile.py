"""A wiki page as a markdown file, and back.

The format is in server/docs/memory.md. It is ordinary markdown that reads
well in any editor, but it is also strict: one fact per line, each ending in
its id, so a page can be read into parts and written back without changing a
byte. ``render(parse(text)) == text`` for every file this module writes.

A fact line, with its optional parts in this order::

    - **2026-11-24** Needs Ethernet. ![Back](img:img_1) [note: Lab notes](src:src_1) {outside} {tags: money} ^fact_8c1d

A fact you set ends in ``(you)`` instead of an origin, since it is always yours. The origin says where a
June fact came from: ``{yours}`` (you said it in chat), ``{your data}`` (your own calendar, reminders,
photos) or ``{outside}`` (someone else's words: mail you got, a text, a web page, a tool, Claude). A line
written before June kept track has none, and counts as outside ("from before"). ``{outside, kept}`` is a
fact you looked at in the review list and kept.

``{tags: health, money}`` says what the fact is about (health, money, location; see ``categories.py``), and
``{tags: none}`` that it was looked at and is about none of them. A line with no tags part has not been decided
yet, which is every line written before tags existed.

Because the optional parts are read from the end of the line, the words of a
fact may not themselves end in something that looks like one of them.
``check`` refuses such a page before it is written.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field

KINDS = ("person", "device", "project", "place")
FOLDERS = {"person": "people", "device": "devices", "project": "projects", "place": "places"}
SOURCE_KINDS = ("mail", "chat", "calendar", "note", "photo", "message", "file", "task", "web", "meeting")
WRITERS = ("june", "you")
CATEGORIES = ("health", "money", "location")  # as in categories.py, which imports nothing from here
# Where a fact came from (contract 0.10). None, on a fact written before June kept track, counts as outside.
ORIGINS = ("yours", "your_data", "outside")
_ORIGIN_WORDS = {"yours": "yours", "your_data": "your data", "outside": "outside"}


class PageFormatError(ValueError):
    """The text is not a page this module can read, or the page cannot be written."""

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(f"line {line}: {message}" if line else message)
        self.line = line


@dataclass
class Source:
    kind: str
    id: str
    title: str


@dataclass
class Image:
    id: str
    alt: str = ""


@dataclass
class Fact:
    id: str
    date: dt.date
    text: str
    set_by: str = "june"
    source: Source | None = None
    image: Image | None = None
    origin: str | None = None  # one of ORIGINS; None: written before June kept track ("from before")
    kept: bool = False  # you looked at it in the review list and kept it
    categories: list[str] | None = None  # health, money, location; [] is none of them, None is not decided yet

    def __post_init__(self) -> None:
        if self.set_by == "you":
            self.origin = "yours"  # what you set is yours, whoever first said it


@dataclass
class Past:
    """A line of history: a fact that stopped being true, or a note such as a merge."""

    date: dt.date
    text: str
    replaced_by: str | None = None


@dataclass
class Page:
    id: str
    kind: str
    title: str
    created: dt.date
    updated: dt.datetime
    summary: str = ""
    summary_by: str = "june"
    summary_origin: str | None = None  # where a summary June wrote came from, as for a fact
    aliases: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    merged_from: list[str] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    history: list[Past] = field(default_factory=list)
    links: list[str] = field(default_factory=list)  # titles under "## Links"

    def __post_init__(self) -> None:
        if self.summary_by == "you":
            self.summary_origin = "yours"

    def linked_titles(self) -> list[str]:
        """Every page this one links to: in its text first, then under Links."""
        found = WIKI_LINK.findall(self.summary)
        for fact in self.facts:
            found += WIKI_LINK.findall(fact.text)
        return list(dict.fromkeys([*found, *self.links]))


# --- what a source's title may hold ----------------------------------------------

SOURCE_TITLE_MOST = 80


def source_title(title: str | None, kind: str = "note", most: int = SOURCE_TITLE_MOST) -> str:
    """What the title of a source may hold: the words with codes, passwords, card numbers, keys and links that sign in
    taken out of the *whole* text first (so a number cut in half at ``most`` can't slip by), on one line, no square
    brackets, at most ``most`` characters. A title with nothing left is the kind of source ("Chat").

    This is the one function that decides it. The page writer (``WikiStore``) and the index call it for every source they
    keep, and what shows a title to a model (a page read over MCP, the "From:" line of a card thread) calls it again, so
    a label written before it was this strict reads clean too. Same words in, same words out: ``source_title(x)`` of its
    own answer is itself."""
    from ..importer import clean  # here, not at the top: the importer imports this module

    return clean(title, most) or kind.title()


# --- the pieces of a line ---------------------------------------------------

WIKI_LINK = re.compile(r"\[\[([^\[\]\n]+)\]\]")

_ID = r"[A-Za-z0-9_]+"
_LABEL = r"((?:\\.|[^\]\\])*)"  # link text; a ] or \ inside it is written \] or \\

_FACT_ID = re.compile(rf" \^(fact_{_ID})$")
_YOU = re.compile(r" \(you\)$")
_TAGS = re.compile(r" \{tags: (none|(?:health|money|location)(?:, (?:health|money|location))*)\}$")
_TAGS_INLINE = re.compile(r" \{tags: [^}\n]*\}( \^fact_[A-Za-z0-9_]+)$")
_ORIGIN = re.compile(r" \{(yours|your data|outside)(, kept)?\}$")
_SOURCE = re.compile(rf" \[({'|'.join(SOURCE_KINDS)}): {_LABEL}\]\(src:(src_{_ID})\)$")
_IMAGE = re.compile(rf" !\[{_LABEL}\]\(img:(img_{_ID})\)$")
_REPLACED = re.compile(rf" → \^(fact_{_ID})$")
_DATED = re.compile(r"^- \*\*(\d{4}-\d{2}-\d{2})\*\* (.*)$")
_LINK_LINE = re.compile(r"^- \[\[([^\[\]\n]+)\]\]$")
_HEADER_KEYS = ("id", "kind", "title", "aliases", "created", "updated", "summary_by", "summary_origin", "images", "merged_from")
_LISTS = ("aliases", "images", "merged_from")


def strip_tags(line: str) -> str:
    """A page line without the tags part of a fact (for telling a change that only tagged a fact from one that edited it)."""
    return _TAGS_INLINE.sub(r"\1", line)


def _escape(label: str) -> str:
    return label.replace("\\", "\\\\").replace("]", "\\]")


def _unescape(label: str) -> str:
    return re.sub(r"\\(.)", r"\1", label)


def _date(text: str, line: int) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise PageFormatError(f"{text!r} is not a date", line) from None


# --- writing ----------------------------------------------------------------


def _one_line(what: str, text: str) -> None:
    if not text.strip() or text != text.strip() or "\n" in text or "\r" in text:
        raise PageFormatError(f"{what} must be one line of text with no space at either end")


def check_fact(fact: Fact) -> None:
    """Raise PageFormatError if the fact would not survive being written and read. ``check`` asks it of each fact of a
    page, and anything that adds several facts at once asks it of each before the page is written, so one odd fact
    stops alone."""
    _one_line("A fact", fact.text)
    if fact.set_by not in WRITERS:
        raise PageFormatError("set_by must be june or you")
    if fact.origin is not None and fact.origin not in ORIGINS:
        raise PageFormatError(f"A fact's origin must be one of {', '.join(ORIGINS)}")
    if fact.set_by == "you" and fact.origin != "yours":
        raise PageFormatError("A fact you set is yours")
    if fact.categories is not None and (
        not set(fact.categories) <= set(CATEGORIES) or len(set(fact.categories)) != len(fact.categories)
    ):
        raise PageFormatError(f"A fact's categories must be from {', '.join(CATEGORIES)}")
    if fact.kept and fact.origin is None and fact.set_by != "you":
        raise PageFormatError("Only a fact with an origin can be marked kept")
    if fact.source and fact.source.kind not in SOURCE_KINDS:
        raise PageFormatError(f"Unknown kind of source: {fact.source.kind!r}")
    tail = " " + fact.text
    # An origin or tags part is read only from the very end of a line, before the id. Words that end like one are
    # fine whenever something else is written after them (a source, an image, "(you)", the fact's own origin or
    # tags), as on pages written before origins existed.
    last = fact.set_by == "june" and fact.origin is None and fact.source is None and fact.image is None
    bare = last and fact.categories is None
    if _YOU.search(tail) or (last and _ORIGIN.search(tail)) or (bare and _TAGS.search(tail)) or _SOURCE.search(tail) or _IMAGE.search(tail) or _FACT_ID.search(tail):
        raise PageFormatError(f"A fact cannot end in something that reads as its own label: {fact.text!r}")
    if fact.source:
        _one_line("A source title", fact.source.title)
    if fact.image and ("\n" in fact.image.alt or fact.image.alt != fact.image.alt.strip()):
        raise PageFormatError("An image's description must be one line")


def check(page: Page) -> None:
    """Raise PageFormatError if the page would not survive being written and read."""
    if page.kind not in KINDS:
        raise PageFormatError(f"kind must be one of {', '.join(KINDS)}")
    if page.summary_by not in WRITERS:
        raise PageFormatError("summary_by must be june or you")
    if page.summary_origin is not None and page.summary_origin not in ORIGINS:
        raise PageFormatError(f"summary_origin must be one of {', '.join(ORIGINS)}")
    if page.summary_by == "you" and page.summary_origin != "yours":
        raise PageFormatError("A summary you wrote is yours")
    if page.updated.tzinfo is None:
        raise PageFormatError("updated needs a time zone")
    for name in (page.title, *page.aliases, *page.links):
        _one_line("A title", name)
        if "[" in name or "]" in name:
            raise PageFormatError(f"A title cannot contain square brackets: {name!r}")
    if page.summary != page.summary.strip() or any(line.startswith("#") for line in page.summary.splitlines()):
        raise PageFormatError("The summary cannot contain headings or start or end with blank space")
    for fact in page.facts:
        check_fact(fact)
    for past in page.history:
        _one_line("A line of history", past.text)
        if _REPLACED.search(" " + past.text):
            raise PageFormatError(f"A line of history cannot end in an arrow to a fact: {past.text!r}")
    ids = [fact.id for fact in page.facts]
    if len(set(ids)) != len(ids):
        raise PageFormatError("Two facts have the same id")


def _fact_line(fact: Fact) -> str:
    line = f"- **{fact.date.isoformat()}** {fact.text}"
    if fact.image:
        line += f" ![{_escape(fact.image.alt)}](img:{fact.image.id})"
    if fact.source:
        line += f" [{fact.source.kind}: {_escape(fact.source.title)}](src:{fact.source.id})"
    if fact.set_by == "you":
        line += " (you)"
    elif fact.origin:
        line += " {" + _ORIGIN_WORDS[fact.origin] + (", kept" if fact.kept else "") + "}"
    if fact.categories is not None:
        line += " {tags: " + (", ".join(fact.categories) or "none") + "}"
    return f"{line} ^{fact.id}"


def render(page: Page) -> str:
    """The page as the text of its file."""
    check(page)
    header = {
        "id": page.id,
        "kind": page.kind,
        "title": page.title,
        "aliases": page.aliases,
        "created": page.created.isoformat(),
        "updated": page.updated.replace(microsecond=0).isoformat(),
        "summary_by": page.summary_by,
        # Only for a summary June wrote: yours is yours. Left out of pages written before 0.10.
        "summary_origin": page.summary_origin if page.summary and page.summary_by != "you" else None,
        "images": page.images,
        "merged_from": page.merged_from,
    }
    lines = ["---"]
    for key in _HEADER_KEYS:
        value = header[key]
        if key in _LISTS:
            if value or key == "aliases":
                # A JSON list is also a YAML one, and survives commas and quotes in a name.
                lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
        elif key == "summary_origin":
            if value:
                lines.append(f"{key}: {value}")
        else:
            lines.append(f"{key}: {value}")
    lines += ["---", "", f"# {page.title}", ""]
    if page.summary:
        lines += [page.summary, ""]
    lines += ["## Facts", ""]
    lines += [_fact_line(fact) for fact in page.facts]
    lines += [""] * bool(page.facts) + ["## History", ""]
    for past in page.history:
        arrow = f" → ^{past.replaced_by}" if past.replaced_by else ""
        lines.append(f"- **{past.date.isoformat()}** {past.text}{arrow}")
    lines += [""] * bool(page.history) + ["## Links", ""]
    lines += [f"- [[{title}]]" for title in page.links]
    return "\n".join(lines).rstrip("\n") + "\n"


# --- reading ----------------------------------------------------------------


def _header(lines: list[str]) -> tuple[dict, int]:
    if not lines or lines[0] != "---":
        raise PageFormatError("a page starts with a --- line", 1)
    values: dict = {}
    for number, line in enumerate(lines[1:], start=2):
        if line == "---":
            return values, number
        key, separator, value = line.partition(": ")
        if not separator or key not in _HEADER_KEYS or key in values:
            raise PageFormatError(f"unexpected header line {line!r}", number)
        if key in _LISTS:
            try:
                value = json.loads(value)
            except ValueError:
                value = None
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise PageFormatError(f"{key} must be a list of names in double quotes", number)
        values[key] = value
    raise PageFormatError("the header has no closing --- line", len(lines))


def _fact(line: str, number: int) -> Fact:
    dated = _DATED.match(line)
    rest = " " + dated.group(2) if dated else ""
    found = _FACT_ID.search(rest)
    if not found:
        raise PageFormatError("a fact line looks like `- **2026-11-24** Words. ^fact_id`", number)
    fact = Fact(id=found.group(1), date=_date(dated.group(1), number), text="")
    rest = rest[: found.start()]
    if found := _TAGS.search(rest):
        fact.categories = [] if found.group(1) == "none" else found.group(1).split(", ")
        rest = rest[: found.start()]
    if _YOU.search(rest):
        fact.set_by, fact.origin, rest = "you", "yours", rest[: _YOU.search(rest).start()]
    elif found := _ORIGIN.search(rest):
        words = {word: origin for origin, word in _ORIGIN_WORDS.items()}
        fact.origin, fact.kept, rest = words[found.group(1)], bool(found.group(2)), rest[: found.start()]
    found = _SOURCE.search(rest)
    if found:
        fact.source = Source(kind=found.group(1), title=_unescape(found.group(2)), id=found.group(3))
        rest = rest[: found.start()]
    found = _IMAGE.search(rest)
    if found:
        fact.image = Image(alt=_unescape(found.group(1)), id=found.group(2))
        rest = rest[: found.start()]
    fact.text = rest.strip()
    if not fact.text:
        raise PageFormatError("a fact needs words", number)
    return fact


def _past(line: str, number: int) -> Past:
    dated = _DATED.match(line)
    if not dated:
        raise PageFormatError("a history line looks like `- **2026-11-24** Words.`", number)
    rest = " " + dated.group(2)
    found = _REPLACED.search(rest)
    text = (rest[: found.start()] if found else rest).strip()
    if not text:
        raise PageFormatError("a history line needs words", number)
    return Past(date=_date(dated.group(1), number), text=text, replaced_by=found.group(1) if found else None)


def parse(text: str) -> Page:
    """Read the text of a page file. Raises PageFormatError, with the line, if it is not one."""
    lines = text.split("\n")
    header, end = _header(lines)
    for key in ("id", "kind", "title", "created", "updated", "summary_by"):
        if key not in header:
            raise PageFormatError(f"the header has no {key}", end)
    try:
        updated = dt.datetime.fromisoformat(header["updated"])
    except ValueError:
        raise PageFormatError(f"{header['updated']!r} is not a time", end) from None
    page = Page(
        id=header["id"],
        kind=header["kind"],
        title=header["title"],
        created=_date(header["created"], end),
        updated=updated,
        summary_by=header["summary_by"],
        summary_origin=header.get("summary_origin"),
        aliases=header.get("aliases", []),
        images=header.get("images", []),
        merged_from=header.get("merged_from", []),
    )

    section, summary, seen = "top", [], []
    for number, line in enumerate(lines[end:], start=end + 1):
        if line.startswith("## "):
            section = line[3:]
            if section not in ("Facts", "History", "Links"):
                raise PageFormatError(f"unknown section {section!r}", number)
            seen.append(section)
        elif section == "top":
            if line.startswith("# "):
                if line[2:] != page.title:
                    raise PageFormatError("the heading must be the title from the header", number)
                section = "summary"
            elif line:
                raise PageFormatError("expected the `# Title` heading", number)
        elif section == "summary":
            summary.append(line)
        elif not line:
            continue
        elif section == "Facts":
            page.facts.append(_fact(line, number))
        elif section == "History":
            page.history.append(_past(line, number))
        else:
            link = _LINK_LINE.match(line)
            if not link:
                raise PageFormatError("a link line looks like `- [[Title]]`", number)
            page.links.append(link.group(1))
    if seen != ["Facts", "History", "Links"]:
        raise PageFormatError("a page has the sections Facts, History and Links, in that order", len(lines))
    page.summary = "\n".join(summary).strip("\n")
    try:
        check(page)
    except PageFormatError as problem:
        raise PageFormatError(str(problem), end) from None
    return page


def slug(title: str) -> str:
    """A file name for a title: lowercase letters and digits, joined by dashes."""
    import unicodedata

    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-") or "page"

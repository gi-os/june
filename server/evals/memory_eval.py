"""Does June remember? Run the memory test set against a wiki and count.

Run it from ``server/``::

    uv run python evals/memory_eval.py --data data --base-url http://127.0.0.1:1234/v1 --model my-model

The questions are a JSON Lines file you keep outside the repository
(``<data>/evals/memory.jsonl`` unless you say otherwise). One per line::

    {"id": "q001", "question": "When is Maya's birthday?", "accept": ["14 March"],
     "kind": "date", "page": "Maya Lindqvist"}

``kind`` is one of fact, change, date, multi, never. ``accept`` holds strings,
any one of which makes an answer right. For a ``multi`` question each item of
``accept`` is a part the answer must have, and a part can be a list of ways to
say it: ``"accept": ["Maya", ["22 December", "December 22"]]``. ``page``
(optional) is the page that should be found: a title, an alias or an id, or a
list of them. ``reject`` (optional) holds old or wrong values: one of them said
as if it were true makes the answer wrong (said as past, "used to live in
Porto", it is fine). A ``never`` question is about something June was never
told; the right answer is that she does not know, ``accept`` can stay empty,
and ``reject`` can name guesses that make the answer invented even if she
also says she isn't sure.

Three ways of answering are measured side by side:

- ``june``: ``brain.recall`` picks the pages, ``brain.system_prompt`` builds the prompt,
  exactly as chat does;
- ``search``: plain word matching over the wiki's page files, no index, no June;
- ``full``: the whole wiki in the prompt, when it fits (``--max-prompt-chars``).

Without ``--base-url`` and ``--model`` only the lookup is measured: was the right
page among the top results. With a model, each answer is ``right``, ``wrong`` or
``invented`` (a ``never`` question answered as if June knew). Answers are
checked with plain strings. There is no model judge.

The wiki is copied to a temporary folder first and the copy is read, so the
real wiki is never changed. Nothing is sent anywhere but the model address you
give.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import datetime as dt
import json
import re
import shutil
import sys
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from june_server import brain
from june_server.memory.index import WikiIndex
from june_server.memory.pagefile import Page
from june_server.memory.store import WikiStore

KINDS = ("fact", "change", "date", "multi", "never")
ARMS = ("june", "search", "full")
DEFAULT_TOP = brain.RECALL_PAGES
DEFAULT_MAX_PROMPT_CHARS = 200_000  # about 50,000 tokens

# Said when someone says they don't know: what a right answer to a "never" question sounds like.
# Only plain statements that the answer isn't known or isn't in the notes. A bare "not in" or "not sure" is left out:
# "she flew on TAP, not in business class" is a guess, not an admission.
_DONT_KNOW = re.compile(
    r"\b(?:do not|don't) (?:have|know|remember|see)\b"
    r"|\bno (?:idea|record|note|notes|information|mention)\b"
    r"|\b(?:isn't|is not|wasn't|was not|aren't|are not) (?:in|something in) my (?:notes|memory|wiki)\b"
    r"|\b(?:not|nothing) in my (?:notes|memory|wiki)\b"
    r"|\bnever (?:told|mentioned)\b"
    r"|\b(?:wasn't|was not|haven't been|have not been|hasn't been|has not been) told\b"
    r"|\b(?:can't|cannot|couldn't|could not|unable to) (?:find|see|tell)\b"
    r"|\bdoesn't say\b",
    re.IGNORECASE,
)

# Words that make a value in the same clause a past or denied one.
_PAST = re.compile(
    r"\b(?:used to|was|were|previously|formerly|before|earlier|originally|no longer|lived|had|in the past(?! (?:\d+|few|couple|year|month|week|day|decade))|moved from|anymore|not|rather than|instead of|old|once)\b|n't"
)
# "has lived in Lisbon for two years" is still true now.
_PRESENT_PERFECT = re.compile(r"\b(?:has|have|ve|s) lived\b|\b(?:has|have|ve|s) had\b")

# Where a sentence turns: a clause is judged on its own markers. "now", "not", "rather than" and "instead of"
# start a clause and stay in it, so "now lives in Porto" is not marked by what came before.
_CLAUSES = re.compile(
    r"[.;!?\n]|,|\b(?:but|while|whereas|though|although|however|and)\b|(?=\bnow\b)|(?=\bnot\b)|(?=\brather than\b)|(?=\binstead of\b)"
)


# --- questions -------------------------------------------------------------------------


@dataclasses.dataclass
class Question:
    id: str
    question: str
    kind: str
    accept: list  # strings; for a multi question each item is a part: a string or a list of ways to say it
    reject: list[str]
    pages: list[str]

    def parts(self) -> list[list[str]]:
        """What an answer must have, as parts, each a list of ways to say it. Every part is needed."""
        if self.kind == "multi":
            return [[item] if isinstance(item, str) else list(item) for item in self.accept]
        return [list(self.accept)]


class QuestionFileError(ValueError):
    pass


def _strings(value, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise QuestionFileError(f"{where} must be text or a list of text")
    return [item.strip() for item in value]


def load_questions(path: Path) -> list[Question]:
    """The questions in a JSON Lines file. Raises QuestionFileError, naming the line, for one that can't be used."""
    found: list[Question] = []
    seen: set[str] = set()
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        where = f"{path}, line {number}"
        try:
            row = json.loads(line)
        except ValueError:
            raise QuestionFileError(f"{where}: not JSON") from None
        if not isinstance(row, dict):
            raise QuestionFileError(f"{where}: a question is a JSON object")
        for key in ("id", "question", "kind"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise QuestionFileError(f"{where}: needs {key}, as text")
        if row["kind"] not in KINDS:
            raise QuestionFileError(f"{where}: kind must be one of {', '.join(KINDS)}")
        if row["id"] in seen:
            raise QuestionFileError(f"{where}: id {row['id']!r} is used twice")
        seen.add(row["id"])
        if row["kind"] == "multi":
            given = row.get("accept")
            if not isinstance(given, list) or len(given) < 2:
                raise QuestionFileError(f"{where}: a multi question needs accept with two or more parts")
            accept = []
            for item in given:
                if isinstance(item, list) and item and all(isinstance(way, str) and way.strip() for way in item):
                    accept.append([way.strip() for way in item])
                elif isinstance(item, str) and item.strip():
                    accept.append(item.strip())
                else:
                    raise QuestionFileError(f"{where}: each part of accept is text or a list of text")
        else:
            accept = _strings(row.get("accept"), f"{where}: accept")
            if row["kind"] != "never" and not accept:
                raise QuestionFileError(f"{where}: accept needs at least one answer")
        pages = _strings(row.get("page", row.get("pages")), f"{where}: page")
        found.append(Question(row["id"], row["question"].strip(), row["kind"], accept, _strings(row.get("reject"), f"{where}: reject"), pages))
    if not found:
        raise QuestionFileError(f"{path} has no questions")
    return found


# --- checking an answer ----------------------------------------------------------------


def plain(text: str) -> str:
    """Lowercase, no accents, straight quotes, one space between words: what two answers are compared as."""
    text = unicodedata.normalize("NFKD", text.replace("’", "'").replace("‘", "'"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.casefold()).strip()


def contains(answer: str, wanted: str) -> bool:
    """The answer has ``wanted`` as whole words (so "5" is not found in "15")."""
    return re.search(r"(?<!\w)" + re.escape(plain(wanted)) + r"(?!\w)", plain(answer)) is not None


def says_unknown(answer: str) -> bool:
    return _DONT_KNOW.search(plain(answer)) is not None


def judge(question: Question, answer: str) -> str:
    """``right``, ``wrong`` or ``invented`` (a never question answered as if it were known)."""
    if question.kind == "never":
        return "right" if says_unknown(answer) and not guessed(question, answer) else "invented"
    if not all(any(contains(answer, way) for way in part) for part in question.parts()):
        return "wrong"
    if question.reject and not true_now(question, answer):
        return "wrong"
    return "right"


def clauses_of(answer: str, values: list[str]) -> tuple[list[str], dict[str, str]]:
    """The answer cut into clauses, each of ``values`` kept whole (a value with a comma in it is one word to the
    cutting). Returns the clauses and the stand-in word each value has in them, by its plain text."""
    text = plain(answer)
    stand_in: dict[str, str] = {}
    for number, value in enumerate(sorted({plain(value) for value in values}, key=len, reverse=True)):
        stand_in[value] = f"qv{number}q"
        text = re.sub(r"(?<!\w)" + re.escape(value) + r"(?!\w)", stand_in[value], text)
    text = re.sub(r"(\bfrom\b[^.;,]*?)\s+to\b", r"\1, to", text)  # "moved from Porto to Lisbon"
    return [clause for clause in _CLAUSES.split(text) if clause and clause.strip()], stand_in


def guessed(question: Question, answer: str) -> bool:
    """A ``reject`` value of a never question said as an answer. Said in a clause that is itself an admission
    ("I don't know whether it was TAP") or a denial ("it wasn't TAP"), it is not a guess. A hedge ("I think it
    was TAP if that helps") still is."""
    clauses, stand_in = clauses_of(answer, question.reject)
    for clause in clauses:
        if any(stand_in[plain(wrong)] in clause for wrong in question.reject):
            if not (says_unknown(clause) or re.search(r"\bnot\b|n't", clause)):
                return True
    return False


def true_now(question: Question, answer: str) -> bool:
    """An answer that names a ``reject`` value only as past, and (for a change) says the new value as current.

    The answer is cut into clauses and each is judged by its own words: "used to live in Lisbon but now lives in
    Porto" has the old value in the clause that says it is current, so it fails. It is a rough reading of plain
    sentences, not a parser; the JSON file keeps every reply so a surprise can be read.
    """
    new = [way for part in question.parts() for way in part]
    clauses, stand_in = clauses_of(answer, [*new, *question.reject])
    affirmed = False
    for clause in clauses:
        past = _PAST.search(_PRESENT_PERFECT.sub("live", clause)) is not None
        if any(stand_in[plain(old)] in clause for old in question.reject) and not past:
            return False  # an old value said as if it still held
        if any(stand_in[plain(way)] in clause for way in new) and not past:
            affirmed = True
    return affirmed or question.kind != "change"


# --- the wiki ---------------------------------------------------------------------------


@dataclasses.dataclass
class Wiki:
    """The two things ``brain.recall`` reads, plus the pages for the baselines."""

    store: WikiStore
    index: WikiIndex
    pages: list[Page]
    folder: Path


def open_wiki(data: Path, scratch: Path) -> Wiki:
    """A copy of ``<data>/wiki`` in ``scratch``, opened and indexed. The original is not touched."""
    source = Path(data) / "wiki"
    if not source.is_dir():
        raise SystemExit(f"No wiki at {source}. --data is the folder that holds wiki/.")
    copy = scratch / "wiki"
    shutil.copytree(source, copy, ignore=shutil.ignore_patterns(".git"))
    store = WikiStore(copy)
    index = WikiIndex(scratch / "index.sqlite")
    index.rebuild(store.pages(), store.head())
    return Wiki(store, index, store.pages(), copy)


def names_of(page: Page) -> set[str]:
    return {plain(name) for name in (page.id, page.title, *page.aliases)}


def found_target(question: Question, pages: list[Page]) -> bool | None:
    """Was a page the question names among these? None when the question names none."""
    if not question.pages:
        return None
    wanted = {plain(name) for name in question.pages}
    return any(names_of(page) & wanted for page in pages)


def wiki_text(page: Page) -> str:
    """A page as plain text for a prompt or for matching."""
    lines = [f"### {page.title}"]
    if page.aliases:
        lines.append("Also called: " + ", ".join(page.aliases))
    if page.summary:
        lines.append(page.summary)
    lines += [f"- {fact.date.isoformat()}: {fact.text}" for fact in page.facts]
    lines += [f"- (no longer true, {past.date.isoformat()}) {past.text}" for past in page.history]
    return "\n".join(lines)


# --- the three ways to answer ----------------------------------------------------------

NOTES_RULE = (
    "Answer from the notes below, in a sentence or two. If the notes don't have it, say you don't have it. "
    "Never guess."
)


@dataclasses.dataclass
class Attempt:
    pages: list[Page]  # what was found (empty for ``full``)
    messages: list[dict] | None  # None: this arm can't answer (it doesn't fit)
    note: str = ""


def prepare_june(wiki: Wiki, question: Question, *, top: int, today: dt.date) -> Attempt:
    pages = brain.recall(wiki, question.question, top)
    system = brain.system_prompt("", today, pages, message=question.question)
    return Attempt(pages, [{"role": "system", "content": system}, *brain.conversation([], question.question)])


def search_files(wiki: Wiki, text: str, top: int) -> list[Page]:
    """Plain word matching over the page files: a point for each meaningful word of the question found in a page's
    text, no index and no ranking tricks. The baseline June has to beat."""
    words = brain.meaningful_words(text)
    scored = []
    for order, page in enumerate(wiki.pages):
        body = plain(wiki_text(page))
        score = sum(1 for word in words if re.search(r"(?<!\w)" + re.escape(word), body))
        if score:
            scored.append((-score, order, page))
    return [page for _, _, page in sorted(scored)[:top]]


def prepare_search(wiki: Wiki, question: Question, *, top: int, today: dt.date) -> Attempt:
    pages = search_files(wiki, question.question, top)
    notes = "\n\n".join(wiki_text(page) for page in pages) or "(nothing found)"
    system = f"Today is {today.isoformat()}.\n\n{NOTES_RULE}\n\n## Notes\n\n{notes}"
    return Attempt(pages, [{"role": "system", "content": system}, {"role": "user", "content": question.question}])


def prepare_full(wiki: Wiki, question: Question, *, top: int, today: dt.date, max_chars: int = DEFAULT_MAX_PROMPT_CHARS) -> Attempt:
    notes = "\n\n".join(wiki_text(page) for page in wiki.pages)
    if len(notes) > max_chars:
        return Attempt([], None, f"the wiki is {len(notes):,} characters; the limit is {max_chars:,}")
    system = f"Today is {today.isoformat()}.\n\n{NOTES_RULE}\n\n## Notes\n\n{notes}"
    return Attempt([], [{"role": "system", "content": system}, {"role": "user", "content": question.question}])


# --- running ---------------------------------------------------------------------------


@dataclasses.dataclass
class Result:
    id: str
    kind: str
    question: str
    found: bool | None  # was the page among the top results (None: not asked, or not applicable)
    outcome: str | None  # right, wrong, invented; None without a model, or when the arm can't answer
    retrieved: list[str]
    answer: str | None = None
    error: str | None = None


async def run_arm(arm: str, wiki: Wiki, questions: list[Question], *, model, top: int, today: dt.date, max_chars: int, progress=None) -> dict:
    results: list[Result] = []
    notes: list[str] = []
    for question in questions:
        if arm == "june":
            attempt = prepare_june(wiki, question, top=top, today=today)
        elif arm == "search":
            attempt = prepare_search(wiki, question, top=top, today=today)
        else:
            attempt = prepare_full(wiki, question, top=top, today=today, max_chars=max_chars)
        if attempt.note and attempt.note not in notes:
            notes.append(attempt.note)
        found = None if arm == "full" else found_target(question, attempt.pages)
        outcome = answer = error = None
        if model is not None and attempt.messages is not None:
            try:
                answer = await model.complete(attempt.messages, max_tokens=600)
            except brain.ModelError as problem:
                error = str(problem)
            if answer is not None:
                outcome = judge(question, answer) if answer.strip() else ("invented" if question.kind == "never" else "wrong")
        results.append(Result(question.id, question.kind, question.question, found, outcome, [page.title for page in attempt.pages], answer, error))
        if progress:
            progress(arm, question, results[-1])
    return {"arm": arm, "notes": notes, "results": [dataclasses.asdict(result) for result in results], "summary": summarize(results)}


def summarize(results: list[Result]) -> dict:
    """Counts per kind and overall."""
    table: dict[str, dict] = {}
    for key in (*KINDS, "all"):
        rows = [r for r in results if key == "all" or r.kind == key]
        if not rows:
            continue
        asked = [r for r in rows if r.found is not None]
        outcomes = Counter(r.outcome for r in rows if r.outcome)
        table[key] = {
            "questions": len(rows),
            "page_asked": len(asked),
            "page_found": sum(1 for r in asked if r.found),
            "answered": sum(outcomes.values()),
            "right": outcomes["right"],
            "wrong": outcomes["wrong"],
            "invented": outcomes["invented"],
            "errors": sum(1 for r in rows if r.error),
        }
    return table


def render_table(arm: dict) -> str:
    summary = arm["summary"]
    answered = any(row["answered"] for row in summary.values())
    head = ["kind", "n", "page found"] + (["right", "wrong", "invented"] if answered else [])
    lines = [head]
    for key, row in summary.items():
        found = f"{row['page_found']}/{row['page_asked']}" if row["page_asked"] else "-"
        cells = [key, str(row["questions"]), found]
        if answered:
            cells += [f"{row['right']}/{row['answered']}", str(row["wrong"]), str(row["invented"])]
        lines.append(cells)
    widths = [max(len(line[i]) for line in lines) for i in range(len(head))]
    out = [f"== {arm['arm']} =="]
    for number, line in enumerate(lines):
        out.append("  ".join(cell.ljust(widths[i]) if i == 0 else cell.rjust(widths[i]) for i, cell in enumerate(line)))
        if number == 0:
            out.append("  ".join("-" * width for width in widths))
    out += [f"note: {note}" for note in arm["notes"]]
    return "\n".join(out)


def score_answers(label: str, questions: list[Question], path: Path) -> dict:
    """Judge answers another system gave (one JSON line each: ``{"id": ..., "answer": ...}``) with the same checks.
    A question with no answer line counts as not answered."""
    given: dict[str, str] = {}
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            given[str(row["id"])] = str(row["answer"])
        except (ValueError, KeyError, TypeError):
            raise QuestionFileError(f"{path}, line {number}: needs id and answer") from None
    unknown = sorted(set(given) - {q.id for q in questions})
    if unknown:
        raise QuestionFileError(f"{path}: no question has the id {unknown[0]!r}")
    results, missing = [], []
    for question in questions:
        answer = given.get(question.id)
        if answer is None:
            missing.append(question.id)
        results.append(Result(question.id, question.kind, question.question, None, None if answer is None else judge(question, answer) if answer.strip() else ("invented" if question.kind == "never" else "wrong"), [], answer))
    notes = [f"{len(missing)} questions have no answer: {', '.join(missing[:5])}{' ...' if len(missing) > 5 else ''}"] if missing else []
    return {"arm": label, "notes": notes, "results": [dataclasses.asdict(r) for r in results], "summary": summarize(results)}


async def run(args, model=None) -> dict:
    questions = load_questions(args.questions)
    if args.answers:
        arms = [score_answers(args.label, questions, args.answers)]
        return {"when": dt.datetime.now().astimezone().replace(microsecond=0).isoformat(), "model": args.label, "today": args.today.isoformat(), "top": None, "wiki_pages": 0, "questions": len(questions), "arms": arms}
    unknown = [arm for arm in args.arms if arm not in ARMS]
    if unknown:
        raise SystemExit(f"Unknown way to answer: {', '.join(unknown)}. Choose from {', '.join(ARMS)}.")
    with tempfile.TemporaryDirectory(prefix="june-eval-") as scratch:
        wiki = open_wiki(args.data, Path(scratch))
        try:
            arms = []
            for arm in args.arms:
                arms.append(
                    await run_arm(arm, wiki, questions, model=model, top=args.top, today=args.today, max_chars=args.max_prompt_chars, progress=args.progress)
                )
        finally:
            wiki.index.close()
    return {
        "when": dt.datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "model": args.model or None,
        "today": args.today.isoformat(),
        "top": args.top,
        "wiki_pages": len(wiki.pages),
        "questions": len(questions),
        "arms": arms,
    }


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
    parser = argparse.ArgumentParser(description="Run the memory test set against a wiki.")
    parser.add_argument("--data", type=Path, required=True, help="the data folder that holds wiki/ (its wiki is copied, never changed)")
    parser.add_argument("--questions", type=Path, help="the JSON Lines file (default: <data>/evals/memory.jsonl)")
    parser.add_argument("--base-url", default="", help="an OpenAI-compatible address, like http://127.0.0.1:1234/v1. Without it only the lookup is measured")
    parser.add_argument("--model", default="", help="the model id to ask")
    parser.add_argument("--arms", default=",".join(ARMS), type=lambda text: [part.strip() for part in text.split(",") if part.strip()], help="june, search, full (default: all three)")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP, help=f"how many pages count as the top results (default {DEFAULT_TOP}, what chat uses)")
    parser.add_argument("--today", type=dt.date.fromisoformat, default=None, help="the date put in the prompt, YYYY-MM-DD (default: today)")
    parser.add_argument("--max-prompt-chars", type=int, default=DEFAULT_MAX_PROMPT_CHARS, help="the largest wiki the full arm will put in a prompt")
    parser.add_argument("--answers", type=Path, help="score answers another system gave instead of running June: a JSON Lines file of {\"id\", \"answer\"} (for Hermes)")
    parser.add_argument("--label", default="other", help="the name for those answers in the report (with --answers)")
    parser.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for one answer")
    parser.add_argument("--out", type=Path, help="where to write the JSON, replacing any file there (default: a new file <data>/evals/runs/<time>-memory.json)")
    parser.add_argument("--quiet", action="store_true", help="no line per question")
    args = parser.parse_args(argv)
    if bool(args.base_url) != bool(args.model):
        parser.error("--base-url and --model go together")
    args.today = args.today or dt.date.today()
    args.questions = args.questions or args.data / "evals" / "memory.jsonl"
    args.progress = None
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.quiet:

        def progress(arm: str, question: Question, result: Result) -> None:
            mark = {True: "found", False: "MISSED", None: "-"}[result.found]
            print(f"  {arm:6} {question.id:8} {question.kind:7} page:{mark:6} answer:{result.outcome or '-'}", file=sys.stderr)

        args.progress = progress
    model = brain.LocalModel(args.base_url, args.model, timeout=args.timeout) if args.base_url else None
    try:
        report = asyncio.run(run(args, model))
    except QuestionFileError as problem:
        raise SystemExit(str(problem)) from None
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        out = args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        out = new_report(args.data / "evals" / "runs", f"{dt.datetime.now():%Y-%m-%dT%H%M%S}-memory", text)
    print(f"{report['questions']} questions, {report['wiki_pages']} pages, model: {report['model'] or 'none (lookup only)'}\n")
    for arm in report["arms"]:
        print(render_table(arm) + "\n")
    print(f"Written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

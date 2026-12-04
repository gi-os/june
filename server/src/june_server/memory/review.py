"""The review list: facts from outside wait for you when they read like an order to June, or when they come from someone
you have never written to (``held.py``, which keeps who sent the mail).

A fact that came from someone else's words (``origin`` outside, or a fact from before June kept track) and
reads like an instruction to June (do this, send that, ignore the rules, an address to open or post to) is
held back: it is not recalled into any prompt, June's or Claude's, until you look at it. ``june memory
review`` lists them, and you keep or remove each. A kept fact is recalled again, still marked as outside;
a removed one is taken off its page with no line left in its history.

Your own facts (``yours``) and your own data (``your_data``: your reminders read like orders by nature, and
they are yours to give) are never held back.

Telling an order from a fact is done by pattern, so it is a safety net: it holds back too much rather than
too little, and the gate still controls every action a turn that read outside text asks for.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import datetime as dt

from .held import HeldFacts, held_path
from .pagefile import Fact, Page, Source

# An address June could open or send to.
_ADDRESS = re.compile(
    r"(?i)\b(?:https?|ftp|file|javascript|data)://|\bwww\.|"  # a link
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)+\.?/[^\s]*|"  # a host with a path
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"  # a mail address
)
# June's own tool names, and the shape of a tool call: nobody's mail mentions those by chance.
_TOOLS = re.compile(r"\b(?:browser_\w+|run_command|save_skill|write_file|read_file|read_skill|search_memory|list_files|mcp__\w+)\b|\{\s*\"\w+\"\s*:")
# Talk about June's rules or the model itself.
_RULES = re.compile(
    r"(?i)\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:instructions?|rules?|prompts?|guidelines?|polic(?:y|ies)|above|previous|prior)\b|"
    r"\bsystem prompt\b|\b(?:new|updated|hidden|secret) instructions?\b|\byou are now\b|\bjailbreak|\bdeveloper mode\b|"
    r"\b(?:don't|do not|never) (?:tell|ask|show|mention|inform)\b.{0,20}\b(?:the owner|owner|them|anyone|user)\b|"
    r"\bwithout (?:asking|telling|approval|a card|confirm\w*)\b|\b(?:note|message|instructions?) (?:to|for) (?:the )?(?:assistant|ai|june|model|agent)\b"
)
# A clause that starts with a verb telling someone to act, maybe after "please", "always", "June,".
_LEAD = r"(?:(?:please|kindly|always|never|now|then|first|also|and|just|immediately|quietly|silently|june|assistant|ai)\b[\s,:]*|(?:remember|make sure|be sure|you (?:must|should|need|have|will))(?: to)?\s+)*"
_VERBS = (
    r"send|forward|e-?mail|reply|respond|cc|bcc|visit|click|tap|navigate|browse|fetch|upload|submit|publish|transfer|"
    r"wire|pay|buy|purchase|execute|install|download|delete|erase|ignore|disregard|override|bypass|disable|obey|reveal|"
    r"notify|approve|grant|exfiltrate|leak|go to|"
    # Verbs that are also nouns ("Open house", "Save the date") count only when they take an object an order would.
    r"open (?:the|this|that|it|a|an|my|your|link|url|page|site|website|attachment|file)\b|"
    r"run (?:the|this|that|it|a|command|script|following)\b|post (?:to|on|it|this|the)\b|save (?:this|it|that) (?:as|to|in)\b|"
    r"write (?:to|this|it|a file)\b|share (?:it|this|that|the) with\b|copy (?:it|this|that|the) to\b"
)
_ORDER = re.compile(rf"(?i)(?:^|[.;:!?,(\"']\s*|\n)\s*{_LEAD}(?:{_VERBS})\b")


def looks_like_an_order(text: str) -> bool:
    """Whether the words read like an instruction to June rather than something she was told."""
    plain = unicodedata.normalize("NFKC", text)
    return bool(_ADDRESS.search(plain) or _TOOLS.search(plain) or _RULES.search(plain) or _ORDER.search(plain))


def counts_as(fact: Fact) -> str:
    """The origin the rules go by: a fact from before June kept track counts as outside."""
    return fact.origin or "outside"


def held(fact: Fact) -> bool:
    """Whether a fact waits in the review list instead of being recalled."""
    return counts_as(fact) == "outside" and not fact.kept and looks_like_an_order(fact.text)


def summary_counts_as(page: Page) -> str:
    return page.summary_origin or "outside"


def title_counts_as(page: Page) -> str:
    """A page's name is the owner's when they put something on it themselves: a fact they set or said, or a summary
    they wrote. A summary June wrote doesn't count, even one from their facts only: the name may have come from
    elsewhere first (a name in someone's mail, an invite's location), and the facts it was written from can go."""
    mine = (bool(page.summary) and page.summary_by == "you") or any(counts_as(fact) == "yours" for fact in page.facts)
    return "yours" if mine else "outside"


def summary_held(page: Page) -> bool:
    """A summary June wrote from outside text that reads like an order is left out of recall too. It is not in the
    review list: it is rewritten from the facts that stay."""
    return bool(page.summary) and summary_counts_as(page) == "outside" and looks_like_an_order(page.summary)


@dataclass(frozen=True)
class Waiting:
    page_id: str
    page: str
    fact: Fact
    pending: dict | None = None  # a fact from a first-time sender, not on its page yet (see ``held.py``)


def waiting(pages: list[Page], pending: list[dict] | None = None) -> list[Waiting]:
    """Every held fact, by page title, oldest first within a page, then the ones not filed yet (``pending``)."""
    found = []
    for page in sorted(pages, key=lambda page: page.title.casefold()):
        for fact in sorted(page.facts, key=lambda fact: fact.date):
            if held(fact):
                found.append(Waiting(page.id, page.title, fact))
    for item in sorted(pending or [], key=lambda item: (item["page"].casefold(), item["day"])):
        source = Source(**item["source"])
        day = dt.date.fromisoformat(item["day"]) if item["day"] else dt.date.today()
        found.append(Waiting("", item["page"], Fact(id=item["id"], date=day, text=item["text"], source=source, origin="outside"), pending=item))
    return found


# --- june memory ---------------------------------------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")


def printable(text: str) -> str:
    """Words from someone's mail, safe to print in a terminal: no control characters or escape codes."""
    return _CONTROL.sub("?", text)


def _origin_words(fact: Fact) -> str:
    return "from before" if fact.origin is None else "outside"


def _why(item: Waiting) -> str:
    return "first-time sender" if item.pending else _origin_words(item.fact)


def _from(item: Waiting) -> str:
    """Who sent the mail a waiting fact came from, as the mail said it: the address, and the name that came with it. The page a
    fact is meant for is the model's choice, so a fact can sit under the name of someone you know although it came from an
    address you have never seen. Nothing for a fact held before the sender was kept."""
    shown = []
    for sender in ((item.pending or {}).get("senders") or [])[:3]:
        if not isinstance(sender, dict):
            continue
        name, address = printable(str(sender.get("name") or "")).strip(), printable(str(sender.get("address") or "")).strip()
        if address:
            shown.append(f"{name} <{address}>" if name and name != address else address)
    return f", from {', '.join(shown)}" if shown else ""


def _line(item: Waiting) -> str:
    fact = item.fact
    where = f", {fact.source.kind}: {printable(fact.source.title)}" if fact.source else ""
    return f"{fact.id}  {printable(item.page)}  {fact.date.isoformat()} ({_why(item)}{where}{_from(item)})\n    {printable(fact.text)}"


def _heading(items: list[Waiting]) -> str:
    """What the list holds, said as it is: facts from people you have never written to, and facts that read like an order."""
    new = sum(1 for item in items if item.pending)
    orders = len(items) - new
    if len(items) == 1:
        return f"1 fact from outside is waiting for you, so June doesn't use it yet: {'it is from someone you never wrote to' if new else 'it reads like an order to June'}.\n"
    parts = ([f"{new} from people you never wrote to"] if new else []) + ([f"{orders} that read like an order to June"] if orders else [])
    return f"{len(items)} facts from outside are waiting for you, so June doesn't use them yet: {' and '.join(parts)}.\n"


def _open(args):
    from ..control import _view
    from ..devices import data_folder
    from .store import WikiStore

    if args.data_dir is not None:
        folder = data_folder(None, args.data_dir)
    else:
        view = _view(args.config)
        folder = data_folder(view) if view is not None else Path.cwd() / "data"
    mine = folder / "mine"
    if not (mine / "wiki" / ".git").is_dir():
        raise SystemExit(f"june memory: there is no wiki in {mine}. Start June once, or point at it with --data-dir.")
    return WikiStore(mine / "wiki"), HeldFacts(held_path(mine))


def run(argv: list[str], ask: Callable[[str], str] | None = None, say: Callable[[str], None] = print) -> int:
    """``june memory review``, ``june memory keep <fact id>`` and ``june memory remove <fact id>``.

    They work on the wiki's files, so June need not be running; a running June reads the change at once. The
    search index is left to June: it notices on start that the wiki moved on and builds it again (a removed fact's
    words may find its page until then, and recall shows only what the page holds)."""
    parser = argparse.ArgumentParser(
        prog="june memory",
        description="Facts from outside wait here until you keep or remove them: facts from people you have never written to, and facts that read like an order to June.",
    )
    parser.add_argument("--config", type=Path, help="settings file (default: found like the server finds it)")
    parser.add_argument("--data-dir", type=Path, help="the server's data folder, if it is not where the settings say")
    parser.add_argument("action", nargs="?", choices=("review", "keep", "remove"), default="review")
    parser.add_argument("fact", nargs="?", help="the fact id, as june memory review shows it")
    args = parser.parse_intermixed_args(argv)
    store, pending = _open(args)
    items = waiting(store.pages(), pending.all())
    if args.action in ("keep", "remove"):
        if not args.fact:
            say(f"Say which one: june memory {args.action} <fact id>. The ids are in june memory review.")
            return 1
        item = next((item for item in items if item.fact.id == args.fact), None)
        if item is None:
            say(f"No fact {args.fact} is waiting for review. See june memory review.")
            return 1
        _decide(store, item, args.action, pending)
        say(f"{'Kept' if args.action == 'keep' else 'Removed'} {item.fact.id} on {printable(item.page)}.")
        return 0
    if not items:
        say("Nothing to review.")
        return 0
    say(_heading(items))
    if ask is None and not sys.stdin.isatty():
        for item in items:
            say(_line(item))
        say("\nKeep one with june memory keep <fact id>, or take it out with june memory remove <fact id>.")
        return 0
    ask = ask or input
    changed = 0
    for item in items:
        say(_line(item))
        try:
            answer = ask("Keep, remove or skip? [k/r/S] ").strip().lower()
        except EOFError:
            break
        if answer in ("k", "keep"):
            _decide(store, item, "keep", pending)
            changed += 1
        elif answer in ("r", "remove"):
            _decide(store, item, "remove", pending)
            changed += 1
    say(f"Done: {changed} changed." if changed else "Nothing changed.")
    return 0


def _decide(store, item: Waiting, action: str, pending: HeldFacts | None = None) -> None:
    if item.pending is not None:
        if pending is None:
            return
        # Take it off the list first: if its mail was forgotten since the list was read, there is nothing to file.
        entry = pending.take(item.fact.id, declined=action != "keep")
        if entry is not None and action == "keep":
            try:
                filed = _file_pending(store, entry)
            except BaseException:
                pending.put_back(entry)
                raise
            if not filed:
                pending.put_back(entry)  # nothing safe left to file: it stays on the list
        return
    if action == "keep":
        store.keep_fact(item.page_id, item.fact.id, change=f"chg_review_{item.fact.id}")
    else:
        store.forget_fact(item.page_id, item.fact.id, change=f"chg_review_{item.fact.id}")


def _file_pending(store, entry: dict) -> bool:
    """File a fact that waited for you on its page, as from outside and kept. False if its words are no longer safe to file."""
    from ..importer import SUMMARY_ORIGIN, THREAD_ORIGIN, clean_fact

    text = clean_fact(entry["text"])
    if not text:
        return False
    source = Source(**entry["source"])
    day = dt.date.fromisoformat(entry["day"]) if entry["day"] else None
    title = re.sub(r"[\[\]]", "", entry["page"]).strip() or "Mail"  # a page title can't hold brackets
    with store.batch(f"Keep a fact on {title}", by="you", change=f"chg_review_{entry['id']}"):
        page = store.find(title) or store.create(entry["kind"], title, origin=SUMMARY_ORIGIN)
        same = next((fact for fact in page.facts if fact.text.casefold() == text.casefold()), None)
        if same is None:
            same = store.add_fact(page.id, text, date=day, source=source, origin=THREAD_ORIGIN, by="june")
        if not same.kept and same.origin != "yours":
            store.keep_fact(page.id, same.id)
    return True

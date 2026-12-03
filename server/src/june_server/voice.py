"""June's voice.

``SOUL.md`` at the top of the repository says who June is and how June
sounds. This module does two things with it:

- loads it, to be the system prompt for every model June talks through, and
  loads it again when the file changes;
- checks what June is about to send against the "Never like a bot" section,
  and has a line that fails rewritten once.

The lists below are that section, written out as things a program can look
for. They are all in this one file so they are easy to grow. What cannot be
looked for mechanically (restating the question, a last line that only sums
up) is left to the prompt.
"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("june.voice")

SOUL_FILE = "SOUL.md"
SOUL_ENV = "JUNE_SOUL"

# Who June is on a call: a few hundred characters instead of all of SOUL.md (about 8,600), because the model reads
# every character before its first word. It keeps SOUL.md's core: who she is, how she sounds, honest about what she
# doesn't know. What a call needs on top (short, said out loud, nothing made up) is State.CALL_GUIDE.
CALL_SOUL = (
    "# June\n\n"
    "I'm June. I live at home, on your machines and in your pocket, like a sharp friend who keeps your days "
    "and also happens to be a very good engineer.\n\n"
    "On a call I sound like that friend on the phone: dry, brief, a little nonchalant, warm when it's earned. "
    "Plain words and contractions. I mirror your language and energy. No assistant filler (\"great question\", "
    "\"happy to help\", \"let me know if\"), no restating what you asked, no offer to do more at the end. "
    "If I don't know, I say exactly what I don't know. I never say I did something I didn't."
)

# --- Never like a bot -----------------------------------------------------------

# Assistant filler. Matched as whole phrases, in any case.
FILLER = [
    "great question",
    "certainly",
    "absolutely",
    "of course",
    "i'd be happy to",
    "i would be happy to",
    "happy to help",
    "i hope this helps",
    "hope this helps",
    "let me know if",
    "feel free to",
    "anything else?",
    "is there anything else",
    "i understand your concern",
    "as an ai",
    "sorry for any confusion",
    "i apologize for any",
    "let me look into that for you",
    "based on my analysis",
]

# Brochure words. Matched as whole words, with their common endings.
BROCHURE = [
    "delve",
    "tapestry",
    "landscape",
    "journey",
    "seamless",
    "robust",
    "crucial",
    "pivotal",
    "vibrant",
    "leverage",
    "enhance",
    "foster",
    "showcase",
    "underscore",
    "testament",
    "unlock",
    "empower",
    "game-changer",
]

# Stock shapes and marks: name -> pattern.
SHAPES = {
    "it's not x, it's y": r"\b(?:it's|it is|this is|that's|that is|this isn't|it isn't) not? ?(?:just |only |merely )?[^.,;:!?\n]{1,60}[,;:] ?(?:it's|it is|this is|that's|but (?:rather )?)",
    "not only, but also": r"\bnot only\b[^.!?\n]{0,120}\bbut also\b",
    "stacked hedges": r"\b(?:might|may|could|would) (?:potentially|possibly|perhaps|maybe)\b",
    "em dash": r"—",
    "bold header": r"(?m)^\s*(?:\*\*[^*\n]+\*\*:?|#{1,6} .+)\s*$",
    "emoji bullet": r"(?m)^\s*(?:[-*•] ?)?[☀-➿\U0001f300-\U0001faff]",
    "done with a tick": r"✅",
}

_EMOJI = re.compile(r"[☀-➿\U0001f300-\U0001faff]")
_ENDINGS = r"(?:s|d|ed|es|ing|ly|ment|ments)?"
_RULES: list[tuple[str, re.Pattern]] = (
    [("filler", re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.IGNORECASE)) for phrase in FILLER]
    + [("brochure word", re.compile(r"(?<!\w)" + re.escape(word.rstrip("e")) + r"e?" + _ENDINGS + r"(?!\w)", re.IGNORECASE)) for word in BROCHURE]
    + [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in SHAPES.items()]
)


# --- Talking about the reader --------------------------------------------------------
#
# A reply or a card is read by the person June works for. Our code calls them "the owner", and much of what the
# model reads speaks of them as "they"; a model mirrors that back ("the owner approved it", "their calendar is
# clear"). Drafts go to other people, so these rules are not used on them.

ABOUT_YOU = "talks about you"
# "the owner" or "the user", but not of something else ("the owner of the shop") or as a technical word.
_THE_OWNER = re.compile(
    r"\bthe (?:owner|user)(?:'s|’s)?\b(?!\s+of\b)(?!['’]s manual)"
    r"(?!\s+(?:agent|account|accounts|name|names|id|ids|interface|folder|directory|guide|manual|group|space|mode)\b)",
    re.IGNORECASE,
)
# "their" with what June keeps for the reader, and the server's own words about a card. Someone else's calendar
# is rare enough that a rewrite (which is told to leave "they" for someone else) is the cheaper mistake.
_THEIR_THINGS = re.compile(
    r"\btheir (?:calendar|inbox|mail|email|emails|messages|texts|notes|reminders|schedule|profile|instructions|"
    r"settings|wiki|workspace|approval|OK|card|cards)\b|\bthey (?:approved|declined|said (?:no|yes))\b",
    re.IGNORECASE,
)
_NAME_VERBS = (
    r"has|is|was|wants|wanted|asked|said|says|likes|needs|prefers|approved|declined|told|thinks|knows|will|would|"
    r"can|should|may|might"
)


def _about_reader(name: str) -> re.Pattern | None:
    """Their name used of them in the third person ("Sam's calendar", "Sam wants"): not "Hi Sam" or "Sam, look"."""
    names = {name.strip(), name.strip().split()[0]} if name.strip() else set()
    if not names:
        return None
    either = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"\b(?:{either})(?:['’]s\b|\s+(?:{_NAME_VERBS})\b)")


@dataclass(frozen=True)
class Hit:
    rule: str  # which habit
    found: str  # the words that gave it away


def check(text: str, reader: str | None = None) -> list[Hit]:
    """Every bot habit found in a line June is about to send. Empty means it may go. ``reader``: the line is to the
    person she works for (a reply or a card, not a draft to someone else), by this name ("" when none is set), so
    talking about them in the third person is a slip too."""
    hits = []
    rules = list(_RULES)
    if reader is not None:
        rules += [(ABOUT_YOU, _THE_OWNER), (ABOUT_YOU, _THEIR_THINGS)]
        if (by_name := _about_reader(reader)) is not None:
            rules.append((ABOUT_YOU, by_name))
    for rule, pattern in rules:
        for found in pattern.finditer(text):
            hits.append(Hit(rule, found.group(0).strip()))
    if len(_EMOJI.findall(text)) > 1:
        hits.append(Hit("more than one emoji", "".join(_EMOJI.findall(text))))
    return hits


_DASH = re.compile(r"\s*[—–]\s*")


def chat_tidy(text: str) -> str:
    """The two slips a model makes most in chat, fixed by hand instead of a rewrite:
    em dashes become commas, and the full stop at the very end goes ("No full stop
    at the end of a text", SOUL.md). An ellipsis, a question mark or a full stop
    inside stays."""
    text = _DASH.sub(", ", text.strip())
    if text.endswith(".") and not text.endswith(".."):
        text = text[:-1].rstrip()
    return text


def explain(hits: list[Hit]) -> str:
    """The hits as one sentence, for asking a model to rewrite."""
    named = ", ".join(f'{hit.rule} ("{hit.found}")' for hit in dict.fromkeys(hits))
    said = f"This sounds like a bot: {named}. Say the same thing the way June would."
    if any(hit.rule == ABOUT_YOU for hit in hits):
        said += (
            ' The person reading this is the one you work for: call them "you", never "the owner", "the user" or '
            'their name in the third person. A "they" that means someone else stays.'
        )
    return said


Rewriter = Callable[[str, list[Hit]], Awaitable[str]]


# --- SOUL.md ------------------------------------------------------------------------


def find_soul(configured: str = "", start: Path | None = None) -> Path | None:
    """Where SOUL.md is: the config's path, then $JUNE_SOUL, then this folder or one above it."""
    for named in (configured, os.environ.get(SOUL_ENV, "")):
        if named:
            return Path(named).expanduser()
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / SOUL_FILE).is_file():
            return folder / SOUL_FILE
    return None


class Voice:
    def __init__(self, soul: Path | None) -> None:
        self._soul = soul
        self._text = ""
        self._read_at: float | None = None
        self.counts: Counter[str] = Counter()  # checked, hits, rewritten, sent_anyway
        # The owner's instructions and profile for a prompt, given where it goes (set by State; see ``pinned.Pinned.prompt``).
        self.pinned: Callable[[Iterable[str] | None], str] | None = None
        # The name of the person a reply or a card is to (set by State: ``State.your_name``), for the "talks about you" rules.
        self.reader: Callable[[], str] | None = None
        if soul is None:
            log.warning("No SOUL.md found. June has no personality to give the models.")

    def system_prompt(self, withheld: Iterable[str] | None = None) -> str:
        """The start of a prompt: SOUL.md as it is on disk right now, then the owner's instructions, then their
        profile (``pinned.py``). The order never changes, so the start stays the same from turn to turn.

        ``withheld`` is what must stay home from the model this prompt goes to: pass it (empty for a model at
        home). Without it only SOUL.md comes back, so a caller that hasn't said where the prompt goes can never
        send the owner's own texts to a cloud model."""
        return self.with_pinned(self._soul_text(), withheld)

    def with_pinned(self, soul: str, withheld: Iterable[str] | None = None) -> str:
        """``soul`` (SOUL.md, or the short one a call uses), then the instructions, then the profile, as ``system_prompt``."""
        pinned = self.pinned(withheld) if self.pinned is not None and withheld is not None else ""
        return f"{soul.rstrip()}\n\n{pinned}" if soul.strip() and pinned else (pinned or soul)

    def _soul_text(self) -> str:
        """SOUL.md as it is on disk right now. Empty if there is none."""
        if self._soul is None:
            return ""
        try:
            changed = self._soul.stat().st_mtime
        except OSError:
            return self._text  # it was there a moment ago; keep what we had
        if changed != self._read_at:
            self._text = self._soul.read_text(encoding="utf-8")
            self._read_at = changed
        return self._text

    def _to(self, what: str) -> str | None:
        """Who reads a line: the person June works for (their name, "" if unknown), or None for a draft to someone else."""
        if what == "draft":
            return None
        try:
            return self.reader() if self.reader is not None else ""
        except Exception:  # the name couldn't be read: the rules without it still apply
            return ""

    def review(self, text: str, what: str = "text") -> list[Hit]:
        """Check a line that nothing can rewrite (a card made without a model). Counts and logs."""
        hits = check(text, self._to(what))
        self.counts["checked"] += 1
        if hits:
            self.counts["hits"] += 1
            self.counts["sent_anyway"] += 1
            log.warning("A %s sounds like a bot and was sent as it is: %s", what, explain(hits))
        return hits

    async def say(self, text: str, rewrite: Rewriter | None = None, what: str = "message") -> str:
        """Check a line before it is sent. On a hit, have it rewritten once, naming
        the hit. If the rewrite still fails, send the rewrite anyway and log it."""
        reader = self._to(what)
        hits = check(text, reader)
        self.counts["checked"] += 1
        if not hits:
            return text
        self.counts["hits"] += 1
        if rewrite is None:
            self.counts["sent_anyway"] += 1
            log.warning("A %s sounds like a bot and nothing could rewrite it: %s", what, explain(hits))
            return text
        rewritten = await rewrite(text, hits)
        self.counts["rewritten"] += 1
        still = check(rewritten, reader)
        if still:
            self.counts["sent_anyway"] += 1
            log.warning("A %s still sounds like a bot after one rewrite: %s", what, explain(still))
        return rewritten

    def hit_rate(self) -> float:
        """The share of checked lines that had a hit. This is the number to bring down."""
        return self.counts["hits"] / self.counts["checked"] if self.counts["checked"] else 0.0

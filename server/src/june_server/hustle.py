"""Watching one chat turn: what it rests on, whether a fact went unchecked, and when to hand it to Claude.

**Sources.** Every tool that reads something adds what it read to the reply: a wiki page found with
``search_memory`` goes in ``memory``; a file, a mail or Messages thread, the calendar and a web page go in
``sources``. Commands and tool servers have no source kind in the contract: their tool line ("ran df -h") is
what the app shows for them.

**Facts need sources.** A reply that states facts, to a message that asks for facts, in a turn that used no tool
and recalled no page, is an answer from the model's own head. It gets one more round with "look it up first", the
way ``voice.py`` has a failing line rewritten once. Left alone: small talk, a question about her opinion, an
instruction to do something, a question over numbers the message itself gives, and a reply that already says
what she didn't check or asks something back. It is a cheap check on words, not a judge: what it can't catch,
the prompt's rule asks for.

**Stuck at home.** The model at home is stuck when its reply comes out garbled (``looks_broken``) after the
retry, when it runs out of tool rounds, or when the same tool fails twice. Then the turn goes to Claude if a key
is set and the privacy settings allow it for this message (``PrivacyStore.hand_off_blocked``): Claude starts the
turn afresh from your message, with its own shielded notes and history, so nothing the model at home read in this
turn (mail, a page, a command's output) goes with it. The reply says in a few words that Claude took it. When
Claude may not take it, the reply says which setting stands in the way. When no Claude is set up at all, it says
nothing about Claude: a server that runs only at home isn't nagged.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import AsyncIterator, Callable
from urllib.parse import urlsplit

from . import clock
from .brain import rounds_for
from .models import MemoryRef, SourceRef, ToolLine

GARBLED = "hm, that came out garbled. say it again?"
HANDED = "the model at home got stuck on this, so Claude took it."
HANDED_LINE = "handed this to Claude"
TWICE = (
    "\n\nThat's the second time {name} failed. Don't try it the same way again: take another route with your "
    "tools, or ask them for the one exact thing you need and say what you'll do with it."
)
OUT_OF_ROUNDS = (
    "\n\n(You're out of steps for this message. Say what you found, what's left, and the one thing you need "
    "to finish.{why})"
)
LOOK_FIRST = (
    "Look it up first: that answer came from your own head. Use your tools (search_memory, their mail or calendar, "
    "a command, the browser) and say where it came from. If you can't check it, say exactly what you didn't check "
    "and what you'd need, instead of the answer."
)

# What a tool sends back when it didn't work. A card waiting for their OK is not a failure.
_FAILED = re.compile(
    r"^(?:exit (?!0\b)\d+|There's no tool called|Those arguments|That path leaves|That folder leaves|No file |"
    r"No folder |No skill by that name|Could not|Couldn't|Error:)"
)

# --- does a message ask for facts, and does a reply state them -------------------------------------------

_SMALL_TALK = re.compile(
    r"^\W*(?:hi|hey|hello|yo|morning|good (?:morning|night|evening|afternoon)|thanks|thank you|thx|ty|ok|okay|"
    r"cool|nice|great|lol|haha|how are you|how's it going|how are things|what's up|sup|bye|night)\b",
    re.IGNORECASE,
)
_OPINION = re.compile(
    r"\b(?:what do you think|your (?:opinion|take|view)|do you like|would you rather|how do you feel|"
    r"do you prefer|which do you prefer|what would you (?:do|pick|choose))\b",
    re.IGNORECASE,
)
# An instruction to do something: it acts, it doesn't answer (and it reaches for tools on its own).
_DOING = re.compile(
    r"^\W*(?:please\s+|pls\s+|can you\s+|could you\s+)?(?:remind|draft|write|send|schedule|add|set|make|create|"
    r"save|remember|note|book|order|cancel|delete|move|rename|install|restart|run|start|stop|open|translate|"
    r"rewrite|reword|summari[sz]e this|tell me a joke|learn)\b",
    re.IGNORECASE,
)
_ASKS = re.compile(
    r"\?|^\W*(?:what|what's|whats|when|where|who|whose|which|why|how|is|are|was|were|does|do|did|has|have|"
    r"will|can|could|tell me|look up|find out|check|explain)\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d+(?:[.,:]\d+)?")
# A reply that says what she didn't check, or asks something back, isn't presenting a guess.
_HONEST = re.compile(
    r"\b(?:didn't check|did not check|couldn't check|can't check|couldn't find|can't find|haven't checked|"
    r"don't have|do not have|don't know|not sure|no idea|can't see|couldn't see|need (?:you|the|their|your)|"
    r"which one|do you mean|let me look|i'll look|i'll check)\b|\?\s*$",
    re.IGNORECASE,
)


def asks_for_facts(text: str) -> bool:
    """Whether a message asks for facts: a question or a "look up", not small talk, an opinion asked for, an
    instruction to do something, or a question over numbers it gives itself (that is working out, not a fact)."""
    text = (text or "").strip()
    if not text or _OPINION.search(text) or _DOING.search(text):
        return False
    if _SMALL_TALK.search(text) and len(text.split()) <= 6:
        return False
    if len(_NUMBER.findall(text)) >= 2:
        return False
    return bool(_ASKS.search(text))


def states_facts(reply: str) -> bool:
    """Whether a reply states something as fact: a number, or a real sentence of an answer, and no admission that
    it wasn't checked."""
    reply = (reply or "").strip()
    if not reply or _HONEST.search(reply):
        return False
    return bool(_NUMBER.search(reply)) or len(reply.split()) >= 8


# --- tools that failed, and what tools read ------------------------------------------------------------


def failed(result: str, line: ToolLine | None = None) -> bool:
    """Whether a tool's result says it failed: a command that exited with an error, a path or name that wasn't
    there, arguments that didn't fit, or a tool server that answered with an error."""
    return bool(_FAILED.match(result or "")) or bool(line is not None and line.summary.startswith("tried "))


def _source_id(*parts: str) -> str:
    return "src_" + hashlib.sha256(":".join(parts).encode()).hexdigest()[:16]


def _title(text: str, fallback: str) -> str:
    return " ".join(str(text or "").split())[:80].strip() or fallback


def _arguments(call: dict) -> dict:
    try:
        args = json.loads((call.get("function") or {}).get("arguments") or "{}")
    except ValueError:
        return {}
    return args if isinstance(args, dict) else {}


def helper(state, text: str, images: int = 0):
    """The Claude that may take a stuck turn over, and why not when it may not: ``(brain, None)``, ``(None, why)``,
    or ``(None, None)`` when no Claude is set up (nothing to say about it then)."""
    if state.on_claude:
        return None, None  # Claude is already answering
    cloud = state.cloud_brain()
    if cloud is None:
        return None, state.claude_problem  # a key file that can't be used is worth saying; no key at all isn't
    why = state.privacy.hand_off_blocked(text, images)
    return (None, why) if why else (cloud, None)


class Watch:
    """One chat turn: the tools it used and what they read, what went wrong, and the brain that takes it over
    once one does (``helper``)."""

    def __init__(self, state, brain, text: str, images: list | None = None, *, recalled: int = 0, may_hand_off: bool = True) -> None:
        self.state = state
        self.text = text
        self.images = images
        self.rounds = rounds_for(text)
        self.recalled = recalled  # wiki pages put in the prompt up front
        self.used = 0  # tool calls in this turn
        self.sources: list[SourceRef] = []
        self.memory: list[MemoryRef] = []
        self.failures: Counter[str] = Counter()
        self.helper = None  # Claude, once it takes the turn
        self.blocked: str | None = None  # why Claude couldn't, once that was asked
        self._looked_again = False
        # Only a turn on the model at home, on your own words: a turn that carries on from a tool server's
        # result holds what that server sent, which you never picked Claude for.
        self._may = may_hand_off and getattr(brain, "where", "local") == "local"

    # --- facts need sources ---

    def unchecked(self, draft: str, prompt: list[dict]) -> bool:
        """A factual answer with nothing looked up: once a turn, ask for it again with "look it up first" (added to
        ``prompt``) and say so. False when it rests on something, isn't a fact, or was already asked again."""
        if self._looked_again or self.used or self.recalled:
            return False
        if not (asks_for_facts(self.text) and states_facts(draft)):
            return False
        self._looked_again = True
        prompt += [{"role": "assistant", "content": draft}, {"role": "user", "content": LOOK_FIRST}]
        return True

    def _read(self, name: str, args: dict, result: str, line: ToolLine | None) -> None:
        """What a tool read, as a source on the reply."""
        now = clock.now()
        if name == "search_memory":
            for title in re.findall(r"^### (.+)$", result or "", re.MULTILINE):
                page = self.state.memory.store.find(title)
                if page is not None and all(ref.page_id != page.id for ref in self.memory):
                    self.memory.append(MemoryRef(page_id=page.id, title=_title(page.title, "A page"), date=page.updated.date()))
            return
        source = None
        if name == "read_file":
            path = str(args.get("path", "")).strip()
            source = SourceRef(kind="file", id=_source_id("file", path), title=_title(path, "A file"), at=now)
        elif name == "read_message":
            thread = str(args.get("id", "")).strip()
            title = line.summary.removeprefix("read ") if line else ""
            kind = "mail" if thread.startswith("mail_") else "message"
            source = SourceRef(kind=kind, id=_source_id(kind, thread), title=_title(title, "A conversation"), at=now)
        elif name == "calendar":
            span = " to ".join(str(args.get(key)) for key in ("from", "to") if args.get(key))
            source = SourceRef(kind="calendar", id=_source_id("calendar", span), title=_title(f"Calendar, {span}" if span else "Calendar, this week", "Calendar"), at=now)
        elif name.startswith("browser_") and name != "browser_ask_for_help":
            try:
                status = self.state.browser.status()
            except Exception:  # a browser that went away: nothing to cite
                return
            url = str(status.get("url") or "")
            if not url:
                return
            https = urlsplit(url).scheme == "https"
            source = SourceRef(
                kind="web", id=_source_id("web", url), title=_title(status.get("title") or urlsplit(url).hostname or "", "A page"),
                at=now, url=url if https else None,
            )
        if source is not None and all(known.id != source.id for known in self.sources):
            self.sources.append(source)

    # --- tools, and being stuck ---

    def _hand_off(self) -> bool:
        if not self._may or self.helper is not None:
            return self.helper is not None
        self.helper, self.blocked = helper(self.state, self.text, len(self.images or []))
        if self.helper is None:
            self._may = False  # asked once a turn: the answer won't change in the middle of it
        return self.helper is not None

    def saw(self, call: dict, result: str, line: ToolLine | None = None) -> str:
        """Note a tool's result: what it read, if it worked. The second failure of the same tool hands the turn to
        Claude, or, when Claude may not take it, tells the model to stop repeating itself."""
        self.used += 1
        name = (call.get("function") or {}).get("name", "")
        if not failed(result, line):
            self._read(name, _arguments(call), result, line)
            return result
        self.failures[name] += 1
        if self.failures[name] < 2 or self._hand_off():
            return result
        return result + TWICE.format(name=name) if self.failures[name] == 2 else result

    def out_of_rounds(self, prompt: list[dict]) -> None:
        """No rounds left: Claude takes the turn, or the last answer says what's left and what stood in the way."""
        if self._hand_off():
            return
        why = f" Claude can't take this over: {self.blocked}. Say that in a few words." if self.blocked else ""
        if prompt and prompt[-1].get("role") == "tool":
            prompt[-1] = {**prompt[-1], "content": str(prompt[-1].get("content") or "") + OUT_OF_ROUNDS.format(why=why)}

    def garbled(self) -> str:
        """The reply came out garbled twice: "" when Claude takes it, else the line that says so (and why not Claude)."""
        if self._hand_off():
            return ""
        if self.blocked:
            return f"hm, that came out garbled, and Claude can't step in: {self.blocked}. say it again?"
        return GARBLED

    async def hand_off(self, think: Callable) -> AsyncIterator[tuple[str, object]]:
        """Claude's whole turn, as ``think`` gives it, with a line saying Claude took it."""
        line = ToolLine(summary=HANDED_LINE)
        yield "tool", line
        async for kind, value in think(self.text, self.helper, self.images):
            if kind == "done":
                value.text = f"{HANDED}\n\n{value.text}"
                value.tools = [line, *(value.tools or [])]
            yield kind, value

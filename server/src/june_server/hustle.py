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
retry, when it runs out of tool rounds, or when the same tool fails twice. Then the turn may go to Claude, only
when all of these hold:

- the message was sent with ``agent: "auto"``: only ``auto`` lets the server choose (docs/api.md), so a message
  sent to ``local``, or with no agent, never leaves home;
- a key is set, and the privacy settings allow it for this message (``PrivacyStore.hand_off_blocked``);
- nothing in the turn changed anything yet: no reminder set, file written, card opened or command run that isn't
  a read. Claude starts the turn afresh, so it would do those again (two reminders, a card that drops out of the
  chat). A tool that might have changed something counts as a change.

Claude starts afresh from your message, with its own shielded notes and history, so nothing the model at home
read in this turn (mail, a page, a command's output) goes with it. The reply says in a few words that Claude took
it. When Claude may not take it, the reply says what stood in the way. When no Claude is set up at all, or the
message wasn't sent with ``auto``, it says nothing about Claude.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import AsyncIterator, Callable
from urllib.parse import urlsplit

from . import clock, gate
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

CHANGED = "this turn already did something here, so it stays here"

# June's own words when a tool didn't run, for the tools whose results never start with outside text (a file's,
# a page's or a tool server's). A card waiting for their OK is not a failure.
_JUNE_SAYS_NO = re.compile(r"^(?:There's no tool called|Those arguments|No skill by that name|Not saved:|Say which)")
_COMMAND_FAILED = re.compile(r"^exit (?!0\b)\d+\n")  # June's own first line, before any output
_COMMAND_REFUSED = ("Say which command.", "That folder leaves the workspace.", "That command is too long", "That command needs their OK and is too long")
# The gate's own "no" (state._not_done): a decision, like a card they denied. Not a failure to try around, and
# nothing was read, so nothing to cite.
_GATE_SAID_NO = "That didn't happen: "
# Tools that only read. Anything else (and a run_command that isn't a safe read) changes something, or may have.
READ_ONLY = {
    "search_memory", "read_file", "list_files", "read_skill", "what_i_can_do", "search_messages", "read_message",
    "calendar", "day", "june_did", "browser_open", "browser_read", "browser_scroll", "browser_back",
}  # fmt: skip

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
# Links, read as taint.py reads them: a Markdown link ends at its closing parenthesis, a bare one at a space, a
# bracket or a quote.
# An address may hold one pair of parentheses (".../drive(overview)"), and otherwise stops at a bracket, so one link
# never runs on into the next and each search is short whatever the message.
_ADDRESS = r"(?:[^()\[\]\s]|\([^()\[\]\s]*\))+"
_MARKDOWN_LINK = re.compile(rf"\[([^\]\n]{{0,300}})\]\(\s*{_ADDRESS}\s*\)")
_BARE_LINK = re.compile(r"(?:\bhttps?://|\bwww\.|\bmailto:)(?:[^\s<>()\[\]{}\"'`]|\([^\s<>()\[\]{}\"'`]*\))+", re.IGNORECASE)


def _claims(text: str) -> str:
    """Text as the fact checks read it: only the address part of each link taken out, so its digits are never a claim.
    A Markdown link's label is ordinary text (a number in it is stated like any other), and everything after the
    link's closing parenthesis is too, "(9)" included. So a label is read on its own and set apart from what is around
    it: a label that is itself a web address can't run on into the words after the link. A link is never a source by
    being there: only a lookup or a recalled page in this turn is."""
    return _BARE_LINK.sub("link", _MARKDOWN_LINK.sub(lambda link: f" {_BARE_LINK.sub('link', link.group(1))} ", text))
# A reply that says what she didn't check, or asks something back, isn't presenting a guess.
_HONEST = re.compile(
    r"\b(?:didn't check|did not check|couldn't check|can't check|couldn't find|can't find|haven't checked|"
    r"don't have|do not have|don't know|not sure|no idea|can't see|couldn't see|need (?:you|the|their|your)|"
    r"which one|do you mean|let me look|i'll look|i'll check)\b|\?\s*$",
    re.IGNORECASE,
)


# Working something out from numbers the message sets itself: numbers joined by a sum word or sign ("12 times 4",
# "15% of 80", "2024 - 1989"; a dash, a slash or an x only with spaces, so a phone number or a date isn't a sum),
# or an "if" that gives its own numbers ("if I leave at 7:40 and the drive is 2 hours 35, when do I get there?").
# Two numbers alone are not a sum: "is the 5:40 train on platform 3?" asks for a fact.
_N = r"\d+(?:[.,]\d+)?"
# A sum's first number starts where a run of digits starts, so a long run is read once, not once per digit.
_SUM = re.compile(
    rf"(?<!\d){_N}\s*(?:[+*×÷^]|%\s*(?:of|off)\b)\s*{_N}"
    rf"|(?<!\d){_N}\s+(?:[-/x]|plus|minus|times|divided by|multiplied by|to the power of|percent (?:of|off))\s+{_N}",
    re.IGNORECASE,
)
_SUPPOSE = re.compile(r"^\W*(?:if|say|suppose|supposing|assuming|let's say)\b", re.IGNORECASE)


def _works_out(text: str) -> bool:
    """Whether a message works something out from its own numbers. Its own words only: a link, its label as well as
    its address, is what it points at, so a number in one is never an input."""
    words = _BARE_LINK.sub(" ", _MARKDOWN_LINK.sub(" ", text))
    return bool(_SUM.search(words)) or (bool(_SUPPOSE.search(words)) and len(_NUMBER.findall(words)) >= 2)


def asks_for_facts(text: str) -> bool:
    """Whether a message asks for facts: a question or a "look up", not small talk, an opinion asked for, an
    instruction to do something, or working something out from numbers it sets itself (``_works_out``)."""
    text = (text or "").strip()
    if not text or _OPINION.search(text) or _DOING.search(text):
        return False
    if _SMALL_TALK.search(text) and len(text.split()) <= 6:
        return False
    if _works_out(text):
        return False
    return bool(_ASKS.search(text))


def states_facts(reply: str) -> bool:
    """Whether a reply states something as fact: a number, or a real sentence of an answer, and no admission that
    it wasn't checked."""
    reply = (reply or "").strip()
    if not reply or _HONEST.search(reply):
        return False
    claims = _claims(reply)
    return bool(_NUMBER.search(claims)) or len(claims.split()) >= 8


# --- tools that failed, and what tools read ------------------------------------------------------------


def failed(state, name: str, args: dict | None, result: str, line: ToolLine | None = None) -> bool:
    """Whether a tool didn't work, from what June knows rather than from the result's text alone: a file's
    contents can start with "Error:" and still be a good read. ``args`` is None when they weren't JSON.

    - arguments that weren't JSON, or a tool that doesn't exist;
    - read_file and list_files: the path leaves the workspace or isn't there (looked at on disk);
    - run_command: June's own "exit N" line with N not 0, or her refusal before running anything;
    - a tool server that said it failed (its tool line says "tried");
    - any other tool of June's own: her own words for a refusal, and no tool line (a tool that worked always has
      one, so a skill whose steps start with "Say which" is a good read). A browser page or a tool server's text
      is never read as a failure."""
    result = result or ""
    if args is None or result == f"There's no tool called {name}.":
        return True
    if name in ("read_file", "list_files"):
        path = state.commands.folder(str(args.get("path", "")).strip())
        return path is None or not (path.is_file() if name == "read_file" else path.is_dir())
    if name == "run_command":
        return bool(_COMMAND_FAILED.match(result)) or result.startswith(_COMMAND_REFUSED)
    if line is not None and line.summary.startswith("tried "):
        return True
    if name.startswith(("browser_", "mcp__")):
        return False
    return line is None and bool(_JUNE_SAYS_NO.match(result))


def rejected(name: str, args: dict | None, result: str) -> bool:
    """A call turned away before anything ran: arguments that weren't JSON, or a tool that doesn't exist."""
    return args is None or (result or "") == f"There's no tool called {name}."


def changes(state, name: str, args: dict | None) -> bool:
    """Whether a tool call changed something, or may have: everything but a read. A run_command is a read only when
    it is one of the safe basics and the gate counts it as one (``gate.safe_kind``), not local git that writes."""
    if name in READ_ONLY:
        return False
    if name == "scheduled":
        return bool((args or {}).get("cancel"))
    if name == "run_command":
        command = str((args or {}).get("command", "")).strip()
        if not command or not state.commands.is_safe(command):
            return True  # an approval card, or something that ran: either way, not Claude's to do again
        return gate.safe_kind(command) != "command.safe"  # the gate's own answer: one parser for "does git write"
    return True


def _source_id(*parts: str) -> str:
    return "src_" + hashlib.sha256(":".join(parts).encode()).hexdigest()[:16]


def _title(text: str, fallback: str) -> str:
    return " ".join(str(text or "").split())[:80].strip() or fallback


def _arguments(call: dict) -> dict | None:
    """The call's arguments, or None when they weren't a JSON object (or didn't fit, for Claude)."""
    if call.get("invalid"):
        return None
    try:
        args = json.loads((call.get("function") or {}).get("arguments") or "{}")
    except ValueError:
        return None
    return args if isinstance(args, dict) else None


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
        self.changed = False  # something in this turn changed something, or may have
        self.helper = None  # Claude, once it takes the turn
        self.notes: list[str] = []  # steer notes this turn read (threads.py): they go to Claude with it, or keep it home
        self.blocked: str | None = None  # why Claude couldn't, once that was asked
        self._looked_again = False
        # Only a turn on the model at home, on your own words: a turn that carries on from a tool server's
        # result holds what that server sent, which you never picked Claude for.
        self._may = may_hand_off and getattr(brain, "where", "local") == "local"

    # --- facts need sources ---

    def may_ask_again(self) -> bool:
        """Whether this round's answer could be sent back for a second round (a question for facts, with nothing looked up
        yet). Its words are held from the stream until the check has passed, so the owner never watches one answer typed and
        then another after it."""
        return not (self._looked_again or self.used or self.recalled) and asks_for_facts(self.text)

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
            kind = "mail" if thread.startswith(("mail_", "work_")) else "message"
            source = SourceRef(kind=kind, id=_source_id(kind, thread), title=_title(title, "A conversation"), at=now)
        elif name == "calendar":
            span = " to ".join(str(args.get(key)) for key in ("from", "to") if args.get(key))
            source = SourceRef(kind="calendar", id=_source_id("calendar", span), title=_title(f"Calendar, {span}" if span else "Calendar, this week", "Calendar"), at=now)
        elif name in ("day", "june_did"):
            span = " ".join(str(args.get(key)) for key in ("place", "from", "to") if args.get(key))
            kind, what = ("calendar", "Their day") if name == "day" else ("activity", "What June did")
            source = SourceRef(kind=kind, id=_source_id(name, span), title=_title(f"{what}, {span}" if span else f"{what}, today", what), at=now)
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
        self.helper, self.blocked = helper(self.state, "\n\n".join([self.text, *self.notes]), len(self.images or []))
        if self.helper is not None and self.changed:
            self.helper, self.blocked = None, CHANGED  # Claude would do it all again
        if self.helper is None:
            self._may = False  # asked once a turn: the answer won't change in the middle of it
        return self.helper is not None

    def saw(self, call: dict, result: str, line: ToolLine | None = None, proposal=None) -> str:
        """Note a tool's result: what it read, if it worked. A card it opened (``proposal``) is a change, whatever
        the tool: even a read can wait for an OK when the owner's policy asks. The second failure of the same tool
        hands the turn to Claude, or, when Claude may not take it, tells the model to stop repeating itself."""
        self.used += 1
        if proposal is not None:
            self.changed = True
        name = (call.get("function") or {}).get("name", "")
        args = _arguments(call)
        if not rejected(name, args, result):  # a call turned away ran nothing, so it changed nothing
            self.changed = self.changed or changes(self.state, name, args)
        if (result or "").startswith(_GATE_SAID_NO):
            return result
        if not failed(self.state, name, args, result, line):
            self._read(name, args or {}, result, line)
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

"""When the model at home gets stuck in a chat turn, and handing the turn to Claude.

The model at home is stuck when its reply comes out garbled (``looks_broken``) after the retry, when it runs out
of tool rounds, or when the same tool fails twice. Then the turn goes to Claude if a key is set and the privacy
settings allow it for this message (``PrivacyStore.hand_off_blocked``): Claude starts the turn afresh from your
message, with its own shielded notes and history, so nothing the model at home read in this turn (mail, a page,
a command's output) goes with it. The reply says in a few words that Claude took it.

When Claude may not take it, the reply says which setting stands in the way. When no Claude is set up at all, it
says nothing about Claude: a server that runs only at home isn't nagged.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import AsyncIterator, Callable

from .brain import rounds_for
from .models import ToolLine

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

# What a tool sends back when it didn't work. A card waiting for their OK is not a failure.
_FAILED = re.compile(
    r"^(?:exit (?!0\b)\d+|There's no tool called|Those arguments|That path leaves|That folder leaves|No file |"
    r"No folder |No skill by that name|Could not|Couldn't|Error:)"
)


def failed(result: str, line: ToolLine | None = None) -> bool:
    """Whether a tool's result says it failed: a command that exited with an error, a path or name that wasn't
    there, arguments that didn't fit, or a tool server that answered with an error."""
    return bool(_FAILED.match(result or "")) or bool(line is not None and line.summary.startswith("tried "))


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


class Trouble:
    """What went wrong in one chat turn, and the brain that takes it over once one does (``helper``)."""

    def __init__(self, state, brain, text: str, images: list | None = None, *, may_hand_off: bool = True) -> None:
        self.state = state
        self.text = text
        self.images = images
        self.rounds = rounds_for(text)
        self.failures: Counter[str] = Counter()
        self.helper = None  # Claude, once it takes the turn
        self.blocked: str | None = None  # why Claude couldn't, once that was asked
        # Only a turn on the model at home, on your own words: a turn that carries on from a tool server's
        # result holds what that server sent, which you never picked Claude for.
        self._may = may_hand_off and getattr(brain, "where", "local") == "local"

    def _hand_off(self) -> bool:
        if not self._may or self.helper is not None:
            return self.helper is not None
        self.helper, self.blocked = helper(self.state, self.text, len(self.images or []))
        if self.helper is None:
            self._may = False  # asked once a turn: the answer won't change in the middle of it
        return self.helper is not None

    def saw(self, call: dict, result: str, line: ToolLine | None = None) -> str:
        """Note a tool's result. The second failure of the same tool hands the turn to Claude, or, when Claude may
        not take it, tells the model to stop repeating itself."""
        name = (call.get("function") or {}).get("name", "")
        if not failed(result, line):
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

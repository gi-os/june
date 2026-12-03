"""The prompt is ordered from what stays the same longest to what changes most, so a model server's cache of the start
of the prompt is reused turn after turn (``brain.system_prompt``, ``docs/models.md``)."""

import datetime as dt
import json
import time

from june_server import clock
from june_server.brain import TOOLS, Staged, system_prompt
from june_server.claude import to_claude
from june_server.skills import Skill
from test_chat import send
from test_local_model import fake_model, model_chat  # noqa: F401 (fixtures)

WISHES = "Answer in French. Keep it short."
PROFILE = "I'm Sam. I run on weekday mornings."


# --- the real chat turn, against a model server that records what it is sent ---------------------------------------


def test_three_turns_in_a_row_start_with_the_same_prompt_and_the_same_tools(model_chat, fake_model):
    state = model_chat.app.state.june
    state.pinned.owner_edit({"instructions": WISHES, "profile": PROFILE})
    for text in ("is the mac mini still dropping off the wifi", "lol ok", "what's on the gpu box"):
        send(model_chat, text=text, agent="local")
    chat = [call for call in fake_model.calls if call.get("stream") and call.get("tools")]
    assert len(chat) == 3
    systems = [call["messages"][0]["content"] for call in chat]
    # The tool definitions are the same bytes every turn.
    assert len({json.dumps(call["tools"]) for call in chat}) == 1
    # The stable part is what a turn with no message and no pages would start with, and every turn starts with it.
    soul = state.voice.system_prompt(frozenset())
    stable = system_prompt(soul, clock.today(), [], state.settings.you.name, "", skills=state.skills_for(frozenset())).stable
    assert all(system.startswith(stable) for system in systems)
    # How long the part every turn shares is, as the first line the model server's log can be compared with.
    shared = len(_common_prefix(systems))
    assert shared >= len(stable) > 1000
    # The order inside it: SOUL.md, instructions, profile, the date, the skills.
    first = systems[0]
    marks = [first.index("I'm June"), first.index(WISHES), first.index(PROFILE), first.index("Today is"), first.index("## Your skills")]
    assert marks == sorted(marks)
    # And what changes with the message comes after it: the pages come last of all.
    assert first.index("## What you remember") > first.index("## Your skills")
    assert "## What you remember" in systems[0] and "## What you remember" not in systems[1]


def _common_prefix(texts: list[str]) -> str:
    prefix = texts[0]
    for text in texts[1:]:
        while not text.startswith(prefix):
            prefix = prefix[:-1]
    return prefix


def test_the_conversation_only_grows_after_the_prompt(model_chat, fake_model):
    for text in ("first thing", "second thing"):
        send(model_chat, text=text, agent="local")
    first, second = [call["messages"] for call in fake_model.calls if call.get("stream") and call.get("tools")][:2]
    assert second[1 : len(first)] == first[1:]  # the second turn starts with everything the first one sent after its prompt


# --- the order, and a guard against a per-turn value above the line ---------------------------------------------------

TODAY = dt.date(2026, 12, 2)
SKILL = Skill(name="gpu-check", description="Look at the gpu box", instructions="Run the check. SKILLSTEPS", origin="you")


def build(message: str = "", pages=(), touched=(), withheld=(), today=TODAY, name="Sam", skills=None):
    return system_prompt("SOUL TEXT", today, pages, name, message, skills=[SKILL] if skills is None else skills, withheld=withheld, touched=touched)


def test_the_prompt_is_a_staged_string_with_the_same_words_in_any_order():
    prompt = build("hello")
    assert isinstance(prompt, Staged) and str(prompt) == prompt.stable + prompt.varying
    assert prompt.stable.startswith("SOUL TEXT") and prompt.varying == ""  # nothing varies with this message: all of it is stable
    assert (prompt + "\n\nmore").cut == prompt.cut  # a guide added at the end keeps the cut


def test_what_changes_with_the_message_is_below_the_line():
    base = build("")
    # The same kind of model, the same day: the stable part never moves, whatever the message.
    assert build("one thing").stable == build("another thing, longer, about the gpu check").stable == base.stable
    # A message that fits a skill puts its steps below the line, never above it.
    fitting = build("run the gpu check")
    assert "SKILLSTEPS" in fitting.varying and "SKILLSTEPS" not in fitting.stable
    # What the message is about is below the line; what the model can't see is above it (the same for every message to it).
    noted = build("my photos", touched=["photos"], withheld=["photos", "recordings"])
    assert "This message is about photos" in noted.varying and "This message is about" not in noted.stable
    assert "## What you can't see" in noted.stable
    assert noted.stable == build("something else", touched=["mail"], withheld=["recordings", "photos"]).stable


def test_the_day_is_in_the_stable_part_and_a_new_day_starts_a_new_prompt():
    assert "Wednesday, December 2, 2026" in build().stable
    assert build(today=dt.date(2026, 12, 3)).stable != build().stable


def test_skills_are_listed_in_the_same_order_whatever_order_they_come_in():
    other = Skill(name="backup-check", description="Look at the backups", instructions="steps", origin="you")
    assert build(skills=[SKILL, other]).stable == build(skills=[other, SKILL]).stable


def test_the_tool_definitions_are_a_fixed_list_in_a_fixed_order():
    names = [tool["function"]["name"] for tool in TOOLS]
    assert len(names) == len(set(names)) and json.dumps(TOOLS) == json.dumps(json.loads(json.dumps(TOOLS)))


def test_a_per_turn_value_put_above_the_line_is_caught():
    """Each thing a turn changes must stay out of the stable part. This feeds each one a marker and fails if one shows
    up above the line: put the message, the clock, a counter or an id in the stable part of ``system_prompt`` and it does."""
    prompt = build(
        "run the gpu check MESSAGEMARK", touched=["TOUCHEDMARK"], withheld=["recordings"],
        skills=[Skill(name="gpu-check", description="Look at the gpu box", instructions="Run it. SKILLSTEPS", origin="you")],
    )
    for marker in ("TOUCHEDMARK", "SKILLSTEPS"):
        assert marker in prompt.varying and marker not in prompt.stable, f"{marker} is above the line"
    # The message itself goes to the model as the last message, not in the system prompt at all.
    assert "MESSAGEMARK" not in prompt
    # A clock in the stable part would make two builds a moment apart differ.
    first = build("a").stable
    time.sleep(0.01)
    assert build("b").stable == first


# --- Claude's prompt cache --------------------------------------------------------------------------------------------


def test_claude_gets_the_same_words_with_a_cache_breakpoint_after_the_stable_part():
    prompt = build("run the gpu check")
    system, turns = to_claude([{"role": "system", "content": prompt}, {"role": "user", "content": "run the gpu check"}])
    assert [block["text"] for block in system] == [prompt.stable.strip(), prompt.varying.strip()]
    assert system[0]["cache_control"] == {"type": "ephemeral"} and "cache_control" not in system[1]
    assert "\n\n".join(block["text"] for block in system) == str(prompt).strip()  # the same words as the plain prompt


def test_a_prompt_with_nothing_that_varies_is_still_a_plain_string_for_claude():
    system, _ = to_claude([{"role": "system", "content": build("hello")}, {"role": "user", "content": "hello"}])
    assert isinstance(system, str)
    plain, _ = to_claude([{"role": "system", "content": "I'm June."}, {"role": "user", "content": "hi"}])
    assert plain == "I'm June."

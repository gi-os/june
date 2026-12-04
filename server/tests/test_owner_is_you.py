"""How June's notes name the person they belong to (issue 511): "you", as they read them on the day page, in What June
Did and on their pages. Every model that writes notes is told so, every background prompt that shows notes says who
"you" is, and a fact noted in chat keeps its time on the day page."""

import datetime as dt

from june_server import brain, clock
from june_server.brain import WRITE_YOU, you_in_notes
from june_server.connect import learn as claude_learn
from june_server.connect import tools as claude_tools
from june_server.inbox import learn as mail_learn
from june_server.worker import EXTRACT_GUIDE
from test_taint import chat
from test_taint import june as chatting  # noqa: F401 (fixture: a real server's state with a scripted model)
from test_worker import event, june, lm, steps, when  # noqa: F401 (fixtures: the worker with a fake model at home)


def test_a_fact_from_chat_calls_them_you_and_keeps_its_time_on_the_day_page(chatting, pinned_day):
    state = chatting
    state.brain.use("remember", about="Dana", kind="person", fact="Dana is your sister and lives in Portland")
    chat(state, "my sister Dana lives in Portland")
    fact = state.mine.store.find("Dana").facts[0]
    noted = dt.datetime.fromisoformat(state.mine.index.source_time(fact.source.id)).astimezone(clock.now().tzinfo)
    shown = [(entry.time, entry.text) for entry in state.life.day_page(fact.date).entries if entry.text.startswith("Noted on")]
    assert shown == [(f"{noted:%H:%M}", "Noted on Dana: Dana is your sister and lives in Portland")]  # when it was said, not 23:59
    assert [item.title for item in state.activity.page().items if item.kind == "remembered"] == [
        "Remembered: Dana is your sister and lives in Portland"
    ]


def test_every_model_that_writes_notes_is_told_to_call_them_you():
    remember = next(tool for tool in brain.TOOLS if tool["function"]["name"] == "remember")["function"]["description"]
    assert 'calling them "you"' in remember
    mail = mail_learn.PROMPT.format(owner="Sam", most=6, today="Thursday")
    assert 'calling the owner "you" and "your"' in mail and 'never "Sam"' in mail
    split = claude_learn.SPLIT_PROMPT.format(owner="Sam")
    assert 'about "you" and "your"' in split and 'never "Sam"' in split
    assert WRITE_YOU in EXTRACT_GUIDE
    assert 'call the owner "you"' in claude_tools.INSTRUCTIONS


def test_the_day_line_is_written_to_them(june, lm):
    june.importer.take("calendar", [event(1, "Dentist", 15, people=["Robin Vale"])])
    steps(june)
    asked = [call for call in lm.background() if any("Write your line for the day page" in str(m.get("content")) for m in call["messages"])]
    assert asked and all('They read it, so call them "you"' in str(call["messages"][-1]["content"]) for call in asked)


def test_the_chat_prompt_says_their_notes_call_them_you():
    assert 'Your notes call this person "you"' in brain.who_you_are_texting("Sam")
    assert 'Your notes call this person "you"' in brain.who_you_are_texting("")


def test_every_background_prompt_that_shows_notes_says_who_you_is(june, lm):
    june.importer.take(
        "calendar",
        [
            event(1, "Pick up the keys", 10, place="Cabin"),
            event(2, "Paint the door", 11, place="The cabin"),  # two names for one place: the same-page check
            event(3, "Dinner with Mara", 19, people=["Robin Vale"]),  # a name with no page: the mentions job
            event(4, "Lunch", 12, people=["Robin Vale"]),  # two facts and no summary: the summary job
        ],
    )
    steps(june)
    systems = [message["content"] for call in lm.background() for message in call["messages"] if message["role"] == "system"]
    line = you_in_notes("Sam")
    for job in ("say whether two pages", "one-line summary", "find people and places", "get ready for someone's day"):
        prompts = [system for system in systems if job in system]
        assert prompts, job
        assert all(line in system for system in prompts), job
    assert all(WRITE_YOU in system for system in systems if "one-line summary" in system)  # they read the summary too

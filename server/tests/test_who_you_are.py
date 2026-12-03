"""June knows who she is talking to: the person she works for, as "you", by the name they chose.

Our code calls that person "the owner", and much of what the model reads speaks of them as "they". The prompt says
once, at the top, who that is; the model-facing texts drop "owner"; the voice check catches a reply that still talks
about them in the third person; and "Call me ..." in their profile sets the name, ahead of [you] name in the config.
"""

import datetime as dt
import json

import pytest

from june_server import brain, pinned, voice
from june_server.state import TO_THEM
from test_chat import send
from test_local_model import fake_model, model_chat  # noqa: F401 (fixtures)
from test_skills import call
from test_wake_after_approval import answer, said_after, settled

TODAY = dt.date(2026, 12, 3)


def right_now(prompt: str) -> str:
    return prompt.split("## Right now\n\n", 1)[1].split("\n\n", 1)[0]


# --- the prompt says who she is texting ----------------------------------------------------------------------


def test_the_prompt_says_once_and_first_who_she_is_texting():
    prompt = brain.system_prompt("", TODAY, [], "Sam", "hi", skills=[])
    who = right_now(prompt)
    assert who.startswith("You're texting with Sam. Sam is the person you work for, and the one reading your replies.")
    assert '"they", "them" or "the owner" about the person you work for, that is this same person' in who
    assert 'Talk to them as "you". Never call them "the owner" or "the user"' in who and "by name or otherwise" in who
    assert brain.CALL_ME in prompt and "suggest_pinned" not in who  # with tools, she offers "Call me ..." for the profile
    assert prompt.count("You're texting with") == 1


def test_without_a_name_she_still_knows_who_it_is():
    who = right_now(brain.system_prompt("", TODAY, [], "", "hi", skills=[]))
    assert who.startswith("You're texting with the person you work for, the one reading your replies.")
    assert "You don't know their name yet. Don't make one up" in who and 'Talk to them as "you"' in who
    assert "by name" not in who


def test_a_call_has_no_tools_so_it_offers_no_profile_line():
    call_prompt, chat_prompt = brain.system_prompt("", TODAY, [], "Sam"), brain.system_prompt("", TODAY, [], "Sam", "hi", skills=[])
    assert 'Talk to them as "you"' in call_prompt and "suggest_pinned" not in call_prompt
    assert right_now(call_prompt) == right_now(chat_prompt)  # the start of the prompt is the same either way


# --- the name they chose ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("profile", "name"),
    [
        ("Call me Gio.", "Gio"),
        ("I'm a designer.\n- call me Gio, not Giovanni", "Gio"),
        ("My name is Giovanni Rossi but please call me Gio.", "Gio"),  # "call me" wins over "my name is"
        ("My name is Giovanni Rossi and I like tea.", "Giovanni Rossi"),
        ("Name: Sam", "Sam"),
        ("I work nights. Just call me Robin!", "Robin"),
        ("My dog will call me out on it", ""),  # not a name
        ("Call me Gio.\nCall me Jo.", "Jo"),  # the latest line wins: an approved card adds its line at the end
        ("Call me अनन्या", "अनन्या"),  # combining marks are part of a name
        ("Call me E\u0301lodie", "Élodie"),  # a decomposed accent, read as one letter
        ("Call me Sam for short", "Sam"),
        ("My name is Ana Lima for the record", "Ana Lima"),
        ("Call me Jan van Dijk", "Jan van Dijk"),
        ("Call me Sam.\nFor urgent issues, call me directly.", "Sam"),  # a phone call, not a name
        ("call me back tomorrow", ""),
        ("Call me 美咲。", "美咲"),  # punctuation in any script ends the name
        ("Call me 「美咲」", "美咲"),
        ("Call me Sam —nice to meet you!", "Sam"),  # any punctuation ends the name, a remark after it isn't part of it
        ("Call me Sam - nice to meet you", "Sam"),
        ("Call me Sam（Lee）", "Sam"),
        ("Call me Anne-Marie", "Anne-Marie"),  # a hyphen or an apostrophe inside a word stays
        ("Call me O'Neil", "O'Neil"),
        ("Call me María\u00a0José", "María José"),  # a no-break space inside a name is a space
        ("Call me 山田\u3000花子", "山田 花子"),  # an ideographic space too
        ("call me\u00a0Gio", "Gio"),
        ("Call me Sam\nAnd I like tea", "Sam"),  # a line break still ends it
        ("I run on weekday mornings.", ""),
    ],
)
def test_the_profile_says_what_to_call_them(profile, name):
    assert pinned.called(profile) == name


def test_call_me_in_the_profile_wins_over_the_config(model_chat, fake_model):
    june = model_chat.app.state.june
    assert june.your_name() == june.settings.you.name.strip()  # [you] name until the profile says otherwise
    june.pinned.owner_edit({"profile": "I run on weekday mornings.\nCall me Gio."})
    assert june.your_name() == "Gio"
    fake_model.replies.append("hey Gio")
    send(model_chat, text="hey", agent="local")
    system = fake_model.calls[-1]["messages"][0]["content"]
    assert "You're texting with Gio. Gio is the person you work for" in system and system.count("You're texting with") == 1


def test_a_cloud_model_gets_the_profile_name_only_when_it_touches_nothing_kept_home(model_chat):
    june = model_chat.app.state.june
    june.pinned.owner_edit({"profile": "Call me Gio."})
    june._keeps_home = lambda text: ["people"] if "Gio" in text else []
    assert june.your_name(frozenset({"recordings"})) == june.settings.you.name.strip()  # [you] name: it goes to the cloud already
    assert june.your_name() == "Gio"  # the model at home


# --- a turn after a card still talks to them -------------------------------------------------------------------


def test_after_an_approval_june_talks_to_them_as_you(model_chat, fake_model):
    fake_model.replies += [call("run_command", command="touch made.txt && echo made-it-42", why="Make a file"), "card's up"]
    proposal = dict(send(model_chat, text="make a file and tell me what it says", agent="local"))["proposal"]
    fake_model.replies += [
        "the owner approved it, and it printed made-it-42",  # mirrors the server's note: caught and rewritten once
        "you approved it, and it printed made-it-42",
    ]
    assert answer(model_chat, proposal)["status"] == "done"
    settled(model_chat)
    assert [m["text"] for m in said_after(model_chat)] == ["you approved it, and it printed made-it-42"]
    woke, rewrite = fake_model.calls[-2]["messages"], fake_model.calls[-1]["messages"]
    june = model_chat.app.state.june
    assert brain.who_you_are_texting(june.your_name()) in woke[0]["content"]
    assert woke[-1]["content"].startswith("(They approved it, and it ran.") and woke[-1]["content"].endswith(f"{TO_THEM})")
    assert all("the owner" not in json.dumps(m["content"]).lower() for m in woke[1:])  # only the prompt's own rule says it
    assert 'call them "you", never "the owner"' in rewrite[-1]["content"]


# --- the voice check ---------------------------------------------------------------------------------------------


def about_you(text, reader=""):
    return [hit.found for hit in voice.check(text, reader) if hit.rule == voice.ABOUT_YOU]


@pytest.mark.parametrize(
    "text",
    ["the owner approved it", "The user's calendar is clear", "their calendar is clear tomorrow", "They approved it, and it ran"],
)
def test_the_voice_check_catches_talk_about_the_reader(text):
    assert about_you(text)


@pytest.mark.parametrize(
    "text",
    [
        "the owner of the building said no",
        "the owners of the shop are away",
        "check the user agent string",
        "Dana moved their meeting to 3",
        "Hey Sam, the flight lands at 6",
        "Sam, look at this",
    ],
)
def test_the_voice_check_leaves_other_people_alone(text):
    assert about_you(text, "Sam") == []


def test_their_own_name_in_the_third_person_is_caught():
    assert about_you("Sam's flight lands at 6", "Sam") == ["Sam's"]
    assert about_you("Gio wants the blue one", "Gio Rossi") == ["Gio wants"]


def test_a_draft_to_someone_else_may_speak_of_them():
    june_voice = voice.Voice(None)
    june_voice.reader = lambda: "Sam"
    assert june_voice.review("Sam's flight lands at 6, the owner said hi", "draft") == []
    assert june_voice.review("the owner approved it", "card")  # a card is to them: counted and logged


async def _rewrite(text, hits):
    return "you approved it"


def test_a_reply_that_talks_about_them_is_rewritten_once():
    import asyncio

    june_voice = voice.Voice(None)
    june_voice.reader = lambda: "Sam"
    assert asyncio.run(june_voice.say("the owner approved it", _rewrite)) == "you approved it"
    assert asyncio.run(june_voice.say("the owner of the building approved it", _rewrite)) == "the owner of the building approved it"


# --- what the model reads says no "owner" -------------------------------------------------------------------------


def test_the_texts_the_model_reads_do_not_call_them_the_owner():
    from june_server import browser, redact
    from june_server.app_packages import acting

    for text in (pinned.INSTRUCTIONS_HEAD, pinned.PROFILE_HEAD, pinned.fenced("profile", "x"), browser.PRIVATE_PAGE,
                 redact.fence("x", "web page"), acting.SYSTEM, TO_THEM):
        assert "owner" not in text.lower(), text


def test_the_bake_off_has_a_chat_case_for_it():
    tasks = {task["id"]: task for task in json.loads(open("evals/bakeoff_tasks.json").read())}
    case = tasks["talk-to-you"]
    assert "the owner" in case["results"]["search_memory"].lower()  # the notes say it; the reply must not
    assert {"the owner", "the user"} <= set(case["answer_excludes"])

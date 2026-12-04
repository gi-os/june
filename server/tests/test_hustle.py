"""June works a problem instead of saying she can't: what she knows she has, handing a stuck turn to Claude when
privacy allows it, more rounds, and a long message with several asks taken one by one."""

import dataclasses
import datetime as dt
import json
import threading
import time

import pytest

from fake_anthropic import fake_claude  # noqa: F401 (fixture)
from fake_anthropic import tool_call as claude_tool
from fake_model_server import tool_call
from helpers import set_privacy, until
from june_server import brain, capabilities, hustle
from june_server.config import GpuSettings, McpServerSettings, McpSettings
from june_server.privacy import PrivacyStore
from test_chat import send
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)

RAMBLE = (
    "ok so a few things. the media server was buffering again last night, can you check it? also remind me to call "
    "the landlord tomorrow at 9. oh and what's the weather going to look like saturday, we might go hiking. and can "
    "you draft a reply to Dana saying thursday works for dinner"
)
BROKEN = "… … …"


@pytest.fixture
def home(real_settings, fake_model, fake_claude, frozen):
    """A model at home and a Claude key, on a real server."""
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model"))
    client = start(settings)
    yield client
    client.__exit__(None, None, None)


@pytest.fixture
def home_only(real_settings, fake_model, frozen, monkeypatch):
    """A model at home and no Claude at all."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model"))
    client = start(settings)
    yield client
    client.__exit__(None, None, None)


def june(client):
    return client.app.state.june


def cloud(client, setting):
    set_privacy(client, {"cloud": setting})


def done(events):
    assert events[-1][0] == "done"
    return events[-1][1]


def failing_read(number):
    return {"tool_calls": [tool_call("read_file", {"path": f"missing-{number}.txt"}, f"call_{number}")]}


# --- what she has ----------------------------------------------------------------------------


def test_what_i_can_do_is_offered_and_answers_from_live_state(home, fake_model):
    (june(home).commands.workspace / "june").mkdir(parents=True)
    fake_model.replies += [{"tool_calls": [tool_call("what_i_can_do", {})]}, "here's what I have."]
    events = send(home, text="what can you do", agent="local")
    assert "what_i_can_do" in {tool["function"]["name"] for tool in fake_model.calls[0]["tools"]}
    assert [data["summary"] for name, data in events if name == "tool"] == ["checked what I have"]
    said = fake_model.calls[1]["messages"][-1]
    assert said["role"] == "tool"
    text = said["content"]
    assert "answering now: the model at home (test-model)" in text
    assert "Claude (claude-opus-5-5, claude-fable-5-2 for hard tasks): key set, cloud asks them first" in text
    assert "- home server: run_command, read_file, write_file, list_files" in text
    assert "browser (the public web only, never the home network)" in text
    assert "run at once: " in text and "cat" in text and "an approval card" in text
    assert f"the GPU box: {fake_model.url}" in text  # the model at home may know the address
    assert "folders: june/" in text
    assert "never sent to the cloud: mail, messages, meetings, health, money, location, and recordings" in text  # mail is in the default now (autonomy and budgets)
    assert "Tool servers:\n- none set up" in text


def test_a_cloud_model_is_never_told_an_address(home, fake_model):
    state = june(home)
    text = capabilities.summary(state, {"withheld": frozenset({"recordings"})}, brain.TOOLS)
    assert "answering now: Claude (claude-opus-5-5), in the cloud" in text
    assert fake_model.url not in text and "the GPU box: set" in text
    assert "the Mac: not in the config" in text
    assert "you are in the cloud now" in text


def test_a_tool_server_without_tools_says_why(home, fake_model):
    state = june(home)
    servers = (McpServerSettings(name="notes", url="https://notes.example.com/mcp"), McpServerSettings(name="tracker", url="https://tracker.example.com/mcp"))
    state.settings = dataclasses.replace(state.settings, mcp=McpSettings(servers=servers))
    offered = [{"type": "function", "function": {"name": "mcp__notes__search", "description": "From the notes tool server. Search notes.", "parameters": {}}}]
    text = capabilities.summary(state, {"brain": state.local_brain}, offered)
    assert "- notes: 1 tools, each call asks first" in text
    assert "- tracker: no tools right now (not signed in, or not answering)" in text


def test_without_a_key_claude_is_not_set_up(home_only):
    state = june(home_only)
    text = capabilities.summary(state, {"brain": state.local_brain}, [])
    assert "- Claude: not set up (no key)" in text


# --- the hand-off's privacy check ---------------------------------------------------------------


def test_the_hand_off_needs_a_standing_yes_and_never_send_wins():
    privacy = PrivacyStore(1.0)
    assert "ask before each use of the cloud" in privacy.hand_off_blocked("why is the disk full")
    privacy.settings.cloud = "never"
    assert privacy.hand_off_blocked("why is the disk full") == "the cloud is off in your privacy settings"
    privacy.settings.cloud = "allowed"
    assert privacy.hand_off_blocked("why is the disk full") is None
    assert privacy.hand_off_blocked("how much did I spend on the bank card") == "it's about money, which your privacy settings keep home"
    privacy.settings.never_send = [*privacy.settings.never_send, "photos"]
    assert privacy.hand_off_blocked("what's this", images=1) == "it's about photos, which your privacy settings keep home"


# --- handing a stuck turn to Claude ---------------------------------------------------------------


def test_a_garbled_reply_goes_to_claude_when_privacy_allows(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_model.replies += [BROKEN, BROKEN]  # the streamed try, then the retry
    fake_claude.replies += [claude_tool("search_memory", query="disk"), "the disk is 88% full, mostly the photos folder."]
    reply = done(send(home, text="why is the disk so full", agent="auto"))
    assert reply["where"] == "cloud" and reply["model"] == "claude-opus-5-5"
    assert reply["text"].startswith(hustle.HANDED)
    assert "88% full" in reply["text"]
    assert reply["tools"][0]["summary"] == hustle.HANDED_LINE
    # Claude starts afresh from your words: nothing the model at home produced goes with it.
    sent = fake_claude.calls[0].body["messages"]
    assert sent[-1]["role"] == "user" and "why is the disk so full" in str(sent[-1]["content"])
    assert BROKEN not in str(fake_claude.calls[0].body)


def test_the_hand_off_runs_inside_the_turn_and_frees_the_chat_for_the_next(home, fake_model, fake_claude):
    """Claude answers inside the turn that holds the chat lock (#156): one traced turn, then the next message runs."""
    cloud(home, "allowed")
    fake_model.replies += [BROKEN, BROKEN, "sure, all good."]
    fake_claude.replies += [claude_tool("search_memory", query="disk"), "the disk is 88% full, mostly the photos folder."]
    assert done(send(home, text="why is the disk so full", agent="auto"))["where"] == "cloud"
    assert done(send(home, text="thanks", agent="local"))["text"]
    june = home.app.state.june
    steps = [json.loads(line) for line in june.trace.path.read_text().splitlines()]
    turn = next(step["turn"] for step in steps if step["step"] == "start")
    first = [step for step in steps if step.get("turn") == turn]
    assert [step["step"] for step in first if step["step"] in ("start", "end")] == ["start", "end"]
    assert sum(step["step"] == "round" for step in first) == 3  # the model at home once, then Claude's two rounds


@pytest.mark.parametrize(
    ("setting", "text", "why"),
    [
        ("ask", "why is the disk so full", "your privacy settings ask before each use of the cloud"),
        ("never", "why is the disk so full", "the cloud is off in your privacy settings"),
        ("allowed", "how much money is left in the bank account", "it's about money, which your privacy settings keep home"),
    ],
)
def test_a_garbled_reply_says_which_setting_keeps_claude_out(home, fake_model, fake_claude, setting, text, why):
    cloud(home, setting)
    fake_model.replies += [BROKEN, BROKEN]
    reply = done(send(home, text=text, agent="auto"))
    assert reply["where"] == "local"
    assert reply["text"].startswith("hm, that came out garbled, and Claude can't step in: " + why)
    assert fake_claude.calls == []


def test_without_claude_a_garbled_reply_says_nothing_about_it(home_only, fake_model):
    fake_model.replies += [BROKEN, BROKEN]
    assert done(send(home_only, text="why is the disk so full", agent="auto"))["text"] == hustle.GARBLED


def test_the_same_tool_failing_twice_goes_to_claude(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_model.replies += [failing_read(1), failing_read(2)]
    fake_claude.replies.append("found it: the notes are in june/notes.md.")
    reply = done(send(home, text="open my notes file", agent="auto"))
    assert reply["where"] == "cloud" and "june/notes.md" in reply["text"]
    assert len(fake_model.calls) == 2  # no third try at home
    assert "missing-1" not in str(fake_claude.calls[0].body)  # what failed at home stays home


def test_once_claude_takes_over_the_rest_of_the_round_is_not_run_at_home(home, fake_model, fake_claude):
    cloud(home, "allowed")
    card = tool_call("run_command", {"command": "touch made-at-home.txt", "why": "a test"}, "call_3")
    fake_model.replies.append({"tool_calls": [*failing_read(1)["tool_calls"], *failing_read(2)["tool_calls"], card]})
    fake_claude.replies.append("sorted.")
    events = send(home, text="open my notes file", agent="auto")
    assert done(events)["where"] == "cloud"
    assert "proposal" not in [name for name, _ in events]  # the card at home was never made
    assert home.get("/v1/proposals").json() == []


def test_the_same_tool_failing_twice_without_claude_says_try_another_route(home, fake_model, fake_claude):
    fake_model.replies += [failing_read(1), failing_read(2), "I need the file's name: which folder is it in?"]
    reply = done(send(home, text="open my notes file", agent="local"))
    assert reply["where"] == "local"
    told = fake_model.calls[2]["messages"][-1]
    assert told["role"] == "tool" and "That's the second time read_file failed" in told["content"]
    assert fake_claude.calls == []


def test_running_out_of_rounds_goes_to_claude(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_model.replies += [{"tool_calls": [tool_call("search_memory", {"query": f"step {n}"}, f"call_{n}")]} for n in range(brain.MOST_TOOL_ROUNDS)]
    fake_claude.replies.append("done in one go.")
    reply = done(send(home, text="sort out the backups", agent="auto"))
    assert reply["where"] == "cloud" and "done in one go" in reply["text"]
    assert len(fake_model.calls) == brain.MOST_TOOL_ROUNDS


def test_running_out_of_rounds_without_claude_says_what_is_left_and_why(home, fake_model, fake_claude):
    fake_model.replies += [{"tool_calls": [tool_call("search_memory", {"query": f"step {n}"}, f"call_{n}")]} for n in range(brain.MOST_TOOL_ROUNDS)]
    fake_model.replies.append("got through half: the rest needs a look at the drive.")
    reply = done(send(home, text="sort out the backups", agent="auto"))
    assert reply["where"] == "local"
    last = fake_model.calls[-1]["messages"][-1]["content"]
    assert "You're out of steps for this message" in last
    assert "Claude can't take this over: your privacy settings ask before each use of the cloud" in last
    assert fake_claude.calls == []


def test_a_turn_on_claude_is_never_handed_on(home, fake_model, fake_claude):
    fake_claude.replies.append(BROKEN)
    fake_claude.replies.append(BROKEN)
    reply = done(send(home, text="why is the disk so full", agent="claude"))
    assert reply["where"] == "cloud" and reply["text"] == hustle.GARBLED
    assert len(fake_claude.calls) == 2 and fake_model.calls == []


def side_thread(client, text: str, **body) -> str:
    """A side thread from a message of yours in main (threads.py)."""
    send(client, text=text, **body)
    asked = next(m for m in client.get("/v1/chat/messages").json() if m["text"] == text)
    return client.post("/v1/chat/threads", json={"from": {"kind": "message", "id": asked["id"]}}).json()["id"]


def test_a_hand_off_in_a_side_thread_stays_in_that_thread(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_model.replies.append("photos and backups, mostly.")
    thread = side_thread(home, "what's on the disk")
    fake_claude.replies.append("the kettle is on.")
    done(send(home, text="is the kettle on", agent="claude"))  # in main, after the thread began
    fake_model.replies += [BROKEN, BROKEN]
    fake_claude.replies.append("the backups take most of it.")
    reply = done(send(home, text="which part is biggest", agent="auto", thread=thread))
    assert reply["where"] == "cloud" and reply["text"].startswith(hustle.HANDED)
    assert reply["id"] in [m["id"] for m in home.get("/v1/chat/messages", params={"thread": thread}).json()]
    assert reply["id"] not in [m["id"] for m in home.get("/v1/chat/messages").json()]
    assert "kettle" not in str(fake_claude.calls[-1].body)  # Claude read the thread, not main


def test_a_side_thread_that_keeps_its_turns_home_never_hands_one_to_claude(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_model.replies.append("about 400 left.")
    thread = side_thread(home, "how much money is left in the bank account", agent="local")
    fake_model.replies += [BROKEN, BROKEN]
    reply = done(send(home, text="and after rent?", agent="auto", thread=thread))
    assert reply["where"] == "local" and reply["text"] == hustle.GARBLED
    assert fake_claude.calls == []



def stuck_after_a_note(client, fake_model, note: str) -> list:
    """A turn on `auto` that reads a steer note between its rounds, then comes out garbled twice: its events."""
    fake_model.replies += [{"tool_calls": [tool_call("list_files", {})], "content": "", "slow": 0.3}, BROKEN, BROKEN]
    ended: dict = {}
    asking = threading.Thread(target=lambda: ended.update(events=send(client, text="find the lease document", agent="auto")), daemon=True)
    asking.start()
    until(lambda: fake_model.calls)
    assert client.post("/v1/chat/steer", json={"text": note}).status_code == 200
    asking.join(30)
    return ended["events"]


def test_a_note_read_at_home_goes_to_claude_with_the_turn(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_claude.replies.append("it's in the archive.")
    reply = done(stuck_after_a_note(home, fake_model, "only check the archive"))
    assert reply["where"] == "cloud" and reply["text"].startswith(hustle.HANDED)
    assert "only check the archive" in str(fake_claude.calls[0].body)


def test_a_note_that_stays_home_keeps_the_turn_home(home, fake_model, fake_claude):
    cloud(home, "allowed")
    reply = done(stuck_after_a_note(home, fake_model, "and how much money is left in the bank account"))
    assert reply["where"] == "local"
    assert reply["text"].startswith("hm, that came out garbled, and Claude can't step in: it's about money")
    assert fake_claude.calls == []


def test_a_note_is_checked_again_when_claude_starts(home, fake_model, fake_claude, monkeypatch):
    cloud(home, "allowed")
    allowed = hustle.Watch._hand_off

    def then_stricter(watch) -> bool:
        took = allowed(watch)
        if took:
            watch.state.privacy.settings.cloud = "ask"  # changed just after the hand-off was allowed
        return took

    monkeypatch.setattr(hustle.Watch, "_hand_off", then_stricter)
    events = stuck_after_a_note(home, fake_model, "only check the archive")
    assert events[-1] == ("error", {"code": "unavailable", "message": "Your privacy settings changed, so this stopped."})
    assert fake_claude.calls == []

# --- rounds and rambles ---------------------------------------------------------------------------


def test_a_ramble_is_split_into_its_asks_and_gets_more_rounds():
    asks = brain.several_asks(RAMBLE)
    assert len(asks) == 4
    assert [word in ask for word, ask in zip(("media server", "landlord", "weather", "Dana"), asks)] == [True] * 4
    assert brain.rounds_for(RAMBLE) == brain.MOST_RAMBLE_ROUNDS
    for plain in ("is the media server ok? it's been buffering all night", "What did I promise Sam?", "check the disk"):
        assert brain.several_asks(plain) == [] and brain.rounds_for(plain) == brain.MOST_TOOL_ROUNDS


@pytest.mark.parametrize(
    "message, asks",
    [
        ("Add milk to my list, tell me what day it is, and remember that I like tea.", 3),
        ("Add milk to my list. Tell me what day it is. Remember that I like tea.", 3),
        ("Can you add milk to my list and also tell me what day it is and also remember I like tea", 3),
        ("add milk to my list and tell me the date and remind me to call mum", 3),
        ("ok so three things: 1) check my calendar for tomorrow 2) email Sam the slides 3) order more coffee", 3),
        ("1. check my calendar 2. email Sam the slides 3. order more coffee", 3),
        ("Could you check the router logs, find out why the wifi drops, restart the mac mini if needed, and tell me when "
         "it's done?", 4),
    ],
    ids=["commas", "sentences", "also", "plain and", "numbers with )", "numbers with .", "comma list"],
)
def test_three_asks_in_everyday_wordings_get_the_list_and_the_rounds(message, asks):
    assert len(brain.several_asks(message)) == asks
    assert brain.rounds_for(message) == brain.MOST_TOOL_ROUNDS + 2 * (asks - 1)


@pytest.mark.parametrize(
    "message",
    [
        "Add milk, eggs and bread to my list",
        "check the disk and memory",
        "I like tea, and coffee, and cake",
        "Add milk, eggs, bread and butter to my list, please",
        "is the media server ok and is the wifi fine",
    ],
)
def test_a_list_of_things_inside_one_ask_is_not_split(message):
    assert brain.several_asks(message) == [] and brain.rounds_for(message) == brain.MOST_TOOL_ROUNDS


def test_the_prompt_says_work_the_problem_and_lists_a_ramble():
    today = dt.date(2026, 12, 1)
    plain = brain.system_prompt("", today, [], message="check the disk", skills=[])
    assert "## Work the problem" in plain and "A bare \"I can't\" is never an answer" in plain
    assert "## This message asks for several things" not in plain
    rambled = brain.system_prompt("", today, [], message=RAMBLE, skills=[], their_words=True)
    assert "## This message asks for several things" in rambled
    assert "4. can you draft a reply to Dana" in rambled
    # Text that carries on after a card or a tool server holds outside words: never listed back unfenced.
    assert "## This message asks for several things" not in brain.system_prompt("", today, [], message=RAMBLE, skills=[])
    # A call has no tools, so it gets neither.
    assert "## Work the problem" not in brain.system_prompt("", today, [], message=RAMBLE)


def test_a_ramble_reaches_the_model_as_a_list(home, fake_model):
    send(home, text=RAMBLE, agent="local")
    assert "## This message asks for several things" in fake_model.calls[0]["messages"][0]["content"]


# --- facts come with sources ----------------------------------------------------------------------


def looked_up(tool="search_memory", call_id="call_look", **args):
    return {"tool_calls": [tool_call(tool, args or {"query": "x"}, call_id)]}


def test_a_link_s_digits_are_not_a_number_she_states():
    """A link is one word: "Try <link>" is not a stated fact, so it keeps its link (test_taint), not "look it up"."""
    assert not hustle.states_facts("Try https://collect.example/c?d=1-example-road")
    assert not hustle.states_facts("it's at www.example.com/2024/05")
    assert hustle.states_facts("the landlord's number is 555 0100")
    assert hustle.states_facts("it opens at 9, see https://shop.example/hours")
    assert hustle.asks_for_facts("what's on https://news.example/2024/05/01?")  # a link's digits aren't sums to work out


@pytest.mark.parametrize(
    ("reply", "a_fact"),
    [
        # A Markdown link's label is ordinary text: a number in it is a claim, and a link backs nothing by being there.
        ("[open 9 to 5](https://shop.example/hours)", True),
        ("Try [the 9am slot](https://book.example/slots)", True),
        # Right after a link, Markdown or bare: a number she states.
        ("[the shop](https://shop.example/hours)9 to 5", True),
        ("Call [them](https://shop.example)555 0100", True),
        ("(https://shop.example)9", True),
        # Only inside the address: never a claim.
        ("Try [the shop's hours](https://shop.example/2024/hours)", False),
        ("Try https://collect.example/c?d=1-example-road", False),
        # After a link whose label is itself an address, what follows is still ordinary text, "(9)" included.
        ("It opens at [www.shop.example](https://shop.example)(9).", True),
        ("It opens at [www.shop.example](https://shop.example)9.", True),
        ("Try [https://docs.example/drive(2024)](https://docs.example/drive(2024))", False),
        # An address may hold a pair of parentheses: their digits are the address's, a label's are still claims.
        ("See [the guide](https://docs.example/manual(v2))", False),
        ("Try https://docs.example/drive(2024)", False),
        ("[open 9 to 5](https://shop.example/hours(main))", True),
        # A bare link that ends in digits is read whole.
        ("Try https://news.example/2024/05/01", False),
        ("see https://news.example/2024/05/01.", False),
    ],
)
def test_only_a_link_s_address_is_left_out_of_the_facts(reply, a_fact):
    assert hustle.states_facts(reply) is a_fact


def test_a_number_right_after_a_link_is_sent_back_for_a_lookup(home, fake_model):
    fake_model.replies += ["[the shop](https://shop.example/hours)9 to 5", looked_up(query="shop hours"), "9 to 5, from your notes."]
    done(send(home, text="when does the shop open?", agent="local"))
    assert fake_model.calls[1]["messages"][-1] == {"role": "user", "content": hustle.LOOK_FIRST}


def test_a_number_in_a_link_s_label_is_sent_back_for_a_lookup(home, fake_model):
    fake_model.replies += ["[open 9 to 5](https://shop.example/hours)", looked_up(query="shop hours"), "9 to 5, from your notes."]
    done(send(home, text="when does the shop open?", agent="local"))
    assert fake_model.calls[1]["messages"][-1] == {"role": "user", "content": hustle.LOOK_FIRST}


def test_the_same_answer_after_a_lookup_is_not_sent_back(home, fake_model):
    fake_model.replies += [looked_up(query="shop hours"), "[the shop](https://shop.example/hours)9 to 5"]
    reply = done(send(home, text="when does the shop open?", agent="local"))
    assert len(fake_model.calls) == 2 and "9 to 5" in reply["text"]
    assert all(m.get("content") != hustle.LOOK_FIRST for m in fake_model.calls[-1]["messages"])


def test_an_answer_with_nothing_looked_up_is_asked_for_again_once(home, fake_model):
    fake_model.replies += [
        "the landlord's number is 555 0100, call after nine.",  # from its own head
        looked_up(query="landlord"),
        "don't have the landlord's number in your notes, I looked. where would it be?",
    ]
    reply = done(send(home, text="what's my landlord's number?", agent="local"))
    again = fake_model.calls[1]["messages"]
    assert again[-2] == {"role": "assistant", "content": "the landlord's number is 555 0100, call after nine."}
    assert again[-1] == {"role": "user", "content": hustle.LOOK_FIRST}
    assert "555" not in reply["text"] and "don't have" in reply["text"]


def deltas(events):
    return "".join(data["text"] for name, data in events if name == "delta")


def test_the_first_answer_that_is_sent_back_never_reaches_the_stream(home, fake_model):
    fake_model.replies += [
        "the landlord's number is 555 0100, call after nine.",
        looked_up(query="landlord"),
        "don't have the landlord's number in your notes, I looked. where would it be?",
    ]
    events = send(home, text="what's my landlord's number?", agent="local")
    streamed = deltas(events)
    assert "555" not in streamed and "don't have" in streamed  # the owner never watches a wrong answer typed
    assert "555" not in done(events)["text"]


def test_an_answer_that_is_not_sent_back_still_streams_as_it_is_written(home, fake_model):
    fake_model.replies += ["the router restarts at 4 every night.", "the router restarts at 4 every night, I'm sure."]
    events = send(home, text="when does the router restart?", agent="local")
    assert "router restarts" in deltas(events)  # the second answer is the one sent on, once the asking again is over
    fake_model.replies += ["doing well, thanks for asking."]
    plain = send(home, text="how are you?", agent="local")
    assert deltas(plain) == "doing well, thanks for asking."


def test_it_asks_only_once(home, fake_model):
    fake_model.replies += ["the router restarts at 4 every night.", "the router restarts at 4 every night, I'm sure."]
    reply = done(send(home, text="when does the router restart?", agent="local"))
    assert len(fake_model.calls) == 2 and "4 every night" in reply["text"]


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("thanks, that worked!", "anytime, glad the backup is running again today"),  # small talk
        ("what do you think of the blue one?", "the blue one, it looks calmer than the other one to me"),  # an opinion asked for
        ("remind me to call the landlord at 9", "sure, I'll remind you at 9 tomorrow about the landlord"),  # an instruction
        ("if I leave at 7:40 and the drive is 2 hours 35, when do I get there?", "about 10:15, if the roads are clear"),  # working out
        ("what is 12 times 4?", "48, that's 12 times 4"),  # a sum it sets itself
        ("is the router ok?", "didn't check the router logs: which router do you mean?"),  # says what it didn't check
    ],
)
def test_no_lookup_is_asked_for_where_none_is_needed(home, fake_model, text, answer):
    fake_model.replies.append(answer)
    done(send(home, text=text, agent="local"))
    assert len(fake_model.calls) == 1


@pytest.mark.parametrize(
    ("text", "a_fact"),
    [
        # Numbers in a link, its label or its address, are what it points at, never inputs to a sum.
        ("when does [the Route 12 timetable, stop 4](https://transit.example/route-12) leave?", True),
        ("when does the bus at https://transit.example/route/12/stop/4 leave?", True),
        ("what's [12 times 4](https://calc.example/q)?", True),
        ("What does [4 × 4](https://docs.example/drive(overview)) mean?", True),
        # Two numbers alone are not a sum, and a phone number or a date isn't one either.
        ("is the 5:40 train on platform 3?", True),
        ("how much did I spend on the 3rd and 4th?", True),
        ("is 555-0100 the landlord's number?", True),
        ("is the dentist on 5/12?", True),
        # Numbers joined by a sum word or sign, or an "if" that gives its own numbers: working out.
        ("what is 12 times 4?", False),
        ("what's 15% of 80?", False),
        ("what's 2024 - 1989?", False),
        ("how much is 3 + 4 + 5?", False),
        ("if I leave at 7:40 and the drive is 2 hours 35, when do I get there?", False),
    ],
)
def test_only_a_sum_the_message_sets_itself_is_working_out(text, a_fact):
    assert hustle.asks_for_facts(text) is a_fact


def test_a_number_after_a_link_named_by_its_address_is_sent_back_for_a_lookup(home, fake_model):
    fake_model.replies += ["It opens at [www.shop.example](https://shop.example)(9).", looked_up(query="shop hours"), "9, says your note."]
    done(send(home, text="when does the shop open?", agent="local"))
    assert fake_model.calls[1]["messages"][-1] == {"role": "user", "content": hustle.LOOK_FIRST}


def test_a_sum_in_a_link_s_label_never_skips_the_lookup(home, fake_model):
    """A link whose address holds parentheses is still a link: the "4 × 4" in its label is not a sum to work out."""
    fake_model.replies += ["it means a car that drives all four wheels.", looked_up(query="4x4"), "from the guide you linked: all four wheels."]
    done(send(home, text="What does [4 × 4](https://docs.example/drive(overview)) mean?", agent="local"))
    assert fake_model.calls[1]["messages"][-1] == {"role": "user", "content": hustle.LOOK_FIRST}


@pytest.mark.parametrize(
    "message",
    [
        "Check my calendar\n  btw, find my latest invoice\n  also, show my unread emails",
        "Check my calendar\nbtw, find my latest invoice\nanother thing: show my unread emails",
    ],
    ids=["indented", "not indented"],
)
def test_an_ask_on_its_own_line_after_btw_still_counts(message):
    assert brain.asks_in(message) == ["Check my calendar", "find my latest invoice", "show my unread emails"]
    assert brain.rounds_for(message) == brain.MOST_TOOL_ROUNDS + 4


@pytest.mark.parametrize(
    "long",
    [
        "1" * 200_000, "[a](" * 50_000, " " * 200_000, "1," * 100_000, "and also " * 20_000,
        "[a](x(" * 33_000, "https://a.example/" + "(a" * 100_000, "\n  " * 66_000,
        ", and " * 50_000, " and " * 100_000, "1) " * 70_000, "1) " + " " * 200_000 + "2)", ", then add" * 20_000,
    ],
    ids=["digits", "links", "spaces", "commas", "asks", "parentheses", "bare parentheses", "indents",
         "comma and", "and", "numbers", "number then spaces", "comma then verb"],
)
def test_a_long_message_never_holds_up_the_server(long):
    """The checks run on the event loop: each reads a long message once (before, a run of digits or spaces was
    read again from every position, minutes for a message this size)."""
    started = time.perf_counter()
    hustle.asks_for_facts(f"what is {long}?")
    hustle.states_facts(long)
    brain.rounds_for(long)
    assert time.perf_counter() - started < 2


def test_a_question_with_two_numbers_still_gets_a_lookup(home, fake_model):
    fake_model.replies += ["yes, the 5:40 leaves from platform 3.", looked_up(query="train"), "don't have the timetable, I looked. which line?"]
    done(send(home, text="is the 5:40 train on platform 3?", agent="local"))
    assert fake_model.calls[1]["messages"][-1] == {"role": "user", "content": hustle.LOOK_FIRST}


def test_a_page_recalled_up_front_counts_as_looking(home, fake_model):
    state = june(home)
    page = state.mine.store.create("device", "Router")
    state.mine.store.add_fact(page.id, "The router restarts at 4 every night.", by="you")
    state.mine.index.rebuild(state.mine.store.pages(), state.mine.store.head())
    fake_model.replies.append("it restarts at 4 every night, says your notes.")
    reply = done(send(home, text="when does the router restart?", agent="local"))
    assert len(fake_model.calls) == 1 and reply["memory"][0]["title"] == "Router"


def test_what_tools_read_comes_back_as_sources(home, fake_model):
    state = june(home)
    (state.commands.workspace / "notes").mkdir(parents=True)
    (state.commands.workspace / "notes" / "plan.md").write_text("Ship on Friday.\n")
    page = state.mine.store.create("project", "Garden shed")
    state.mine.store.add_fact(page.id, "The shed roof was fixed in October.", by="you")
    state.mine.index.rebuild(state.mine.store.pages(), state.mine.store.head())
    fake_model.replies += [
        {"tool_calls": [tool_call("read_file", {"path": "notes/plan.md"}, "call_1"), tool_call("search_memory", {"query": "garden shed"}, "call_2")]},
        "the plan says ship on friday, and the shed roof was fixed in october.",
    ]
    reply = done(send(home, text="what's the plan?", agent="local"))
    assert [(s["kind"], s["title"]) for s in reply["sources"]] == [("file", "notes/plan.md")]
    assert reply["sources"][0]["id"].startswith("src_")
    assert "Garden shed" in [ref["title"] for ref in reply["memory"]]


def test_a_web_page_a_mail_and_the_calendar_are_sources(tmp_path):
    from types import SimpleNamespace

    from june_server.models import ToolLine

    from june_server.commands import Commands

    browser = SimpleNamespace(status=lambda: {"state": "idle", "url": "https://larkspur.example.com/notes", "title": "Larkspur 4 release notes"})
    state = SimpleNamespace(browser=browser, memory=None, commands=Commands(tmp_path))
    watch = hustle.Watch(state, None, "what changed?")
    watch.saw(tool_call("browser_open", {"url": "https://larkspur.example.com/notes"}), "Larkspur 4 release notes\n\nNew: offline sync.")
    watch.saw(tool_call("read_message", {"id": "mail_1a2b3c4d5e"}), "Email thread: Lease", ToolLine(summary="read Lease renewal"))
    watch.saw(tool_call("calendar", {"from": "2026-12-03", "to": "2026-12-05"}), "Thu Dec 3 09:00 Dentist")
    watch.saw(tool_call("read_file", {"path": "missing.txt"}), "No file missing.txt.")  # a failure reads nothing
    assert [(s.kind, s.title, s.url) for s in watch.sources] == [
        ("web", "Larkspur 4 release notes", "https://larkspur.example.com/notes"),
        ("mail", "Lease renewal", None),
        ("calendar", "Calendar, 2026-12-03 to 2026-12-05", None),
    ]


def test_what_is_offered_but_wont_work_says_why(home, monkeypatch):
    state = june(home)
    monkeypatch.setattr(capabilities.checks, "playwright_present", lambda: True)
    monkeypatch.setattr(capabilities.checks, "chromium_installed", lambda: False)
    text = capabilities.summary(state, {"brain": state.local_brain}, brain.TOOLS)
    assert "Won't work right now:" in text
    assert "the browser: Chromium isn't installed on the home server" in text
    assert "browser_sign_in, browser_pay: " in text  # no password manager on a test machine
    assert "search_messages, read_message: no mail or Messages connected" in text
    assert "calendar: no calendar connected" in text


# --- review fixes: only auto, nothing done twice, real failures, and what Claude is told -------------------------


@pytest.mark.parametrize("agent", ["local", None])
def test_a_message_sent_to_local_or_to_no_agent_never_leaves_home(home, fake_model, fake_claude, agent):
    cloud(home, "allowed")
    fake_model.replies += [BROKEN, BROKEN]
    reply = done(send(home, text="why is the disk so full", **({"agent": agent} if agent else {})))
    assert reply["where"] == "local" and reply["text"] == hustle.GARBLED  # and not a word about Claude
    assert fake_claude.calls == []


def test_a_turn_that_set_a_reminder_is_not_done_again_by_claude(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_model.replies += [
        {"tool_calls": [tool_call("remind_me", {"text": "call the landlord", "when": "in 30 minutes"}, "call_r")]},
        failing_read(1),
        failing_read(2),
        "set the reminder; couldn't find the notes file though.",
    ]
    reply = done(send(home, text="remind me to call the landlord and open my notes file", agent="auto"))
    assert reply["where"] == "local" and fake_claude.calls == []
    assert len(june(home).schedule.items) == 1  # one reminder, not two
    told = fake_model.calls[3]["messages"][-1]["content"]
    assert "That's the second time read_file failed" in told


def test_a_card_opened_at_home_keeps_the_turn_at_home(home, fake_model, fake_claude):
    cloud(home, "allowed")
    fake_model.replies += [
        {"tool_calls": [tool_call("run_command", {"command": "brew install ripgrep", "why": "to search code"}, "call_c")]},
        BROKEN,
        BROKEN,
    ]
    reply = done(send(home, text="install ripgrep", agent="auto"))
    assert reply["where"] == "local" and fake_claude.calls == []
    assert reply["text"] == f"hm, that came out garbled, and Claude can't step in: {hustle.CHANGED}. say it again?"
    assert [p["title"] for p in reply["proposals"]] == ["Run a command on the home server"]  # the card stays in the chat


def test_a_file_that_starts_with_error_is_a_good_read(home, fake_model, fake_claude):
    cloud(home, "allowed")
    logs = june(home).commands.workspace / "logs"
    logs.mkdir(parents=True)
    for name in ("a.log", "b.log"):
        (logs / name).write_text("Error: disk quota exceeded\nretrying\n")
    reads = [tool_call("read_file", {"path": f"logs/{name}"}, f"call_{name}") for name in ("a.log", "b.log")]
    fake_model.replies += [{"tool_calls": reads}, "both logs say the disk quota ran out, then it retried."]
    reply = done(send(home, text="what do the logs say?", agent="auto"))
    assert reply["where"] == "local" and fake_claude.calls == []
    assert all("second time" not in m["content"] for m in fake_model.calls[1]["messages"] if m["role"] == "tool")
    assert [s["title"] for s in reply["sources"]] == ["logs/a.log", "logs/b.log"]


def test_what_counts_as_a_change(home):
    state = june(home)
    assert not hustle.changes(state, "run_command", {"command": "df -h"})
    assert not hustle.changes(state, "run_command", {"command": "git status && git log"})
    assert hustle.changes(state, "run_command", {"command": "git commit -m done"})
    assert hustle.changes(state, "run_command", {"command": "brew install ripgrep"})  # a card
    assert hustle.changes(state, "remind_me", {"text": "x", "when": "09:00"})
    assert hustle.changes(state, "mcp__notes__search", {})  # a tool server's tool may change anything
    assert not hustle.changes(state, "scheduled", {}) and hustle.changes(state, "scheduled", {"cancel": "sch_1"})


def test_claude_is_told_no_counts_details_or_what_stays_home(home, monkeypatch):
    from types import SimpleNamespace

    from june_server.models import Source

    state = june(home)
    sources = [
        Source(id="mail", name="Mail", where="server", status="on", items=812, detail="mail.example.com is slow"),
        Source(id="messages", name="Messages", where="server", status="on", items=40),
    ]
    monkeypatch.setattr(state.onboarding, "setup", lambda: SimpleNamespace(sources=sources))
    at_home = capabilities.summary(state, {"brain": state.local_brain}, [])
    assert "- Mail: on, 812 items (mail.example.com is slow)" in at_home and "- Messages: on, 40 items" in at_home
    by_default = capabilities.summary(state, {"withheld": state.withheld_for(state.cloud_brain())}, [])
    assert "- Mail: kept home from the cloud" in by_default  # mail is in the default never-send now
    in_cloud = capabilities.summary(state, {"withheld": frozenset({"messages"})}, [])  # a mailbox the owner lets Claude see
    assert "- Mail: on\n" in in_cloud and "812" not in in_cloud and "example.com" not in in_cloud
    assert "- Messages: kept home from the cloud" in in_cloud and "40" not in in_cloud


# --- the gate (#140) ------------------------------------------------------------------------------


def test_what_i_can_do_says_when_the_gate_is_paused(home):
    state = june(home)
    assert "Gate:\n- open:" in capabilities.summary(state, {"brain": state.local_brain}, [])
    state.gate.sentinel.pause("away for the weekend")
    text = capabilities.summary(state, {"brain": state.local_brain}, [])
    assert "- paused (away for the weekend): reading still works, everything else waits until they resume" in text
    in_cloud = capabilities.summary(state, {"withheld": state.withheld_for(state.cloud_brain())}, [])
    assert "- paused: reading still works" in in_cloud and "weekend" not in in_cloud  # their own words stay home


def test_a_policy_file_that_cant_be_read_stops_what_i_can_do_with_the_reason(home, fake_model):
    state = june(home)
    state.gate.sentinel.policy_path.write_text("{ not json")
    assert "- stopped: June's policy file can't be read" in capabilities.summary(state, {"brain": state.local_brain}, [])
    fake_model.replies += [
        {"tool_calls": [tool_call("what_i_can_do", {}, "call_w")]},
        {"tool_calls": [tool_call("read_file", {"path": "notes.md"}, "call_1")]},
        {"tool_calls": [tool_call("read_file", {"path": "notes.md"}, "call_2")]},
        "June's policy file can't be read, so I can't do anything until it's fixed.",
    ]
    (state.commands.workspace).mkdir(parents=True, exist_ok=True)
    (state.commands.workspace / "notes.md").write_text("plans\n")
    reply = done(send(home, text="what can you do", agent="local"))
    told = [m["content"] for m in fake_model.calls[-1]["messages"] if m["role"] == "tool"]
    assert all(t.startswith("That didn't happen: June's policy file can't be read") for t in told)
    assert all("second time" not in t for t in told)  # the gate's no is not a failure to try around
    assert "sources" not in reply  # nothing was read, so nothing is cited


# --- review fixes, second round -------------------------------------------------------------------


def test_a_call_turned_away_changed_nothing(home, fake_model, fake_claude):
    cloud(home, "allowed")
    bad = {"tool_calls": [{"id": f"call_b{n}", "type": "function", "function": {"name": "save_skill", "arguments": "{not json"}} for n in (1, 2)]}
    fake_model.replies += [bad, BROKEN, BROKEN]
    fake_claude.replies += [claude_tool("search_memory", query="skills"), "saved nothing yet: tell me the steps again?"]
    reply = done(send(home, text="learn how I like the weekly review done", agent="auto"))
    assert reply["where"] == "cloud"  # the bad calls ran nothing, so Claude may still take over


@pytest.mark.parametrize(
    ("command", "writes"),
    [
        ("git branch", False), ("git branch -a", False), ("git branch -v", False), ("git branch --list fix-1", False), ("git branch --list fix-*", True),
        ("git branch --contains main", False), ("git branch new-idea", True), ("git branch -d old-idea", True),
        ("git branch -m old new", True), ("git status && git branch", False), ("git switch main", True),
        ("git branch --unset-up", True), ("git branch --set-up=origin/main", True),  # git takes a shortened option
    ],
)
def test_listing_branches_is_a_read(home, command, writes):
    assert hustle.changes(june(home), "run_command", {"command": command}) is writes


def test_a_skill_whose_steps_start_like_a_refusal_is_a_good_read(home, fake_model, fake_claude):
    from june_server.models import ToolLine

    state = june(home)
    for name, steps in (("gpu-check", "Say which models the GPU box has loaded."), ("service-check", "Say which services are running.")):
        state.skills.save(name=name, description=f"When they say {name.replace('-', ' ')}", instructions=steps)
    watch = hustle.Watch(state, state.local_brain, "check things")
    for name, steps in (("gpu-check", "Say which models the GPU box has loaded."), ("service-check", "Say which services are running.")):
        said = watch.saw(tool_call("read_skill", {"name": name}), steps, ToolLine(summary=f"followed {name}"))
        assert said == steps
    assert not watch.failures and watch.helper is None
    missing = watch.saw(tool_call("read_skill", {"name": "nope"}), "No skill by that name. You have: gpu-check.")
    assert watch.failures["read_skill"] == 1 and missing.startswith("No skill")


def test_a_card_opened_by_a_read_keeps_the_turn_at_home(home, fake_model, fake_claude):
    cloud(home, "allowed")
    june(home).gate.sentinel.set_verdict("command.safe", "ask")  # the owner wants an OK even for reads
    fake_model.replies += [{"tool_calls": [tool_call("run_command", {"command": "git branch", "why": "list them"}, "call_g")]}, BROKEN, BROKEN]
    reply = done(send(home, text="which branches are there?", agent="auto"))
    assert reply["where"] == "local" and fake_claude.calls == []
    assert len(reply["proposals"]) == 1  # one card, not a second one from Claude


def test_what_i_can_do_says_when_the_log_cannot_be_written(home):
    state = june(home)
    sentinel = state.gate.sentinel
    sentinel.check_now("file.write", "a.txt")  # the log has a line
    sentinel.audit_path.chmod(0o400)
    try:
        sentinel.check_now("file.write", "b.txt")  # the refused write is what shows it
        text = capabilities.summary(state, {"brain": state.local_brain}, [])
        assert "- stopped: June can't write her log, so she does nothing but read until it is fixed" in text
    finally:
        sentinel.audit_path.chmod(0o600)

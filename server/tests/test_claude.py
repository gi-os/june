"""June on Claude through the API, against a small fake Anthropic server that streams server-sent events.

Two ways to run: Claude as June's whole brain (``[brain] provider = "claude"``), and Claude as the cloud
agent next to a model at home. The model at home is the fake OpenAI-compatible server the other tests use.
"""

import asyncio
import dataclasses
import json
import logging
import os
import stat
import types

import pytest

import contract
from fake_anthropic import KEY, fake_claude, tool_call  # noqa: F401 (fixture)
from helpers import empty, fails, live, ok, until
from june_server import clock
from june_server.brain import TOOLS, ModelError, shielded
from june_server.claude import ClaudeBrain, fits, replay_blocks, request_options, to_claude, to_claude_tools
from june_server.config import BrainSettings, ClaudeSettings, GpuSettings, KeyFileError, claude_key, load_settings
from june_server.memory.pagefile import Source as PageSource
from june_server.models import iso
from test_call import until_said
from test_chat import send
from test_checkins import look, when  # noqa: F401 (fixture)
from test_desk_real import events as task_events, new_task, status as task_status
from test_images import picture, upload
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings, send_items, start, local  # noqa: F401 (fixtures)

PRIVATE = "Maya texted that she is moving to Lisbon"
EMAIL_ONLY = "Dan wrote about the lease"


def run(coroutine):
    return asyncio.run(coroutine)


def collect(brain, messages, tools=None, **options):
    async def go():
        return [item async for item in brain.turn(messages, tools, **options)]

    return run(go())


@pytest.fixture
def claude_settings(real_settings):
    """A real home server with no model at home: Claude is June's whole brain."""
    return dataclasses.replace(real_settings, brain=BrainSettings(provider="claude"))


@pytest.fixture
def on_claude(claude_settings, fake_claude, frozen):
    client = start(claude_settings)
    yield client
    client.__exit__(None, None, None)


@pytest.fixture
def both(real_settings, fake_model, fake_claude, frozen):
    """A model at home, and a Claude key: the cloud agents are ready."""
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model", fast_model="test-fast"))
    client = start(settings)
    yield client
    client.__exit__(None, None, None)


def june(client):
    return client.app.state.june


def add_page(client, title, facts, kind="person"):
    """A page in your wiki. ``facts`` is a list of ``(text, source kind or None)``."""
    mine = june(client).mine
    page = mine.store.create(kind, title)
    for number, (text, source_kind) in enumerate(facts):
        source = PageSource(kind=source_kind, id=f"src_{title.lower()}_{number}", title=text[:40]) if source_kind else None
        if source:
            mine.index.remember_source(source.id, source.kind, source.title, iso(clock.now()))
        mine.store.add_fact(page.id, text, source=source, by="june" if source else "you")  # typed by you: no source
    mine.index.rebuild(mine.store.pages(), mine.store.head())


def sent_key(call):
    """The key a request carried (the SDK puts it in a header; which one is its business)."""
    return call.headers.get("x-api-key") or call.headers["authorization"].removeprefix("Bearer ")


# --- a chat turn ---------------------------------------------------------------------


def test_a_chat_turn_with_a_tool_call_on_claude(on_claude, fake_claude):
    fake_claude.replies += [tool_call("search_memory", query="mac mini"), "it's the wifi again, looks like."]
    events = send(on_claude, text="what's up with the mac mini")  # no agent: this server's brain
    names = [name for name, _ in events]
    assert names[-1] == "done" and "tool" in names
    assert [data["summary"] for name, data in events if name == "tool"] == ["looked up mac mini"]
    done = events[-1][1]
    assert (done["where"], done["model"], done["tools"]) == ("cloud", "claude-opus-5-5", [{"summary": "looked up mac mini"}])
    assert done["text"].startswith("it's the wifi again")
    assert "".join(data["text"] for name, data in events if name == "delta").startswith("one sec.")

    first, second = fake_claude.calls
    assert first.path == "/v1/messages" and sent_key(first) == KEY
    body = first.body
    assert (body["model"], body["stream"]) == ("claude-opus-5-5", True)
    assert body["thinking"] == {"type": "adaptive"} and body["output_config"] == {"effort": "medium"}
    assert "temperature" not in body  # Claude 5 models refuse it
    assert {tool["name"] for tool in body["tools"]} >= {"search_memory", "remember", "run_command", "browser_open"}
    assert all(set(tool) == {"name", "description", "input_schema"} for tool in body["tools"])  # no OpenAI shape left
    assert "eager_input_streaming" not in body["tools"][0]  # not the official address, which is the only one that gets it
    assert "I'm June" in system_text(body) and body["messages"][-1]["content"][-1]["text"] == "what's up with the mac mini"
    # The tool round: Claude's own turn comes back as it was (thinking included), then the result, matched by id.
    *_, asked, answer = second.body["messages"]
    assert [block["type"] for block in asked["content"]] == ["thinking", "text", "tool_use"]
    assert asked["content"][0] == {"type": "thinking", "thinking": "they want that looked up.", "signature": "sig_test_123"}
    assert asked["content"][2] == {"type": "tool_use", "id": "toolu_1", "name": "search_memory", "input": {"query": "mac mini"}}
    assert answer == {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "Nothing about that."}]}
    # Kept in the history with where and model.
    history = on_claude.get("/v1/chat/messages").json()
    assert (history[-1]["where"], history[-1]["model"]) == ("cloud", "claude-opus-5-5")


def test_claude_is_not_sent_a_tool_input_that_didnt_arrive_whole(on_claude, fake_claude):
    # Cut off at max_tokens in the middle of a tool call: it never runs, and chat says why.
    fake_claude.replies.append({"tools": [{"id": "toolu_1", "name": "write_file", "input": {"path": "x.txt", "content": "hello"}}], "stop": "max_tokens"})
    events = send(on_claude, text="write me a file")
    assert events == [("error", {"code": "unavailable", "message": "Claude ran out of room in the middle of a tool call."})]
    assert not (june(on_claude).commands.workspace / "x.txt").exists()


def test_a_tool_input_that_doesnt_fit_its_schema_isnt_run(on_claude, fake_claude):
    fake_claude.replies += [
        {"tools": [{"id": "toolu_1", "name": "write_file", "input": {"path": 5}}]},  # a number, and no content
        "hm, that didn't work. try again?",
    ]
    events = send(on_claude, text="write me a file")
    assert events[-1][0] == "done"
    result = fake_claude.calls[1].body["messages"][-1]["content"][0]
    assert result["content"].startswith("Those arguments didn't fit write_file.")
    assert not list(june(on_claude).commands.workspace.glob("*"))


def test_a_refusal_is_said_plainly(on_claude, fake_claude):
    fake_claude.replies.append({"stop": "refusal"})
    events = send(on_claude, text="hey")
    assert events == [("error", {"code": "unavailable", "message": "Claude declined to answer that."})]


def test_a_wrong_key_is_said_without_the_key(on_claude, fake_claude, caplog):
    caplog.set_level(logging.DEBUG)
    fake_claude.replies.append({"status": 401})
    response = on_claude.post("/v1/chat/messages", json={"text": "hey"})
    assert "Claude didn't accept the API key." in response.text
    assert KEY not in response.text and KEY not in caplog.text


def test_tools_stream_their_input_and_a_refusal_has_a_fallback(fake_claude):
    brain = ClaudeBrain(KEY, "claude-opus-5-5", base_url=fake_claude.url, eager_tools=True, fallbacks=True)
    collect(brain, [{"role": "user", "content": "hi"}], TOOLS)
    call = fake_claude.calls[0]
    assert call.path.startswith("/v1/messages")
    assert all(tool["eager_input_streaming"] is True for tool in call.body["tools"])
    assert call.body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in call.headers["anthropic-beta"]
    assert call.body["cache_control"] == {"type": "ephemeral"}


def test_only_the_official_address_gets_the_newer_fields(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    official = ClaudeBrain(KEY, "claude-opus-5-5")
    assert (official.eager_tools, official.fallbacks) == (True, True)
    elsewhere = ClaudeBrain(KEY, "claude-opus-5-5", base_url="http://127.0.0.1:9")
    assert (elsewhere.eager_tools, elsewhere.fallbacks) == (False, False)


def test_the_key_is_not_in_what_the_brain_prints():
    brain = ClaudeBrain(KEY, "claude-opus-5-5")
    assert KEY not in repr(brain) and KEY not in str(brain)


# --- what Claude is sent: messages, tools, settings ------------------------------------------------


def test_junes_messages_become_claude_messages():
    system, turns = to_claude(
        [
            {"role": "system", "content": "I'm June."},
            {"role": "assistant", "content": "an old reply that starts the history"},
            {"role": "user", "content": "check the disk"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "run_command", "arguments": '{"command": "df"}'}},
                {"id": "t2", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "t1", "content": "exit 0"},
            {"role": "tool", "tool_call_id": "t2", "content": ""},
            {"role": "assistant", "content": "   "},
        ]
    )
    assert system == "I'm June."
    # A short note stands in for the user turn the opening reply needs; the empty reply is gone.
    assert [turn["role"] for turn in turns] == ["user", "assistant", "user", "assistant", "user"]
    assert turns[1]["content"] == [{"type": "text", "text": "an old reply that starts the history"}]
    assert turns[3]["content"] == [
        {"type": "tool_use", "id": "t1", "name": "run_command", "input": {"command": "df"}},
        {"type": "tool_use", "id": "t2", "name": "list_files", "input": {}},
    ]
    assert turns[4]["content"] == [  # one turn for the round, results in the order asked
        {"type": "tool_result", "tool_use_id": "t1", "content": "exit 0"},
        {"type": "tool_result", "tool_use_id": "t2", "content": "(no output)"},
    ]


def test_a_picked_image_goes_before_the_words():
    data = "data:image/jpeg;base64,AAAA"
    _, turns = to_claude([{"role": "user", "content": [{"type": "text", "text": "what is this"}, {"type": "image_url", "image_url": {"url": data}}]}])
    assert turns[0]["content"] == [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}},
        {"type": "text", "text": "what is this"},
    ]
    # An address that isn't an image data address is left out, never fetched.
    _, none = to_claude([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}])
    assert none == []


def test_every_tool_converts_with_its_schema():
    converted = to_claude_tools(TOOLS, eager=True)
    assert [tool["name"] for tool in converted] == [tool["function"]["name"] for tool in TOOLS]
    assert all(tool["eager_input_streaming"] and tool["input_schema"]["type"] == "object" for tool in converted)
    assert next(t for t in converted if t["name"] == "remember")["input_schema"]["required"] == ["about", "fact"]


@pytest.mark.parametrize(
    "value, fine",
    [
        ({"about": "Sam", "fact": "likes tea"}, True),
        ({"about": "Sam", "fact": "likes tea", "kind": "person"}, True),
        ({"about": "Sam"}, False),  # a required field is missing
        ({"about": 5, "fact": "x"}, False),  # the wrong type
        ({"about": "Sam", "fact": "x", "kind": "robot"}, False),  # not in the enum
        ("not an object", False),
        ({"about": True, "fact": "x"}, False),
    ],
)
def test_a_tool_input_is_checked_against_its_schema(value, fine):
    schema = next(t["function"]["parameters"] for t in TOOLS if t["function"]["name"] == "remember")
    assert fits(schema, value) is fine
    assert fits({"type": "object", "properties": {"n": {"type": "integer"}}}, {"n": True}) is False  # true isn't a number


def test_the_settings_each_model_takes():
    assert request_options("claude-opus-5-5", True, "medium") == {"thinking": {"type": "adaptive"}, "output_config": {"effort": "medium"}}
    # Opus and Fable always think: quiet means low effort, never "disabled" (which they refuse).
    assert request_options("claude-fable-5-2", False, "high")["output_config"] == {"effort": "low"}
    assert request_options("claude-fable-5-2", False, "high")["thinking"] == {"type": "adaptive"}
    assert request_options("claude-haiku-5-5", False, "low")["thinking"] == {"type": "disabled"}
    assert request_options("claude-sonnet-5-5", False, "low")["thinking"] == {"type": "between_tools"}
    assert request_options("claude-something-else", True, "high") == {}


def test_thinking_gets_room_in_max_tokens(fake_claude):
    collect(ClaudeBrain(KEY, "claude-opus-5-5", base_url=fake_claude.url), [{"role": "user", "content": "hi"}], max_tokens=1500)
    collect(ClaudeBrain(KEY, "claude-haiku-5-5", think=False, base_url=fake_claude.url), [{"role": "user", "content": "hi"}], max_tokens=400)
    assert [call.body["max_tokens"] for call in fake_claude.calls] == [9500, 400]


def test_a_reply_after_a_fallback_leaves_out_what_the_declined_model_thought():
    def block(kind, **fields):
        dumped = {"type": kind, **fields}
        return types.SimpleNamespace(type=kind, model_dump=lambda **_: dumped, **fields)

    content = [
        block("thinking", thinking="", signature="a"),
        block("text", text="Let me"),
        block("tool_use", id="t0", name="read_file", input={}),
        block("fallback", **{"from": {"model": "x"}, "to": {"model": "y"}}),
        block("thinking", thinking="", signature="b"),
        block("tool_use", id="t1", name="read_file", input={"path": "a"}),
    ]
    kinds = [b["type"] for b in replay_blocks(content)]
    assert kinds == ["text", "fallback", "thinking", "tool_use"]


# --- the server on Claude -----------------------------------------------------------------


def test_status_says_where_the_brain_is(on_claude, both):
    claude = ok(on_claude.get("/v1/status"), contract.STATUS)
    assert claude["brain"] == {"where": "cloud", "model": "claude-opus-5-5"}
    assert {(m["id"], m["where"]) for m in claude["models"]} == {("claude-opus-5-5", "cloud"), ("claude-fable-5-2", "cloud"), ("claude-haiku-5-5", "cloud")}
    assert all(m["ready"] for m in claude["models"])
    home = ok(both.get("/v1/status"), contract.STATUS)
    assert home["brain"] == {"where": "local", "model": "test-model"}


def test_privacy_on_a_claude_server(on_claude):
    assert ok(on_claude.get("/v1/settings/privacy"), contract.PRIVACY)["cloud"] == "allowed"
    refused = fails(on_claude.patch("/v1/settings/privacy", json={"cloud": "never", "never_send": ["mail"]}), 409, "conflict")
    assert refused["error"]["message"] == "June runs on Claude on this server"
    after = on_claude.get("/v1/settings/privacy").json()
    assert after["cloud"] == "allowed" and "mail" not in after["never_send"]  # nothing of that patch applied
    changed = ok(on_claude.patch("/v1/settings/privacy", json={"never_send": ["mail", "money"]}), contract.PRIVACY)
    assert changed["never_send"] == ["mail", "money"]
    assert ok(on_claude.patch("/v1/settings/privacy", json={"cloud": "ask"}), contract.PRIVACY)["cloud"] == "allowed"


def test_every_message_goes_to_claude_without_a_question(on_claude, fake_claude):
    for agent in ("auto", "claude"):
        fake_claude.replies.append("ok, on it")
        events = send(on_claude, text="search the web for a bread recipe", agent=agent)
        assert "consent" not in [name for name, _ in events] and events[-1][1]["where"] == "cloud"


def test_there_is_no_model_at_home_to_ask_for(on_claude):
    assert send(on_claude, text="hey", agent="local") == [("error", {"code": "unavailable", "message": "June has no model at home on this server."})]


def test_the_desk_says_which_agents_are_ready(on_claude, both):
    agents = {a["id"]: a["ready"] for a in ok(on_claude.get("/v1/agents"), [contract.AGENT])}
    assert agents == {"local": False, "local_fast": False, "claude": True, "claude_hard": True}
    agents = {a["id"]: a["ready"] for a in both.get("/v1/agents").json()}
    assert agents == {"local": True, "local_fast": True, "claude": True, "claude_hard": True}  # a model at home, and a key


def test_a_desk_task_on_claude(on_claude, fake_claude):
    fake_claude.replies += [tool_call("search_memory", query="disk"), "checked. 22 GB free, nothing to do"]
    task = new_task(on_claude, agent="claude")
    until(lambda: task_status(on_claude, task["id"]) == "done")
    names = [name for name, _ in task_events(on_claude, task["id"])]
    assert names == ["status", "step", "message", "status"]
    message = task_events(on_claude, task["id"])[2][1]
    assert (message["where"], message["model"], message["text"]) == ("cloud", "claude-opus-5-5", "checked. 22 GB free, nothing to do")
    assert message["tools"] == [{"summary": "looked up disk"}]
    assert "## This is a Desk task" in system_text(fake_claude.calls[0].body)
    # The hard agent is Fable, thinking at high effort.
    fake_claude.replies.append("done")
    hard = new_task(on_claude, agent="claude_hard")
    until(lambda: task_status(on_claude, hard["id"]) == "done")
    assert (fake_claude.calls[-1].body["model"], fake_claude.calls[-1].body["output_config"]) == ("claude-fable-5-2", {"effort": "high"})


def test_a_task_on_a_missing_agent_is_refused_while_the_key_is_missing(real_settings, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    client = start(dataclasses.replace(real_settings, brain=BrainSettings(provider="claude")))
    try:
        assert {a["ready"] for a in client.get("/v1/agents").json()} == {False}
        assert client.post("/v1/tasks", json={"title": "x", "agent_id": "claude", "prompt": "x"}).status_code == 409
        assert send(client, text="hey") == [("error", {"code": "unavailable", "message": "June has no Claude key yet."})]
    finally:
        client.__exit__(None, None, None)


def test_a_call_on_claude_uses_the_fast_model(on_claude, fake_claude):
    fake_claude.replies.append("it's at 71 percent, done around two.")
    with on_claude.websocket_connect("/v1/call") as socket:
        socket.receive_json()
        socket.send_json({"type": "say", "id": "t1", "text": "is training done"})
        got = until_said(socket)
    assert "".join(m["text"] for m in got if m["type"] == "words") == "it's at 71 percent, done around two."
    body = fake_claude.calls[-1].body
    assert body["model"] == "claude-haiku-5-5" and body["thinking"] == {"type": "disabled"} and body["output_config"] == {"effort": "low"}
    assert "tools" not in body and "## This is a voice call" in system_text(body)
    assert all(c.body.get("max_tokens") != 1 for c in fake_claude.calls)  # no warm-up: on Claude it's a paid call for nothing
    history = on_claude.get("/v1/chat/messages").json()
    assert (history[-1]["where"], history[-1]["model"]) == ("cloud", "claude-haiku-5-5")


def test_a_check_in_on_claude_uses_the_fast_model(on_claude, fake_claude, when):
    fake_claude.replies.append("heads up: the dentist is at 3.")
    send_items(on_claude, "calendar", {"id": "e1", "kind": "event", "at": local(15), "title": "Dentist"})
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["messages"]})  # the calendar may go
    assert look(on_claude) == "posted"
    call = fake_claude.calls[-1]
    assert call.body["model"] == "claude-haiku-5-5"
    asked = call.body["messages"][-1]["content"][0]["text"]
    assert "Dentist" in asked
    message = on_claude.get("/v1/chat/messages").json()[-1]
    assert (message["where"], message["model"]) == ("cloud", "claude-haiku-5-5")


# --- what never goes to Claude -----------------------------------------------------------------


def test_never_send_stays_out_of_what_claude_reads(on_claude, fake_claude):
    add_page(on_claude, "Maya", [("Maya likes green tea", None), (PRIVATE, "message")])
    add_page(on_claude, "Dan", [(EMAIL_ONLY, "mail")])
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["messages", "mail"]})
    fake_claude.replies += [tool_call("search_memory", query="Maya"), "she likes green tea. the rest I can't see"]
    events = send(on_claude, text="what do you know about Maya and Dan")
    # What June recalled for the prompt is what the app is told she used.
    assert [data["title"] for name, data in events if name == "memory"] == ["Maya"]
    first, second = fake_claude.calls
    prompt = json.dumps(first.body)
    assert "Maya likes green tea" in prompt
    assert "Lisbon" not in prompt and "lease" not in prompt and "### Dan" not in prompt
    assert "## What you can't see" in system_text(first.body) and "mail, messages" in system_text(first.body)
    # The lookup Claude asked for leaves them out too.
    result = second.body["messages"][-1]["content"][0]["content"]
    assert "green tea" in result and "Lisbon" not in result and "lease" not in result
    assert "Lisbon" not in json.dumps(second.body) and "lease" not in json.dumps(second.body)


def test_the_message_you_typed_says_what_june_cant_see(on_claude, fake_claude):
    send(on_claude, text="what is in my messages from Maya")
    assert "This message is about messages, so say that." in system_text(fake_claude.calls[0].body)


def test_what_the_model_at_home_said_stays_home(on_claude, fake_claude):
    june(on_claude).messages.extend(
        [
            _message(on_claude, "you", "what did Maya text me", "msg_a1"),
            _message(on_claude, "june", "Maya says she's moving to Lisbon", "msg_a2", where="local"),
            _message(on_claude, "you", "and my reminders", "msg_a3"),
            _message(on_claude, "june", "two of them are due", "msg_a4", where="cloud"),
        ]
    )
    fake_claude.replies.append("ok")
    send(on_claude, text="thanks")
    shown = json.dumps(fake_claude.calls[0].body["messages"])
    assert "Lisbon" not in shown and "what did Maya text me" not in shown
    assert "and my reminders" in shown and "two of them are due" in shown


def _message(client, role, text, message_id, where=None):
    from june_server.models import Message

    return Message(id=message_id, role=role, text=text, created_at=clock.now(), where=where, memory=[], tools=[], skills=[], model="")


def test_a_check_in_leaves_out_what_stays_home(on_claude, fake_claude, when):
    fake_claude.replies.append("NOTHING")
    send_items(on_claude, "calendar", {"id": "e1", "kind": "event", "at": local(15), "title": "Dentist"})
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["calendar", "reminders"]})
    assert look(on_claude) == "nothing"
    asked = fake_claude.calls[-1].body["messages"][-1]["content"][0]["text"]
    assert "Dentist" not in asked and "calendar" not in asked.split("Kept at home")[0]
    assert "Kept at home, so you can't see it: calendar, recordings, reminders." in asked  # said once, never "nothing on"


def test_the_line_for_a_day_leaves_out_what_stays_home(on_claude, fake_claude):
    send_items(on_claude, "calendar", {"id": "e1", "kind": "event", "at": local(15), "title": "Dentist"})
    send_items(on_claude, "photos", {"id": "p1", "kind": "photo", "at": local(10), "data": {"lat": 40.7, "lon": -74.0}, "place": "Prospect Park"})
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["calendar"]})
    fake_claude.replies.append("A walk in the park.")
    on_claude.get("/v1/days/2026-12-01")
    asked = fake_claude.calls[-1].body["messages"][-1]["content"][0]["text"]
    assert "Prospect Park" in asked and "Dentist" not in asked


def test_what_a_wiki_page_may_show(real_settings):
    from june_server.memory.pagefile import Fact, Page
    import datetime as dt

    def fact(text, kind):
        source = PageSource(kind=kind, id="src_x", title="t") if kind else None
        return Fact(id=f"fact_{abs(hash(text))}", date=dt.date(2026, 12, 1), text=text, source=source)

    def page(title, *facts):
        return Page(id=f"pg_{title}", kind="person", title=title, created=dt.date(2026, 12, 1), updated=dt.datetime(2026, 12, 1), summary="A summary.", facts=list(facts))

    whole = page("Whole", fact("a", None), fact("b", "chat"))
    part = page("Part", fact("a", None), fact("b", "message"))
    gone = page("Gone", fact("a", "mail"), fact("b", "meeting"))
    kept = shielded([whole, part, gone], {"messages", "mail", "recordings"})
    assert [p.title for p in kept] == ["Whole", "Part"]
    assert kept[0] is whole  # nothing lost, nothing changed
    assert [f.text for f in kept[1].facts] == ["a"] and kept[1].summary == ""  # a summary may be made of what was dropped
    assert shielded([part], set()) == [part]


def test_a_picked_image_goes_to_claude_only_when_it_is_picked(on_claude, fake_claude):
    uploaded = upload(on_claude, picture("PNG", size=(40, 30)), "image/png").json()
    fake_claude.replies += ["a small picture", "ok"]
    send(on_claude, text="what is this", images=[uploaded["id"]])
    send(on_claude, text="and now?")
    first, second = fake_claude.calls
    assert [block["type"] for block in first.body["messages"][-1]["content"]] == ["image", "text"]
    assert first.body["messages"][-1]["content"][0]["source"]["media_type"] == "image/png"
    assert "image" not in json.dumps(second.body["messages"]).replace("image_", "")  # not sent again with the next message


# --- the key ----------------------------------------------------------------------------


def private(path, key=KEY, mode=0o600):
    path.write_text(key + "\n")
    path.chmod(mode)
    return path


def test_the_key_comes_from_the_file_if_one_is_named(real_settings, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-environment-0000")
    assert claude_key(real_settings) == "from-the-environment-0000"
    named = private(tmp_path / "key.txt")
    settings = dataclasses.replace(real_settings, claude=ClaudeSettings(api_key_file=str(named)))
    assert claude_key(settings) == KEY
    # A relative path is under the data folder.
    private(settings.server.data_dir.mkdir(parents=True, exist_ok=True) or settings.server.data_dir / "claude.key", "from-the-data-folder-0000")
    relative = dataclasses.replace(real_settings, claude=ClaudeSettings(api_key_file="claude.key"))
    assert claude_key(relative) == "from-the-data-folder-0000"
    nothing = dataclasses.replace(real_settings, claude=ClaudeSettings(api_key_env="JUNE_TEST_NO_SUCH_VARIABLE"))
    assert claude_key(nothing) is None


@pytest.mark.skipif(os.name != "posix", reason="file permissions")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666])
def test_a_key_file_others_can_read_is_refused(real_settings, tmp_path, mode):
    named = private(tmp_path / "key.txt", mode=mode)
    settings = dataclasses.replace(real_settings, claude=ClaudeSettings(api_key_file=str(named)))
    with pytest.raises(KeyFileError) as refused:
        claude_key(settings)
    assert str(refused.value) == "The Claude key file key.txt can be read by other people. Run chmod 600 on it."
    assert KEY not in str(refused.value) and str(tmp_path) not in str(refused.value)


def test_a_key_file_that_isnt_only_a_key_is_refused(real_settings, tmp_path):
    for text in ("", "two words", "key\nand more"):
        named = tmp_path / "key.txt"
        named.write_text(text)
        named.chmod(0o600)
        with pytest.raises(KeyFileError) as refused:
            claude_key(dataclasses.replace(real_settings, claude=ClaudeSettings(api_key_file=str(named))))
        assert "should hold only the key" in str(refused.value) and "two words" not in str(refused.value)
    with pytest.raises(KeyFileError, match="can't be read"):
        claude_key(dataclasses.replace(real_settings, claude=ClaudeSettings(api_key_file=str(tmp_path / "missing.txt"))))


@pytest.mark.skipif(os.name != "posix", reason="file permissions")
def test_a_server_with_a_key_file_others_can_read_says_so_and_never_uses_it(real_settings, fake_claude, frozen, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    named = private(tmp_path / "key.txt", mode=0o644)
    settings = dataclasses.replace(real_settings, brain=BrainSettings(provider="claude"), claude=ClaudeSettings(api_key_file=str(named)))
    client = start(settings)
    try:
        agents = client.get("/v1/agents")
        assert {a["ready"] for a in agents.json()} == {False}
        answer = send(client, text="hey")
        assert answer == [("error", {"code": "unavailable", "message": "The Claude key file key.txt can be read by other people. Run chmod 600 on it."})]
        assert fake_claude.calls == []  # nothing was sent anywhere
        status = client.get("/v1/status")
        assert all(not m["ready"] for m in status.json()["models"])
        # Fixed without a restart.
        named.chmod(0o600)
        fake_claude.replies.append("hi")
        assert send(client, text="hey")[-1][0] == "done" and sent_key(fake_claude.calls[-1]) == KEY
        assert {a["ready"] for a in client.get("/v1/agents").json()} == {False, True}
    finally:
        client.__exit__(None, None, None)
    assert KEY not in caplog.text


def test_the_key_is_in_no_response_and_no_log(on_claude, fake_claude, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    seen = []
    fake_claude.replies += [tool_call("search_memory", query="x"), "fine", {"status": 500}, {"status": 500}, {"status": 500}]
    seen.append(on_claude.post("/v1/chat/messages", json={"text": "hey"}).text)
    seen.append(on_claude.post("/v1/chat/messages", json={"text": "again"}).text)  # the server is down for this one
    for path in ("/v1/status", "/v1/agents", "/v1/settings/privacy", "/v1/chat/messages", "/v1/tasks"):
        seen.append(on_claude.get(path).text)
    everything = "\n".join(seen) + caplog.text
    assert KEY not in everything
    assert "sk-ant" not in everything


# --- the model at home is unchanged -----------------------------------------------------


def test_with_a_model_at_home_and_no_key_nothing_changes(real_settings, fake_model, frozen, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model", fast_model="test-fast"))
    client = start(settings)
    try:
        agents = {a["id"]: a["ready"] for a in client.get("/v1/agents").json()}
        assert agents == {"local": True, "local_fast": True, "claude": False, "claude_hard": False}
        assert ok(client.get("/v1/status"), contract.STATUS)["brain"] == {"where": "local", "model": "test-model"}
        assert ok(client.get("/v1/settings/privacy"), contract.PRIVACY)["cloud"] == "ask"
        assert send(client, text="hey", agent="claude") == [("error", {"code": "unavailable", "message": "The cloud agent isn't set up yet."})]
        assert client.patch("/v1/settings/privacy", json={"cloud": "never"}).status_code == 200  # fine at home
        events = send(client, text="hey")  # no agent: the model at home, as before
        assert (events[-1][1]["where"], events[-1][1]["model"]) == ("local", "test-model")
    finally:
        client.__exit__(None, None, None)


def test_the_model_at_home_still_sees_what_stays_home(both, fake_model, fake_claude):
    add_page(both, "Maya", [("Maya likes green tea", None), (PRIVATE, "message")])
    events = send(both, text="what do you know about Maya")
    assert events[-1][1]["where"] == "local"
    assert "Lisbon" in fake_model.calls[-1]["messages"][0]["content"]  # it's home, so nothing is kept from it
    assert fake_claude.calls == []


def test_the_claude_agent_beside_a_model_at_home(both, fake_model, fake_claude):
    add_page(both, "Maya", [("Maya likes green tea", None), (PRIVATE, "message")])
    fake_claude.replies.append("she likes green tea")
    events = send(both, text="what do you know about Maya", agent="claude")  # you picked it: no question
    assert "consent" not in [name for name, _ in events]
    assert (events[-1][1]["where"], events[-1][1]["model"]) == ("cloud", "claude-opus-5-5")
    assert fake_model.calls == [] and "Lisbon" not in json.dumps(fake_claude.calls[0].body)
    # And the model at home never reads what Claude said.
    fake_model.replies.append("ok")
    send(both, text="and now", agent="local")
    sent = json.dumps(fake_model.calls[-1]["messages"])
    assert "she likes green tea" in sent  # at home it may read everything


def test_a_desk_task_on_the_claude_agent_beside_a_model_at_home(both, fake_model, fake_claude):
    fake_claude.replies.append("all done")
    task = new_task(both, agent="claude")
    until(lambda: task_status(both, task["id"]) == "done")
    message = task_events(both, task["id"])[-2][1]
    assert (message["where"], message["model"]) == ("cloud", "claude-opus-5-5") and fake_model.calls == []
    fake_model.replies.append("done at home")
    home = new_task(both, agent="local")
    until(lambda: task_status(both, home["id"]) == "done")
    assert task_events(both, home["id"])[-2][1]["where"] == "local" and len(fake_claude.calls) == 1


def test_auto_asks_before_it_goes_to_claude(both, fake_model, fake_claude):
    fake_claude.replies.append("here's a recipe")
    events = []
    with both.stream("POST", "/v1/chat/messages", json={"text": "search the web for a bread recipe", "agent": "auto"}) as response:
        for name, data in live(response, contract.CHAT_EVENTS):
            events.append((name, data))
            if name == "consent":
                empty(both.post(f"/v1/consents/{data['id']}", json={"allow": True, "remember": False}))
    assert [name for name, _ in events][0] == "consent" and events[-1][1]["where"] == "cloud"
    assert len(fake_claude.calls) == 1 and fake_model.calls == []


def test_config_reads_the_brain_and_the_claude_fields(tmp_path):
    path = tmp_path / "june.local.toml"
    path.write_text(
        '[brain]\nprovider = "claude"\n[claude]\napi_key_file = "claude.key"\nfast_model = "claude-sonnet-5-5"\n'
    )
    settings = load_settings(path)
    assert settings.brain.provider == "claude" and settings.claude.api_key_file == "claude.key"
    assert (settings.claude.default_model, settings.claude.hard_model, settings.claude.fast_model) == ("claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5")
    path.write_text('[brain]\nprovider = "gpt"\n')
    with pytest.raises(ValueError, match='provider is "local" or "claude"'):
        load_settings(path)
    path.write_text("")
    defaults = load_settings(path)
    assert (defaults.brain.provider, defaults.claude.api_key_file, defaults.claude.fast_model) == ("local", "", "claude-haiku-5-5")


@pytest.mark.skipif(os.name != "posix", reason="file permissions")
def test_check_says_whether_june_has_a_key_she_can_use(tmp_path, monkeypatch, capsys):
    from june_server.cli import main

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config = tmp_path / "june.local.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n[brain]\nprovider = "claude"\n[claude]\napi_key_file = "{tmp_path / "key.txt"}"\n')
    named = private(tmp_path / "key.txt", mode=0o644)
    with pytest.raises(SystemExit):
        main(["check", "--config", str(config)])
    said = capsys.readouterr().out
    assert "!!  Brain" in said and "chmod 600" in said and KEY not in said
    named.chmod(0o600)
    main(["check", "--config", str(config)])
    said = capsys.readouterr().out
    assert "ok  Brain" in said and "June runs on Claude" in said and KEY not in said


# --- found in review: what else must stay home ---------------------------------------------------


def test_ask_june_on_a_claude_server_leaves_out_what_stays_home(on_claude, fake_claude):
    from test_mcp import pair, said

    add_page(on_claude, "Maya", [("Maya likes green tea", None), (PRIVATE, "message")])
    token = pair(on_claude)
    fake_claude.replies.append("She likes green tea.")
    said(on_claude, token, "ask_june", question="What do you know about Maya?")
    prompt = json.dumps(fake_claude.calls[-1].body)
    assert "green tea" in prompt and "Lisbon" not in prompt and "## What you can't see" in prompt


def test_contacts_and_visits_stay_home_when_they_are_blocked(on_claude, fake_claude):
    send_items(on_claude, "contacts", {"id": "c1", "kind": "contact", "title": "Robin Vale", "data": {"birthday": "12-03", "organization": "Acme Tools"}})
    send_items(on_claude, "location", {"id": "v1", "kind": "visit", "at": local(8, 30), "place": "Corner Cafe, Brooklyn", "data": {"lat": 1, "lon": 1}})
    add_page(on_claude, "Notes about Corner Cafe", [("Corner Cafe has good bread", None)], kind="place")
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["contacts", "location"]})
    fake_claude.replies += ["ok", "ok"]
    send(on_claude, text="what do you know about Robin Vale and the Corner Cafe")
    prompt = json.dumps(fake_claude.calls[-1].body)
    assert "Acme Tools" not in prompt and "Birthday 12-03" not in prompt  # a page that was only a contact
    assert "Visited" not in prompt and "good bread" in prompt  # the visit is left out, the rest of the page isn't
    # Allowed again, and they're there.
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["messages"]})
    send(on_claude, text="what do you know about Robin Vale and the Corner Cafe")
    prompt = json.dumps(fake_claude.calls[-1].body)
    assert "Acme Tools" in prompt and "Visited" in prompt


def test_a_check_in_or_a_note_never_makes_the_message_before_it_claudes_to_read(on_claude, fake_claude):
    june(on_claude).messages.extend(
        [
            _message(on_claude, "you", "an earlier question", "msg_b0"),
            _message(on_claude, "june", "an earlier answer", "msg_b0a", where="cloud"),
            _message(on_claude, "you", "private thing I told the model at home", "msg_b1"),  # no answer yet
            _message(on_claude, "june", "something worth a look", "msg_checkin_abc", where="cloud"),
            _message(on_claude, "you", "private again", "msg_b2"),
            _message(on_claude, "june", "I need you in the browser", "msg_say_0007", where="cloud"),
        ]
    )
    fake_claude.replies.append("ok")
    send(on_claude, text="thanks")
    shown = json.dumps(fake_claude.calls[0].body["messages"])
    assert "private" not in shown and "an earlier answer" in shown
    assert "something worth a look" in shown and "I need you in the browser" in shown


def test_a_check_in_leaves_out_local_check_ins_and_local_tasks(on_claude, fake_claude, when):
    from june_server.checkins import Checkin

    on_claude_june = june(on_claude)
    local_said = _message(on_claude, "june", "your mother texted about the move", "msg_checkin_local", where="local")
    cloud_said = _message(on_claude, "june", "dentist at three", "msg_checkin_cloud", where="cloud")
    on_claude_june.messages.extend([local_said, cloud_said])
    now = clock.now()
    on_claude_june.checkins.entries += [
        Checkin(now, local_said.text, "card_checkin_1", local_said.id),
        Checkin(now, cloud_said.text, "card_checkin_2", cloud_said.id),
    ]
    old = types.SimpleNamespace(id="task_old", title="Sort my messages", agent_id="local", status="done", updated_at=now)
    new = types.SimpleNamespace(id="task_new", title="Find a bread recipe", agent_id="claude", status="done", updated_at=now)
    on_claude_june.tasks.all = lambda: [old, new]
    on_claude_june.tasks.get = lambda task_id: types.SimpleNamespace(events=[("message", {"text": f"the result of {task_id}"})])
    withheld = on_claude_june.withheld_for(on_claude_june.light_brain)
    desk_lines, _ = on_claude_june.checkins._desk_results(now, bool(withheld))
    asked = on_claude_june.checkins._context(now, desk_lines, withheld)
    assert "dentist at three" in asked and "Find a bread recipe" in asked and "the result of task_new" in asked
    assert "your mother" not in asked and "Sort my messages" not in asked


def test_check_ins_start_even_when_the_key_is_fixed_later(real_settings, fake_claude, frozen, tmp_path):
    named = private(tmp_path / "key.txt", mode=0o644)
    settings = dataclasses.replace(real_settings, brain=BrainSettings(provider="claude"), claude=ClaudeSettings(api_key_file=str(named)))
    client = start(settings)
    try:
        assert june(client).checkins._job is not None  # the loop is there; it waits for a key it can use
    finally:
        client.__exit__(None, None, None)


def test_with_the_cloud_turned_off_the_desk_offers_no_claude(both, fake_claude):
    assert both.patch("/v1/settings/privacy", json={"cloud": "never"}).status_code == 200
    agents = {a["id"]: a["ready"] for a in both.get("/v1/agents").json()}
    assert agents == {"local": True, "local_fast": True, "claude": False, "claude_hard": False}
    refused = both.post("/v1/tasks", json={"title": "x", "agent_id": "claude", "prompt": "x"})
    assert refused.status_code == 409 and fake_claude.calls == []
    both.patch("/v1/settings/privacy", json={"cloud": "ask"})
    assert {a["id"]: a["ready"] for a in both.get("/v1/agents").json()}["claude"] is True


def test_what_you_chose_to_keep_home_survives_a_restart(real_settings, fake_claude, frozen):
    for settings in (dataclasses.replace(real_settings, brain=BrainSettings(provider="claude")), real_settings):
        first = start(settings)
        try:
            first.patch("/v1/settings/privacy", json={"never_send": ["mail", "calendar", "money"]})
            if settings.brain.provider == "local":
                first.patch("/v1/settings/privacy", json={"cloud": "allowed"})
        finally:
            first.__exit__(None, None, None)
        again = start(settings)
        try:
            kept = again.get("/v1/settings/privacy").json()
            assert kept["never_send"] == ["mail", "calendar", "money"] and kept["cloud"] == "allowed"
        finally:
            again.__exit__(None, None, None)
    # A server that runs on Claude stays "allowed", whatever an older file said.
    path = real_settings.server.data_dir / "privacy.json"
    path.write_text(json.dumps({"cloud": "never", "never_send": ["mail"], "remembered": []}))
    third = start(dataclasses.replace(real_settings, brain=BrainSettings(provider="claude")))
    try:
        assert third.get("/v1/settings/privacy").json() == {"cloud": "allowed", "never_send": ["mail"], "remembered": []}
    finally:
        third.__exit__(None, None, None)


def test_a_picture_stays_home_when_photos_are(on_claude, fake_claude):
    uploaded = upload(on_claude, picture("PNG", size=(40, 30)), "image/png").json()
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["photos"]})
    fake_claude.replies.append("I can't see it")
    send(on_claude, text="what is this", images=[uploaded["id"]])
    body = fake_claude.calls[-1].body
    assert "image" not in json.dumps(body["messages"]).replace("image_", "")
    assert "This message is about photos, so say that." in system_text(body)


def test_auto_keeps_a_picture_home_when_photos_are_blocked():
    from june_server.privacy import PrivacyStore
    from june_server.models import PrivacyPatch

    store = PrivacyStore(1.0)
    store.patch(PrivacyPatch(cloud="allowed"))
    assert store.route("auto", "search the web for this plant", 1).where == "cloud"  # photos aren't blocked by default
    store.patch(PrivacyPatch(never_send=["photos"]))
    assert store.route("auto", "search the web for this plant", 1).where == "local"
    assert store.route("auto", "search the web for bread", 0).where == "cloud"


def test_a_summary_you_wrote_yourself_isnt_hidden_as_a_contact(real_settings, frozen):
    import datetime as dt

    from june_server.memory.pagefile import Fact, Page

    def page(summary_by, facts=()):
        return Page(id="pg_robin", kind="person", title="Robin", created=dt.date(2026, 12, 1), updated=dt.datetime(2026, 12, 1), summary="Robin likes tea.", summary_by=summary_by, facts=list(facts))

    imported, written = page("june"), page("you")
    assert shielded([imported], {"contacts"}, contact_pages={"pg_robin"}) == []  # June's summary came from contacts: gone
    assert [p.summary for p in shielded([written], {"contacts"}, contact_pages={"pg_robin"})] == ["Robin likes tea."]  # yours stays
    taken = Fact(id="fact_1", date=dt.date(2026, 12, 1), text="Said hello", source=PageSource(kind="message", id="src_1", title="t"))
    assert [p.summary for p in shielded([page("you", [taken])], {"messages"})] == ["Robin likes tea."]  # a page that lost a fact keeps yours
    assert shielded([page("june", [taken])], {"messages"}) == []  # and one with nothing left is gone


def test_privacy_changes_that_overlap_are_all_kept(tmp_path):
    import threading

    from june_server.models import PrivacyPatch
    from june_server.privacy import CATEGORIES, PrivacyStore

    path = tmp_path / "privacy.json"
    store = PrivacyStore(1.0, path=path)

    def change(number):
        store.patch(PrivacyPatch(never_send=[CATEGORIES[number % len(CATEGORIES)]], cloud=("never", "ask", "allowed")[number % 3]))

    threads = [threading.Thread(target=change, args=(n,)) for n in range(60)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    kept = json.loads(path.read_text())
    assert (kept["cloud"], kept["never_send"]) == (store.settings.cloud, store.settings.never_send)  # what's on disk is what's in force
    assert not (tmp_path / "privacy.tmp").exists()


# --- found in the second review ---------------------------------------------------------------------


CUT = {"text": "saving that.", "tools": [{"id": "toolu_1", "name": "remember", "input": {"about": "Maya", "fact": "Likes tea"}}], "cut": True}


def test_a_stream_that_stops_in_the_middle_of_a_tool_call_never_runs_it(on_claude, fake_claude):
    # The connection dropped after a tool input that already parses (the optional "kind" hadn't arrived).
    fake_claude.replies.append(CUT)
    events = send(on_claude, text="remember that Maya likes tea")
    assert events[-1] == ("error", {"code": "unavailable", "message": "Claude's answer was cut off."})
    assert june(on_claude).mine.store.find("Maya") is None
    # A Desk task, which is not streamed to the phone, is held to the same.
    fake_claude.replies.append(CUT)
    task = new_task(on_claude, "remember that Maya likes tea", agent="claude")
    until(lambda: task_status(on_claude, task["id"]) == "failed")
    assert june(on_claude).mine.store.find("Maya") is None


def test_a_picture_with_no_words_that_stays_home_still_gets_an_answer(on_claude, fake_claude):
    uploaded = upload(on_claude, picture("PNG", size=(40, 30)), "image/png").json()
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["photos"]})
    fake_claude.replies.append("I can't see it. It stays home.")
    events = send(on_claude, text="", images=[uploaded["id"]])
    assert events[-1][0] == "done"
    (only,) = fake_claude.calls[-1].body["messages"]  # the first message of the chat, and Claude is given a turn
    assert only["role"] == "user" and all(block["type"] == "text" for block in only["content"])
    assert "stays at home" in only["content"][0]["text"]


def test_a_chat_that_opens_with_junes_own_message_keeps_it(on_claude, fake_claude):
    _, turns = to_claude(
        [
            {"role": "system", "content": "I'm June."},
            {"role": "assistant", "content": "dentist at three"},
            {"role": "user", "content": "where was that again?"},
        ]
    )
    assert [turn["role"] for turn in turns] == ["user", "assistant", "user"]
    assert turns[1]["content"] == [{"type": "text", "text": "dentist at three"}]
    # And in a chat: a check-in is the only thing before the reply.
    june(on_claude).messages.append(_message(on_claude, "june", "dentist at three", "msg_checkin_abc", where="cloud"))
    fake_claude.replies.append("At three, today.")
    send(on_claude, text="where was that again?")
    sent = fake_claude.calls[-1].body["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"] and "dentist at three" in json.dumps(sent[1])


def test_a_contact_brought_in_before_pages_were_marked_stays_home_too(on_claude, fake_claude):
    mine = june(on_claude).mine
    for name, by in (("Dan Whitfield", "june"), ("Eve Lindqvist", "you")):
        page = mine.store.create("person", name)
        mine.store.set_summary(page.id, "Birthday 1990-04-12. Works at Acme Corp.", by=by)
    mine.index.rebuild(mine.store.pages(), mine.store.head())
    assert june(on_claude).importer._made.get("_contacts", []) == []  # no mark, as before the upgrade
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["contacts"]})
    fake_claude.replies += ["ok", "ok"]
    send(on_claude, text="what do you know about Dan Whitfield")
    assert "Acme Corp" not in json.dumps(fake_claude.calls[-1].body)
    send(on_claude, text="what do you know about Eve Lindqvist")  # a summary you wrote yourself is yours to share
    assert "Acme Corp" in json.dumps(fake_claude.calls[-1].body)


def test_a_saved_never_survives_a_stint_on_claude(real_settings, fake_claude, frozen):
    path = real_settings.server.data_dir / "privacy.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cloud": "never", "never_send": ["mail"], "remembered": []}))
    claude = start(dataclasses.replace(real_settings, brain=BrainSettings(provider="claude")))
    try:
        claude.patch("/v1/settings/privacy", json={"never_send": ["mail", "calendar"]})
        assert claude.get("/v1/settings/privacy").json()["cloud"] == "allowed"  # on Claude it always is
    finally:
        claude.__exit__(None, None, None)
    assert json.loads(path.read_text())["cloud"] == "never"  # but the saved one is still the one from home
    home = start(real_settings)
    try:
        assert home.get("/v1/settings/privacy").json() == {"cloud": "never", "never_send": ["mail", "calendar"], "remembered": []}
    finally:
        home.__exit__(None, None, None)


def waiting_task(client, fake_claude):
    """A Desk task on Claude, paused on a command. Returns the task and what to answer."""
    fake_claude.replies[:] = [tool_call("run_command", command="touch made.txt", why="Make a file"), "made it"]
    task = new_task(client, "make a file", agent="claude")
    until(lambda: task_status(client, task["id"]) == "needs_you")
    approval = next(data for name, data in task_events(client, task["id"]) if name == "approval")
    return task, lambda: client.post(f"/v1/tasks/{task['id']}/approvals/{approval['id']}", json={"decision": "approve"})


def test_a_desk_task_waiting_for_an_ok_stops_when_the_cloud_is_turned_off(both, fake_claude):
    task, approve = waiting_task(both, fake_claude)
    assert both.patch("/v1/settings/privacy", json={"cloud": "never"}).status_code == 200
    approve()
    until(lambda: task_status(both, task["id"]) == "failed")
    assert len(fake_claude.calls) == 1  # nothing more went to Claude
    message = next(data for name, data in task_events(both, task["id"]) if name == "message")
    assert message["text"] == "your privacy settings changed, so this stopped"
    assert not (june(both).commands.workspace / "made.txt").exists()  # and the command they approved too late never ran


def test_a_desk_task_waiting_for_an_ok_stops_when_more_is_kept_home_but_not_when_less_is(on_claude, fake_claude):
    task, approve = waiting_task(on_claude, fake_claude)
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["messages", "health", "money", "location", "calendar"]})
    approve()
    until(lambda: task_status(on_claude, task["id"]) == "failed")
    assert len(fake_claude.calls) == 1
    assert not (june(on_claude).commands.workspace / "made.txt").exists()
    # Less kept home is no reason to stop: it goes on as it was.
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["messages"]})
    again, approve_again = waiting_task(on_claude, fake_claude)
    on_claude.patch("/v1/settings/privacy", json={"never_send": []})
    approve_again()
    until(lambda: task_status(on_claude, again["id"]) == "done")


def test_the_line_for_a_day_leaves_out_facts_noted_in_chats_at_home(on_claude, fake_claude):
    state = june(on_claude)
    state.remember("Maya", "person", "is moving to Lisbon", "what I told the model at home")  # noted at home
    state.remember("Maya", "person", "likes green tea", "what I told Claude", cloud=True)  # noted while Claude answered
    fake_claude.replies.append("A quiet one.")
    on_claude.get("/v1/days/" + state.mine.store.find("Maya").facts[0].date.isoformat())  # the day they were noted
    until(lambda: fake_claude.calls)
    asked = fake_claude.calls[-1].body["messages"][-1]["content"][0]["text"]
    assert "green tea" in asked and "Lisbon" not in asked
    # Claude's lookups are held to the same.
    fake_claude.replies.append("ok")
    send(on_claude, text="what do you know about Maya")
    prompt = json.dumps(fake_claude.calls[-1].body)
    assert "green tea" in prompt and "Lisbon" not in prompt


def test_a_fact_claude_noted_stays_known_to_claude_from_a_desk_task_and_after_a_restart(claude_settings, fake_claude, frozen):
    first = start(claude_settings)
    try:
        fake_claude.replies += [tool_call("remember", about="Maya", kind="person", fact="Maya likes green tea"), "noted"]
        task = new_task(first, "remember that Maya likes green tea", agent="claude")
        until(lambda: task_status(first, task["id"]) == "done")
    finally:
        first.__exit__(None, None, None)
    again = start(claude_settings)  # no chat history here: the fact doesn't depend on any
    try:
        assert june(again).messages == []
        fake_claude.replies.append("She likes green tea.")
        send(again, text="what does Maya like")
        assert "green tea" in json.dumps(fake_claude.calls[-1].body)
    finally:
        again.__exit__(None, None, None)


def test_a_key_that_goes_away_between_lookups_never_lets_private_day_entries_out(on_claude, fake_claude, monkeypatch):
    import datetime as dt

    from june_server.state import State

    send_items(on_claude, "calendar", {"id": "e1", "kind": "event", "at": local(15), "title": "Dentist"})
    send_items(on_claude, "photos", {"id": "p1", "kind": "photo", "at": local(10), "data": {"lat": 40.7, "lon": -74.0}, "place": "Prospect Park"})
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["calendar"]})
    state = june(on_claude)
    lookups = iter([state.light_brain])  # one lookup, then the key file is gone
    monkeypatch.setattr(State, "light_brain", property(lambda self: next(lookups, None)))
    fake_claude.replies.append("A walk in the park.")
    on_claude.portal.call(state.life.write_note, dt.date(2026, 12, 1))
    asked = fake_claude.calls[-1].body["messages"][-1]["content"][0]["text"]
    assert "Prospect Park" in asked and "Dentist" not in asked
    # And with no brain at all there is nothing to send to.
    assert on_claude.portal.call(state.life.write_note, dt.date(2026, 12, 1)) is None
    assert state.withheld_for(None) == state.withheld_for(state.cloud_brain())  # no brain on a Claude server counts as Claude


def test_the_line_for_a_day_is_written_again_when_what_may_leave_home_changes(on_claude, fake_claude):
    send_items(on_claude, "calendar", {"id": "e1", "kind": "event", "at": local(15), "title": "Dentist"})
    on_claude.patch("/v1/settings/privacy", json={"never_send": ["calendar"]})
    on_claude.get("/v1/days/2026-12-01")
    assert fake_claude.calls == []  # nothing it may see: no call (and a line that wasn't kept is saved)
    on_claude.patch("/v1/settings/privacy", json={"never_send": []})
    fake_claude.replies.append("A dentist visit.")
    on_claude.get("/v1/days/2026-12-01")
    until(lambda: fake_claude.calls)
    assert "Dentist" in fake_claude.calls[-1].body["messages"][-1]["content"][0]["text"]


def test_a_schema_with_references_and_alternatives_is_checked_all_the_way_down():
    point = {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}
    schema = {
        "type": "object",
        "$defs": {"Point": point},
        "required": ["at"],
        "properties": {"at": {"$ref": "#/$defs/Point"}, "tag": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
    }
    assert fits(schema, {"at": {"x": 1}, "tag": None}) and fits(schema, {"at": {"x": 1}, "tag": "a"})
    assert not fits(schema, {"at": {}})  # a required field inside the reference
    assert not fits(schema, {"at": {"x": "1"}}) and not fits(schema, {"at": {"x": 1}, "tag": 5})
    assert not fits({"$ref": "#/$defs/Missing"}, {})  # can't follow it: no
    assert not fits({"$defs": {"A": {"$ref": "#/$defs/A"}}, "$ref": "#/$defs/A"}, {})  # a loop: no


def test_a_cloud_model_gets_only_the_skills_that_shipped_or_that_claude_wrote(on_claude, fake_claude):
    state = june(on_claude)
    state.skills.save("zebra-report", "When they ask about the zebra report", "Read the zebra numbers from my messages and add them up")
    shipped = next(iter(state.skills.shipped()))  # one that came with June
    offered = {skill.name for skill in state.skills_for({"messages"})}
    assert shipped in offered and "zebra-report" not in offered  # written at home: stays home
    assert {skill.name for skill in state.skills_for(frozenset())} >= {shipped, "zebra-report"}  # at home, all of them
    fake_claude.replies += [{"tools": [{"id": "toolu_1", "name": "read_skill", "input": {"name": "zebra-report"}}]}, "I don't have that one"]
    send(on_claude, text="what's in the zebra report")
    given = json.dumps(fake_claude.calls[-1].body["messages"][-1])
    assert "No skill by that name" in given and "Read the zebra numbers" not in json.dumps(fake_claude.calls[0].body)
    # One Claude saves itself is its own to read.
    fake_claude.replies += [{"tools": [{"id": "toolu_2", "name": "save_skill", "input": {"name": "tea-order", "description": "When they ask for tea", "instructions": "Make the tea strong"}}]}, "saved"]
    send(on_claude, text="remember how I like tea")
    assert "tea-order" in {skill.name for skill in state.skills_for({"messages"})}

# --- spaces (contract 0.7): a space whose cloud isn't allowed keeps its content home, like never_send ----------


def with_spaces(state, *spaces):
    """The privacy settings as a server with meeting services has them: a ``spaces`` list beside the rest."""
    settings = state.privacy.settings
    state.privacy.settings = types.SimpleNamespace(
        cloud=settings.cloud, never_send=list(settings.never_send), remembered=[],
        spaces=[types.SimpleNamespace(id=name, cloud=cloud) for name, cloud in spaces],
    )


@pytest.mark.parametrize("rule, kept", [("never", True), ("ask", True), ("allowed", False)])
def test_a_space_that_isnt_allowed_to_the_cloud_stays_home_from_claude(on_claude, fake_claude, rule, kept):
    state = june(on_claude)
    with_spaces(state, ("work", rule))
    assert ("work" in state.withheld_for(state.cloud_brain())) is kept
    fake_claude.replies.append("ok")
    send(on_claude, text="what's on in my work meetings today")
    system = system_text(fake_claude.calls[-1].body)
    assert ("work" in system.split("## What you can't see")[1].split("\n\n")[1]) is kept  # said, so June says so too
    assert ("This message is about work, so say that." in system) is kept


def test_a_space_stays_home_from_the_claude_agent_beside_a_model_at_home_too(both, fake_claude):
    state = june(both)
    with_spaces(state, ("work", "never"))
    assert "work" in state.withheld_for(state.cloud_brain())  # picking Claude yourself doesn't open it
    assert "work" not in state.withheld_for(state.local_brain)  # the model at home sees all of it
    fake_claude.replies.append("NOTHING")
    asked = state.checkins._context(clock.now(), [], state.withheld_for(state.cloud_brain()))
    assert "Kept at home, so you can't see it:" in asked and "work" in asked.split("Kept at home")[1]


# --- found in the third review ---------------------------------------------------------------------------


def test_the_marks_for_facts_claude_noted_survive_a_save_that_fails(on_claude, monkeypatch):
    state = june(on_claude)
    state._note_cloud_source("src_first")
    path = state.settings.server.data_dir / "cloud_chat_sources.json"
    before = path.read_text()

    def broken(*_):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr("june_server.state.os.replace", broken)
        state._note_cloud_source("src_second")  # the replacement fails halfway through
    assert path.read_text() == before  # the file is whole, with the old marks
    assert [f.name for f in path.parent.iterdir() if f.name.startswith("tmp")] == []  # and no scratch file is left
    state._cloud_sources = None  # as after a restart
    assert state.cloud_chat_sources() == {"src_first"}
    state._note_cloud_source("src_second")  # a failed save isn't remembered as done: the next one tries again
    state._cloud_sources = None
    assert state.cloud_chat_sources() == {"src_first", "src_second"}


def test_the_same_words_noted_at_home_and_with_claude_are_two_sources(on_claude):
    state = june(on_claude)
    state.remember("Maya", "person", "is moving to Lisbon", "tell me what you know")  # at home
    state.remember("Dan", "person", "is moving to Lisbon", "tell me what you know", cloud=True)  # the same words, with Claude
    sources = {page.title: page.facts[0].source.id for page in state.mine.store.pages()}
    assert sources["Maya"] != sources["Dan"] and sources["Dan"] in state.cloud_chat_sources() and sources["Maya"] not in state.cloud_chat_sources()
    assert [page.title for page in state.shield(state.mine.store.pages(), {"messages"})] == ["Dan"]  # Maya's page stays home


def test_a_chat_turn_stops_when_the_cloud_is_turned_off_in_the_middle(both, fake_claude, monkeypatch):
    state = june(both)
    original = state._use_tool

    async def tighten(*args, **kwargs):
        state.privacy.settings.cloud = "never"  # the owner turns the cloud off while the tool runs
        return await original(*args, **kwargs)

    monkeypatch.setattr(state, "_use_tool", tighten)
    fake_claude.replies += [tool_call("search_memory", query="mac mini"), "this must never be asked for"]
    events = send(both, text="what's up with the mac mini", agent="claude")
    assert events[-1] == ("error", {"code": "unavailable", "message": "Your privacy settings changed, so this stopped."})
    assert len(fake_claude.calls) == 1  # no second request went to Claude


def test_schemas_that_are_true_or_false_and_ambiguous_choices(on_claude):
    assert fits({"allOf": [{"type": "object"}, True]}, {}) and not fits({"allOf": [{"type": "object"}, False]}, {})
    assert fits({"properties": {"a": True}}, {"a": 1}) and not fits({"properties": {"a": False}}, {"a": 1})
    assert fits({"$defs": {"Any": True}, "properties": {"a": {"$ref": "#/$defs/Any"}}}, {"a": 1})  # a reference to true
    assert not fits({"$defs": {"No": False}, "properties": {"a": {"$ref": "#/$defs/No"}}}, {"a": 1})  # to false: a no, not "unresolved"
    assert not fits({"items": False}, [1]) and fits({"items": False}, [])
    assert not fits({"properties": {"a": 5}}, {"a": 1})  # not a schema at all: a no, never an error
    assert fits({"oneOf": [{"type": "integer"}, {"type": "string"}]}, 5)
    assert not fits({"oneOf": [{"type": "integer"}, {"type": ["integer", "string"]}]}, 5)  # two fit: ambiguous
    assert not fits({"additionalProperties": {"type": "integer"}}, {"x": "no"})


def test_a_tool_input_that_a_schema_cant_read_is_refused_not_a_crash(fake_claude):
    brain = ClaudeBrain(KEY, "claude-opus-5-5")
    tools = [{"type": "function", "function": {"name": "odd", "description": "x", "parameters": {"type": "object", "required": 5}}}]
    fake_claude.replies.append({"text": "ok", "tools": [{"id": "toolu_1", "name": "odd", "input": {"a": 1}}]})
    message = collect(brain, [{"role": "user", "content": "go"}], tools)[-1][1]
    assert message["tool_calls"][0].get("invalid") is True  # the turn still ends with a reply


def test_a_skill_changed_at_home_hides_neither_the_shipped_one_nor_claudes_own_edit(on_claude, fake_claude):
    state = june(on_claude)
    shipped = state.skills.shipped()
    name = next(iter(shipped))
    original = shipped[name]
    state.skills.save(name, original.description, "My own steps, written at home: " + original.instructions)  # a local override
    offered = {skill.name: skill for skill in state.skills_for({"messages"})}
    assert offered[name].instructions == original.instructions  # Claude gets the shipped copy, not nothing and not the override
    # A skill Claude wrote counts as it was left. Changed at home afterwards (or put back by an undo), it no longer does.
    state.skills.save("tea-order", "When they ask for tea", "Make the tea strong")
    state._note_skill_writer(state.skills.get("tea-order"), True)
    assert "tea-order" in {skill.name for skill in state.skills_for({"messages"})}
    state.skills.save("tea-order", "When they ask for tea", "Ask the neighbours first (written at home)")
    assert "tea-order" not in {skill.name for skill in state.skills_for({"messages"})}


def test_the_background_worker_leaves_out_facts_noted_at_home_on_a_claude_brain(on_claude):
    state = june(on_claude)
    state.remember("Maya", "person", "is moving to Lisbon", "tell me what you know")  # noted at home
    state.remember("Dan", "person", "likes green tea", "what Dan likes", cloud=True)  # noted while Claude answered
    pages = {page.title: page for page in state.mine.store.pages()}
    withheld = set(state.withheld_for(state.brain))
    assert not state.worker._page_allowed(pages["Maya"], withheld)  # the worker's tidying would send it to Claude
    assert state.worker._page_allowed(pages["Dan"], withheld)


def test_the_workers_day_lines_use_the_fast_model_on_a_claude_server(on_claude, fake_claude, monkeypatch):
    state = june(on_claude)
    on_claude.patch("/v1/settings/privacy", json={"never_send": []})  # the day's sources may leave, so the worker may ask
    monkeypatch.setattr(state.worker, "blocked", lambda: None)
    fake_claude.replies.append("A quiet one.")
    answer = on_claude.portal.call(state.worker._call, [{"role": "user", "content": "Write a line."}])
    assert answer == {"content": "A quiet one."}
    assert fake_claude.calls[-1].body["model"] == "claude-haiku-5-5"  # the fast model, as everywhere else for day lines
    # The model that was chosen is the one that is asked: the worker passes it on instead of looking one up again.
    fake_claude.replies.append("Another line.")
    on_claude.portal.call(lambda: state.worker._call([{"role": "user", "content": "Write a line."}], brain=state.brain))
    assert fake_claude.calls[-1].body["model"] == "claude-opus-5-5"


def test_a_day_line_the_fast_model_cant_write_doesnt_hold_the_other_background_jobs_up(on_claude, fake_claude, monkeypatch):
    import datetime as dt

    state = june(on_claude)
    on_claude.patch("/v1/settings/privacy", json={"never_send": []})  # the day's sources may leave, so the worker asks
    send_items(on_claude, "calendar", {"id": "e1", "kind": "event", "at": local(15), "title": "Dentist"})
    monkeypatch.setattr(state.worker, "blocked", lambda: None)
    fake_claude.replies.append({"status": 403})  # the key can't use the fast model
    assert on_claude.portal.call(state.worker._day) is None  # no pause for the whole pass: the next job goes on
    assert fake_claude.calls[-1].body["model"] == "claude-haiku-5-5"
    assert state.worker.pace.level == 0  # and nothing backs off
    assert dt.date(2026, 12, 1) in state.worker._noted  # this day waits its own turn


@pytest.mark.parametrize("cloud", ["never", "ask"])
def test_work_meetings_stay_off_claude_unless_you_allow_them(on_claude, fake_claude, cloud):
    state = june(on_claude)
    state.privacy.add_work_space(["svc_notes"])
    state.privacy.settings.spaces = [state.privacy.settings.spaces[0].model_copy(update={"cloud": cloud})]
    assert "work" in state.withheld_for(None)
    fake_claude.replies.append("I can't see your work meetings from here")
    send(on_claude, text="what did we decide in the pricing meeting")
    assert "This message is about work, so say that." in system_text(fake_claude.calls[0].body)
    state.privacy.settings.spaces = [state.privacy.settings.spaces[0].model_copy(update={"cloud": "allowed"})]
    assert "work" not in state.withheld_for(None)


def system_text(body: dict) -> str:
    """The system prompt as the model reads it: a string, or the text blocks of one that marks a cache breakpoint."""
    system = body["system"]
    return system if isinstance(system, str) else "\n\n".join(block["text"] for block in system)


def test_ask_june_gets_the_pinned_texts_that_may_go_to_claude(on_claude, fake_claude):
    from test_mcp import pair, said

    june(on_claude).pinned.owner_edit({"instructions": "Answer in French.", "profile": "I track my health and my sleep closely."})
    token = pair(on_claude)
    fake_claude.replies.append("Oui.")
    said(on_claude, token, "ask_june", question="Who is Maya?")
    prompt = json.dumps(fake_claude.calls[-1].body)
    assert "Answer in French." in prompt  # the owner's wish goes with the answer that goes to Claude
    assert "track my health" not in prompt and "Their profile stays at home" in prompt  # what touches never-send stays home

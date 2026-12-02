"""June's app tools: they ask before they make, change or remove, and a model never sees what an app shows."""

import asyncio
import dataclasses
import json

import pytest

from apps_rig import ECHO, PlainRunner
from helpers import until
from june_server.brain import APP_TOOL_NAMES, TOOLS, fitting_skills
from june_server.config import GpuSettings
from june_server.sample_apps import budget_code
from june_server.skills import SkillStore
from test_chat import send
from test_claude import claude_settings, on_claude  # noqa: F401 (fixtures)
from fake_anthropic import fake_claude, tool_call  # noqa: F401 (fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)
from test_skills import call

# An app that shows what it reads, so the data is in its view and in its summary.
TALLY = """\
import json, sys
request = json.load(sys.stdin)
rows = request["data"].get("money", {}).get("transactions", [])
names = ", ".join(r["name"] + " " + r["amount"]["amount"] for r in rows)
print(json.dumps({"blocks": [{"type": "text", "text": names or "nothing yet"}], "summary": names or "nothing yet"}))
"""
MONEY = {"accounts": [], "transactions": [{"id": "t1", "name": "Quiet Heron Cafe", "amount": {"amount": "-77.31", "currency": "USD"}, "date": "2026-12-01", "account_id": "a"}]}
PRIVATE = ("Quiet Heron", "77.31")  # what an app shows, and what a model must never be handed

MAKE = dict(title="Tally", pebble="sage", reads=["money"], description="Counts what you spend", code=TALLY)


@pytest.fixture
def home(real_settings, fake_model, frozen):
    """A real home server with a model at home, and apps that run without the Seatbelt profile (the tests of
    the profile itself are in test_apps.py)."""
    settings = dataclasses.replace(real_settings, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model"))
    client = start(settings)
    prepare(client)
    yield client
    client.__exit__(None, None, None)


def prepare(client):
    state = client.app.state.june
    state.app_data = lambda kind: MONEY
    state.apps.data = state.app_data
    state.apps.runner = PlainRunner()
    return state


def apps_of(client):
    return client.app.state.june.apps


def decide(client, proposal, decision="approve"):
    response = client.post(f"/v1/proposals/{proposal['id']}", json={"decision": decision, "revision": 1})
    assert response.status_code == 200, response.text
    if decision == "approve":
        until(lambda: client.get(f"/v1/proposals/{proposal['id']}").json()["status"] in ("done", "failed"))
    return client.get(f"/v1/proposals/{proposal['id']}").json()


def asked(client, fake_model, tool, text="do it", **args):
    """Chat in which the model calls ``tool`` once. Returns the events, and what the tool told the model."""
    fake_model.replies += [call(tool, **args), "ok"]
    events = send(client, text=text, agent="local")
    told = [m["content"] for m in fake_model.calls[-1]["messages"] if m["role"] == "tool"][-1]
    return events, told


# --- the tools are offered -----------------------------------------------------------------------------


def test_the_app_tools_are_offered_to_every_model():
    assert APP_TOOL_NAMES == {"make_app", "change_app", "list_apps", "remove_app"}
    assert APP_TOOL_NAMES <= {tool["function"]["name"] for tool in TOOLS}
    make = next(tool for tool in TOOLS if tool["function"]["name"] == "make_app")["function"]
    assert set(make["parameters"]["required"]) == {"title", "pebble", "description", "code"}
    assert make["parameters"]["properties"]["reads"]["items"]["enum"] == ["money"]  # the explicit list of data


# --- making ------------------------------------------------------------------------------------------------


def test_making_an_app_waits_for_your_ok_and_the_card_is_not_the_code(home, fake_model):
    events, told = asked(home, fake_model, "make_app", **MAKE)
    proposal = dict(events)["proposal"]
    assert (proposal["kind"], proposal["title"], proposal["status"]) == ("other", "Make the app Tally", "waiting")
    assert proposal["summary"] == "Counts what you spend"
    assert [(d["id"], d["label"], d["editable"]) for d in proposal["details"]] == [("reads", "Reads", False), ("code", "Code", False)]
    assert proposal["details"][0]["value"] == "Money: your accounts and transactions"
    assert proposal["details"][1]["value"] == "5 lines of Python, run in the sandbox"
    assert "request" not in json.dumps(proposal) and "print(" not in json.dumps(proposal)  # a description, not the program
    assert told.startswith("Waiting for their OK")
    assert apps_of(home).all() == []  # nothing yet
    assert home.get("/v1/apps").json() == []

    done = decide(home, proposal)
    assert done["status"] == "done" and done["result"].startswith("Made Tally (app_")
    listed = home.get("/v1/apps").json()
    assert [(a["title"], a["pebble"]) for a in listed] == [("Tally", "sage")]
    assert PRIVATE[0] in listed[0]["summary"]  # it ran once, on the money it was allowed
    assert (apps_of(home).root / listed[0]["id"] / "app.py").read_text() == TALLY


def test_a_denied_app_is_never_made(home, fake_model):
    events, _ = asked(home, fake_model, "make_app", **MAKE)
    proposal = dict(events)["proposal"]
    assert decide(home, proposal, "deny")["status"] == "denied"
    assert apps_of(home).all() == [] and home.get("/v1/apps").json() == []


def test_an_app_is_made_exactly_as_it_was_asked_about(home, fake_model):
    events, _ = asked(home, fake_model, "make_app", **MAKE)
    proposal = dict(events)["proposal"]
    fake_model.replies.append("hm")  # a later message can't change what is waiting
    send(home, text="actually make it a different one", agent="local")
    decide(home, proposal)
    app_id = home.get("/v1/apps").json()[0]["id"]
    assert apps_of(home).code(app_id) == TALLY


def test_an_app_that_does_not_run_is_not_kept(home, fake_model):
    events, _ = asked(home, fake_model, "make_app", **{**MAKE, "code": "raise ValueError('77.31 at Quiet Heron')\n"})
    done = decide(home, dict(events)["proposal"])
    assert done["status"] == "failed" and done["result"] == "Not kept: it didn't run (ValueError on line 1). Nothing was made."
    assert apps_of(home).all() == []


@pytest.mark.parametrize(
    "change, said",
    [
        ({"code": "def broken(:\n"}, "Not done: code: SyntaxError on line 1: invalid syntax"),
        ({"code": "   "}, "Not done: code"),
        ({"title": ""}, "Not done: title"),
        ({"pebble": "teal"}, "Not done: pebble"),
        ({"reads": ["mail"]}, "Not done: reads"),
        ({"code": 'TOKEN = "sk-ant-' + "ab12" * 8 + '"\n'}, "Not done: code: this looks like it holds a key"),
        ({"description": " "}, "Say in one line what the app does"),
    ],
)
def test_a_mistake_goes_back_to_the_model_and_no_card_is_made(home, fake_model, change, said):
    events, told = asked(home, fake_model, "make_app", **{**MAKE, **change})
    assert told.startswith(said) and "proposal" not in dict(events)
    assert home.get("/v1/proposals").json() == []


def test_a_second_app_with_the_same_title_is_refused_before_anyone_is_asked(home, fake_model):
    apps_of(home).create("Tally", "mist", TALLY, [])
    events, told = asked(home, fake_model, "make_app", **MAKE)
    assert "already an app called Tally" in told and "proposal" not in dict(events)


def test_after_a_web_page_or_a_tool_from_outside_no_app_is_made_until_they_ask(home):
    state = home.app.state.june
    for flag in ("browsed", "fetched"):
        for tool, args in (("make_app", MAKE), ("change_app", {"id": "app_12345678", "description": "x", "code": TALLY})):
            result, line, _, proposal = run_tool(state, tool, args, turn={flag: True})
            assert "that waits" in result and proposal is None and line is None
    assert home.get("/v1/proposals").json() == []


def run_tool(state, name, args, approver=None, turn=None):
    call_ = {"id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    return asyncio.run(state._use_tool(call_, "asked", approver, turn=turn if turn is not None else {}))


# --- changing and removing ---------------------------------------------------------------------------------


def test_changing_an_app_asks_and_keeps_what_it_saved(home, fake_model):
    meta, _ = apps_of(home).create("Echo", "mist", ECHO, [])
    apps_of(home).act(meta.id, "tap", None)  # it has some saved data now
    newer = ECHO.replace("runs:", "times:")
    events, told = asked(home, fake_model, "change_app", id=meta.id, description="Say times, not runs", code=newer)
    proposal = dict(events)["proposal"]
    assert proposal["title"] == "Change the app Echo" and proposal["summary"] == "Say times, not runs"
    assert proposal["details"][1]["value"].endswith("lines of Python") and "become" in proposal["details"][1]["value"]
    assert apps_of(home).code(meta.id) == ECHO  # not yet
    assert decide(home, proposal)["result"] == "Changed Echo."
    assert apps_of(home).code(meta.id) == newer
    assert home.get(f"/v1/apps/{meta.id}").json()["blocks"][0]["text"] == "times: 3"  # the saved data carried on


def test_a_change_that_does_not_run_leaves_the_app_as_it_was(home, fake_model):
    meta, _ = apps_of(home).create("Echo", "mist", ECHO, [])
    events, _ = asked(home, fake_model, "change_app", id=meta.id, description="Break it", code="raise KeyError('77.31')\n")
    done = decide(home, dict(events)["proposal"])
    assert done["status"] == "failed" and done["result"] == "Kept the old version: the new one didn't run (KeyError on line 1)."
    assert apps_of(home).code(meta.id) == ECHO
    assert home.get(f"/v1/apps/{meta.id}").json().get("problem") is None


def test_changing_to_the_same_code_or_an_unknown_app_makes_no_card(home, fake_model):
    meta, _ = apps_of(home).create("Echo", "mist", ECHO, [])
    events, told = asked(home, fake_model, "change_app", id=meta.id, description="Nothing", code=ECHO)
    assert told == "That's the code it already has." and "proposal" not in dict(events)
    events, told = asked(home, fake_model, "change_app", id="app_12345678", description="x", code=ECHO)
    assert told.startswith("There's no app with that id") and "proposal" not in dict(events)
    events, told = asked(home, fake_model, "change_app", id="../../etc", description="x", code=ECHO)
    assert told.startswith("There's no app with that id")


def test_removing_an_app_asks_first(home, fake_model):
    meta, _ = apps_of(home).create("Echo", "mist", ECHO, [])
    events, _ = asked(home, fake_model, "remove_app", id=meta.id)
    proposal = dict(events)["proposal"]
    assert proposal["title"] == "Remove the app Echo" and proposal["details"][0]["label"] == "Removes"
    assert apps_of(home).all() != []  # still there
    assert decide(home, proposal, "deny")["status"] == "denied" and apps_of(home).all() != []
    events, _ = asked(home, fake_model, "remove_app", id=meta.id)
    assert decide(home, dict(events)["proposal"])["result"] == "Removed Echo."
    assert apps_of(home).all() == []


def test_using_an_app_never_asks(home, fake_model):
    meta, _ = apps_of(home).create("Echo", "mist", ECHO, [])
    home.get("/v1/apps")
    home.get(f"/v1/apps/{meta.id}")
    home.post(f"/v1/apps/{meta.id}/refresh")
    home.post(f"/v1/apps/{meta.id}/actions/add", json={"values": {"amount": "5"}})
    events, _ = asked(home, fake_model, "list_apps")
    assert "proposal" not in dict(events) and home.get("/v1/proposals").json() == []


def test_deleting_from_the_apps_own_menu_needs_no_approval(home):
    meta, _ = apps_of(home).create("Echo", "mist", ECHO, [])
    assert home.delete(f"/v1/apps/{meta.id}").status_code == 204  # the owner did it themselves
    assert home.get("/v1/proposals").json() == []


# --- what a model is told ------------------------------------------------------------------------------------


def test_list_apps_gives_ids_and_titles_and_the_code_for_one(home, fake_model):
    app_id = make_tally(home)
    _, told = asked(home, fake_model, "list_apps")
    assert told == f"{app_id}: Tally (reads: money)"  # no summary: that came from the data
    _, told = asked(home, fake_model, "list_apps", id=app_id)
    assert told.startswith(f"Tally ({app_id}) reads: money. Its code:") and TALLY in told
    assert not any(word in told for word in PRIVATE)
    _, told = asked(home, fake_model, "list_apps", id="app_12345678")
    assert told.startswith("There's no app with that id")
    apps_of(home).remove(app_id)
    _, told = asked(home, fake_model, "list_apps")
    assert told == "They have no apps yet."


def make_tally(client):
    meta, ran = apps_of(client).create("Tally", "sage", TALLY, ["money"])
    assert ran.ok and PRIVATE[0] in ran.view.blocks[0]["text"]
    return meta.id


def test_a_desk_task_asks_through_its_approval_and_is_told_only_made_or_changed(home):
    state = home.app.state.june
    questions = []

    async def yes(command, why, folder="", explain=None):
        questions.append((command, why, folder, explain))
        return "approve"

    result, line, _, proposal = run_tool(state, "make_app", MAKE, approver=yes)
    assert proposal is None and result.startswith("Made Tally (app_") and line.summary == "Make the app Tally"
    command, why, folder, explain = questions[0]
    assert command == "Make the app Tally. Reads: Money: your accounts and transactions. 5 lines of Python."
    assert (why, folder) == ("Counts what you spend", "") and "no network" in explain
    assert not any(word in result for word in PRIVATE) and TALLY not in command  # the card is a description
    app_id = apps_of(home).all()[0].id
    result, *_ = run_tool(state, "change_app", {"id": app_id, "description": "Louder", "code": TALLY.replace("nothing yet", "none")}, approver=yes)
    assert result == "Changed Tally."
    result, *_ = run_tool(state, "change_app", {"id": app_id, "description": "Break", "code": "raise KeyError('Quiet Heron 77.31')\n"}, approver=yes)
    assert result == "Kept the old version: the new one didn't run (KeyError on line 1)."

    async def no(command, why, folder="", explain=None):
        return "deny"

    result, line, *_ = run_tool(state, "remove_app", {"id": app_id}, approver=no)
    assert result.startswith("They said no") and apps_of(home).all() != []
    result, *_ = run_tool(state, "remove_app", {"id": app_id}, approver=yes)
    assert result == "Removed Tally." and apps_of(home).all() == []
    result, *_ = run_tool(state, "make_app", {**MAKE, "title": "Other"}, approver=no)
    assert result.startswith("They said no") and apps_of(home).all() == []


# --- the model that writes the code never sees what the app shows ---------------------------------------------


def everything_claude_was_sent(fake_claude) -> str:
    return json.dumps([call_.body for call_ in fake_claude.calls])


def test_claude_writes_an_app_and_never_sees_its_numbers(on_claude, fake_claude):
    prepare(on_claude)
    fake_claude.replies += [tool_call("make_app", **MAKE), "card's up, tap approve."]
    events = send(on_claude, text="make me a tally of my card spending")
    proposal = dict(events)["proposal"]
    assert proposal["title"] == "Make the app Tally"
    done = decide(on_claude, proposal)
    assert done["status"] == "done" and not any(word in done["result"] for word in PRIVATE)
    app_id = on_claude.get("/v1/apps").json()[0]["id"]
    assert all(word in json.dumps(on_claude.get(f"/v1/apps/{app_id}").json()) for word in PRIVATE)  # it does show them to you

    # A later turn on Claude: it looks at the apps, then answers. Nothing it is sent holds the app's data.
    fake_claude.replies += [tool_call("list_apps", call_id="toolu_2"), "you have a tally."]
    send(on_claude, text="what apps do I have?")
    fake_claude.replies += [tool_call("list_apps", call_id="toolu_3", id=app_id), "that's the code."]
    send(on_claude, text="show me the tally's code")
    fake_claude.replies += ["fine."]
    send(on_claude, text="how much did I spend at the cafe?")  # it can't know: the app's view never reached it
    sent = everything_claude_was_sent(fake_claude)
    for word in PRIVATE:
        assert word not in sent
    tool_results = [
        block["content"] for call_ in fake_claude.calls for message in call_.body["messages"] if isinstance(message["content"], list)
        for block in message["content"] if block.get("type") == "tool_result"
    ]
    assert any(f"{app_id}: Tally (reads: money)" in json.dumps(result) for result in tool_results)  # it did see the list


def test_what_claude_is_told_about_a_failed_run_holds_no_data(on_claude):
    state = prepare(on_claude)

    async def yes(command, why, folder="", explain=None):
        return "approve"

    app_id = make_tally(on_claude)
    leaky = (
        "import json, sys\nrequest = json.load(sys.stdin)\n"
        "name = request['data']['money']['transactions'][0]['name']\n"
        "raise type(name.replace(' ', '_'), (Exception,), {})(name + ' 77.31')\n"
    )
    result, *_ = run_tool(state, "change_app", {"id": app_id, "description": "Break it", "code": leaky}, approver=yes)
    assert result == "Kept the old version: the new one didn't run (Error on line 4)."  # not the message, not the class name
    result, *_ = run_tool(state, "make_app", {**MAKE, "title": "Leaky", "code": leaky}, approver=yes)
    assert result == "Not kept: it didn't run (Error on line 4). Nothing was made."
    for told in (result, *run_tool(state, "list_apps", {})[:1]):
        assert not any(word in told for word in PRIVATE) and "Quiet_Heron" not in told


def test_what_claude_makes_is_still_shown_to_you_when_cloud_is_never(on_claude, fake_claude):
    # `never_send` still wins: money is in it by default, and the app that reads it still works, at home.
    privacy = on_claude.get("/v1/settings/privacy").json()
    assert "money" in privacy["never_send"]
    prepare(on_claude)
    fake_claude.replies += [tool_call("make_app", **MAKE), "card's up."]
    decide(on_claude, dict(send(on_claude, text="make a tally"))["proposal"])
    app_id = on_claude.get("/v1/apps").json()[0]["id"]
    assert PRIVATE[0] in json.dumps(on_claude.get(f"/v1/apps/{app_id}").json())
    assert not any(word in everything_claude_was_sent(fake_claude) for word in PRIVATE)


# --- the skill that comes with the server ------------------------------------------------------------------------


def test_a_skill_that_comes_with_the_server_explains_apps_and_holds_the_budget(tmp_path):
    store = SkillStore(tmp_path / "skills")
    skill = next(s for s in store.all() if s.name == "make-an-app")

    assert budget_code().strip() in skill.instructions  # the code in the skill is the code that ships
    for kind in ("heading", "text", "stats", "progress", "list", "table", "chart", "form", "buttons", "divider"):
        assert f"`{kind}`" in skill.instructions
    for asked_for in ("make me a budget from my card spending", "make me an app to track my groceries", "can you build a tracker"):
        assert any(s.name == "make-an-app" for s in fitting_skills(store.all(), asked_for)), asked_for

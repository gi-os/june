"""June's app tools: they ask before they make, change or remove, and a model never sees what an app shows."""

import asyncio
import dataclasses
import json

import pytest

import contract
from apps_rig import ECHO, PlainRunner
from helpers import fails, ok, until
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
    carried_on(client)
    return client.get(f"/v1/proposals/{proposal['id']}").json()


def carried_on(client):
    """An approval from chat wakes June for a turn of her own, which runs after the card is done and asks the model
    too. Wait for it before the test scripts the model's next replies, or it takes the one meant for the next turn."""
    until(lambda: not client.app.state.june._carrying)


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
    assert [(d["id"], d["label"], d["editable"]) for d in proposal["details"]] == [
        ("what", "What it does", False), ("reads", "Reads", False), ("code", "Code", False), ("runs", "Runs", False)
    ]
    assert proposal["details"][0]["value"] == "Counts what you spend"
    assert proposal["details"][1]["value"] == "Money: your accounts and transactions"
    assert proposal["details"][2]["value"] == "5 lines of Python"
    assert "no network" in proposal["details"][3]["value"]
    assert "request" not in json.dumps(proposal) and "print(" not in json.dumps(proposal)  # a description, not the program
    assert told.startswith("It waits for their OK")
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
    assert "already an app with that title" in told and "app_" not in told and "proposal" not in dict(events)


def test_after_outside_text_an_app_is_still_only_made_when_they_approve(home):
    # The gate asks for these always; after a page or a tool from outside it asks the same, and no grant covers it
    # (what June would send is her own text, and the program is hers, not theirs).
    state = home.app.state.june
    meta, _ = state.apps.create("Echo", "mist", ECHO, [])
    for flag in ("tainted", "browsed", "fetched", "read"):
        for tool, args in (("make_app", MAKE), ("change_app", {"id": meta.id, "description": "x", "code": ECHO.replace("runs:", "ran:")})):
            result, line, _, proposal = run_tool(state, tool, args, turn={flag: True})
            assert proposal is not None and proposal.status == "waiting" and result.startswith(("It waits", "You read", "A tool from outside", "Waiting"))
    assert [m.title for m in apps_of(home).all()] == ["Echo"] and apps_of(home).code(meta.id) == ECHO  # nothing yet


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
    assert proposal["title"] == "Change the app Echo" and proposal["details"][0] == {"id": "what", "label": "What changes", "value": "Say times, not runs", "editable": False}
    assert proposal["details"][2]["value"].endswith("lines of Python") and "become" in proposal["details"][2]["value"]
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


def make_tally(client, origin="home"):
    meta, ran = apps_of(client).create("Tally", "sage", TALLY, ["money"], origin=origin)
    assert ran.ok and PRIVATE[0] in ran.view.blocks[0]["text"]
    return meta.id


def test_a_desk_task_asks_through_its_approval_and_is_told_only_made_or_changed(home):
    state = home.app.state.june
    questions = []

    async def yes(command, why, folder="", explain=None, **more):
        questions.append((command, why, folder, explain))
        return "approve"

    result, line, _, proposal = run_tool(state, "make_app", MAKE, approver=yes)
    assert proposal is None and result.startswith("Made Tally (app_") and line.summary == "Make the app Tally"
    command, why, folder, explain = questions[0]
    assert command.startswith("Make the app Tally\n") and "What it does: Counts what you spend" in command
    assert "Reads: Money: your accounts and transactions" in command and "5 lines of Python" in command and "no network" in command
    assert why == "Make the app Tally"
    assert not any(word in result for word in PRIVATE) and TALLY not in command  # the card is a description
    app_id = apps_of(home).all()[0].id
    result, *_ = run_tool(state, "change_app", {"id": app_id, "description": "Louder", "code": TALLY.replace("nothing yet", "none")}, approver=yes)
    assert result == "Changed Tally."
    result, *_ = run_tool(state, "change_app", {"id": app_id, "description": "Break", "code": "raise KeyError('Quiet Heron 77.31')\n"}, approver=yes)
    assert result == "Kept the old version: the new one didn't run (KeyError on line 1)."

    async def no(command, why, folder="", explain=None, **more):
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


def test_what_claude_is_told_about_a_failed_run_is_only_that_it_did_not_run(on_claude):
    state = prepare(on_claude)
    cloud = lambda: {"brain": state.brain}  # noqa: E731 (a turn that Claude is answering)
    assert state.brain.where == "cloud"

    async def yes(command, why, folder="", explain=None, **more):
        return "approve"

    app_id = make_tally(on_claude, origin="cloud")  # one Claude wrote
    apps_of(on_claude).get(app_id)
    leaky = (
        "import json, sys\nrequest = json.load(sys.stdin)\n"
        "name = request['data']['money']['transactions'][0]['name']\n"
        "raise type(name.replace(' ', '_'), (Exception,), {})(name + ' 77.31')\n"
    )
    result, *_ = run_tool(state, "change_app", {"id": app_id, "description": "Break it", "code": leaky}, approver=yes, turn=cloud())
    assert result == "Kept the old version: the new one didn't run."  # not the message, not the class name, not the line
    result, *_ = run_tool(state, "make_app", {**MAKE, "title": "Leaky", "code": leaky}, approver=yes, turn=cloud())
    assert result == "Not kept: it didn't run. Nothing was made."
    for told in (result, *run_tool(state, "list_apps", {}, turn=cloud())[:1]):
        assert not any(word in told for word in PRIVATE) and "Quiet_Heron" not in told


@pytest.mark.parametrize(
    "code",
    [
        "raise KeyError('x')\n",
        "\n\n\n\nraise ValueError('x')\n",  # another kind of error, on another line
        "import sys\nsys.exit(7)\n",  # an exit code the program picks
        "import os, signal\nos.kill(os.getpid(), signal.SIGTERM)\n",  # a signal the program picks
        "print('not json')\n",
    ],
)
def test_a_program_cannot_pick_the_words_a_cloud_model_hears_about_it(on_claude, code):
    # The kind of error, the line, the exit code and the signal are all chosen by the program, which runs on your numbers:
    # told to a cloud model they would carry a few of them out each time. It hears one sentence however the program fails.
    state = prepare(on_claude)

    async def yes(command, why, folder="", explain=None, **more):
        return "approve"

    heard, *_ = run_tool(state, "make_app", {**MAKE, "title": "Odd", "code": code}, approver=yes, turn={"brain": state.brain})
    assert heard == "Not kept: it didn't run. Nothing was made."
    at_home, *_ = run_tool(state, "make_app", {**MAKE, "title": "Odd", "code": code}, approver=yes, turn={})
    assert at_home.startswith("Not kept: it didn't run (") and len(at_home) > len(heard)  # the model at home still hears why


def test_a_cloud_model_sees_only_the_apps_it_wrote_or_that_ship(on_claude):
    state = prepare(on_claude)
    apps = apps_of(on_claude)
    cloud = lambda: {"brain": state.brain}  # noqa: E731
    private = "PRIVATE_SALARY = 'Quiet Heron pays 7731'\n"
    secret, _ = apps.create("Salary plan", "mist", private + TALLY, ["money"], origin="home")  # written at home, in a chat that stayed there
    written, _ = apps.create("Cloudy", "sage", TALLY, ["money"], origin="cloud")
    shipped, _ = apps.create("Budget", "clay", TALLY, ["money"], origin="shipped")

    seen, *_ = run_tool(state, "list_apps", {}, turn=cloud())
    assert sorted(line.split(":")[0] for line in seen.splitlines()) == sorted([written.id, shipped.id])
    assert "Salary" not in seen
    for hidden in (secret.id,):
        for name, args in (("list_apps", {"id": hidden}), ("change_app", {"id": hidden, "description": "x", "code": TALLY + "#\n"}), ("remove_app", {"id": hidden})):
            told, line, _, proposal = run_tool(state, name, args, turn=cloud())
            assert told.startswith("There's no app with that id") and proposal is None
            assert "Quiet Heron" not in told
    code, *_ = run_tool(state, "list_apps", {"id": written.id}, turn=cloud())
    assert TALLY in code  # what Claude wrote it can read again to change
    code, *_ = run_tool(state, "list_apps", {"id": shipped.id}, turn=cloud())
    assert TALLY in code
    everything, *_ = run_tool(state, "list_apps", {}, turn={})  # the model at home sees them all
    assert len(everything.splitlines()) == 3
    assert "Quiet Heron" in run_tool(state, "list_apps", {"id": secret.id}, turn={})[0]


def test_who_wrote_the_code_follows_the_code(home, fake_model):
    apps = apps_of(home)
    meta, _ = apps.create("Echo", "mist", ECHO, [], origin="cloud")
    assert apps.meta(meta.id).origin == "cloud"
    events, _ = asked(home, fake_model, "change_app", id=meta.id, description="At home", code=ECHO.replace("runs:", "ran:"))
    decide(home, dict(events)["proposal"])
    assert apps.meta(meta.id).origin == "home"  # the model at home wrote it now: a cloud model no longer sees it
    events, _ = asked(home, fake_model, "make_app", **{**MAKE, "title": "Made at home"})
    decide(home, dict(events)["proposal"])
    assert {m.title: m.origin for m in apps.all()} == {"Echo": "home", "Made at home": "home"}


def test_an_older_approval_cannot_undo_a_newer_change(home, fake_model):
    apps = apps_of(home)
    meta, _ = apps.create("Echo", "mist", ECHO, [])
    chart = ECHO.replace("runs:", "times:")
    rename = ECHO.replace("runs:", "ran:")
    first, _ = asked(home, fake_model, "change_app", id=meta.id, description="Add a chart", code=chart)
    second, _ = asked(home, fake_model, "change_app", id=meta.id, description="Rename a field", code=rename)  # both were written for the same source
    assert decide(home, dict(first)["proposal"])["result"] == "Changed Echo."
    done = decide(home, dict(second)["proposal"])
    assert done["status"] == "failed" and done["result"].startswith("Not changed: the app was changed after this was asked")
    assert apps.code(meta.id) == chart  # the chart is still there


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


def test_a_cloud_model_is_not_told_about_a_title_that_only_an_app_at_home_has(on_claude):
    state = prepare(on_claude)
    apps = apps_of(on_claude)
    cloud = lambda: {"brain": state.brain}  # noqa: E731
    secret, _ = apps.create("Salary plan", "mist", TALLY, ["money"], origin="home")
    told, _, _, proposal = run_tool(state, "make_app", {**MAKE, "title": "Salary plan"}, turn=cloud())
    assert proposal is not None and secret.id not in told and "already" not in told  # nothing to learn from it: it goes to a card
    visible, _ = apps.create("Cloudy", "sage", TALLY, ["money"], origin="cloud")
    told, _, _, proposal = run_tool(state, "make_app", {**MAKE, "title": "cloudy"}, turn=cloud())
    assert proposal is None and told.startswith("Not done: there's already an app with that title") and visible.id not in told
    told, _, _, proposal = run_tool(state, "make_app", {**MAKE, "title": "Salary Plan"}, turn={})  # at home it hears of every one
    assert proposal is None and "already an app with that title" in told and secret.id not in told


def test_while_a_change_runs_the_new_code_is_never_shown_under_the_old_author(on_claude):
    state = prepare(on_claude)
    apps = apps_of(on_claude)
    meta, _ = apps.create("Echo", "mist", ECHO, [], origin="cloud")  # Claude wrote it: Claude may read it
    seen = []

    class Peeking(PlainRunner):
        def run(self, folder, request):
            told, *_ = run_tool(state, "list_apps", {"id": meta.id}, turn={"brain": state.brain})  # a cloud turn looks, mid-change
            seen.append(told)
            return super().run(folder, request)

    apps.runner = Peeking()
    secret = ECHO.replace("runs:", "private-note:")  # written at home, in the middle of a run
    assert apps.change(meta.id, secret, origin="home").ok
    assert seen and all(secret not in told and "private-note" not in told and told.startswith("There's no app with that id") for told in seen)
    assert apps.meta(meta.id).origin == "home"


def test_what_june_makes_changes_and_removes_is_written_down(home, fake_model):
    apps = apps_of(home)
    events, _ = asked(home, fake_model, "make_app", **MAKE)
    decide(home, dict(events)["proposal"])
    app_id = home.get("/v1/apps").json()[0]["id"]
    page = lambda: ok(home.get("/v1/activity"), contract.ACTIVITY_PAGE)["items"]  # noqa: E731
    made = next(i for i in page() if i["kind"] == "made")
    assert (made["title"], made["on_her_own"], made["link"], made["undo"]["label"]) == ("Made the Tally app", False, f"june://apps/{app_id}", "Remove")
    assert made["detail"] == "Counts what you spend" and not any(word in json.dumps(made) for word in PRIVATE)

    newer = TALLY.replace("nothing yet", "none")
    events, _ = asked(home, fake_model, "change_app", id=app_id, description="Say none", code=newer)
    decide(home, dict(events)["proposal"])
    changed = next(i for i in page() if i["kind"] == "changed")
    assert (changed["title"], changed["undo"]["label"]) == ("Changed the Tally app", "Put back")
    assert apps.code(app_id) == newer
    ok(home.post(f"/v1/activity/{changed['id']}/undo", json={}), contract.ACTIVITY)
    assert apps.code(app_id) == TALLY  # the old program is back

    # Once the app was edited since, it can't be put back over that edit.
    events, _ = asked(home, fake_model, "change_app", id=app_id, description="Say none again", code=newer)
    decide(home, dict(events)["proposal"])
    again = next(i for i in page() if i["kind"] == "changed" and "undone_at" not in i)
    assert apps.change(app_id, newer.replace("none", "zero")).ok
    fails(home.post(f"/v1/activity/{again['id']}/undo", json={}), 409, "conflict")
    assert "zero" in apps.code(app_id)

    events, _ = asked(home, fake_model, "remove_app", id=app_id)
    decide(home, dict(events)["proposal"])
    removed = next(i for i in page() if i["kind"] == "removed")
    assert removed["title"] == "Removed the Tally app" and "undo" not in removed  # the card said it can't be undone


# --- apps go through the gate -----------------------------------------------------------------------------------


def test_opening_refreshing_and_pressing_an_app_pass_the_gate_as_app_run(home):
    state = home.app.state.june
    meta, _ = state.apps.create("Echo", "mist", ECHO, [])
    assert home.get(f"/v1/apps/{meta.id}").status_code == 200
    state.gate.sentinel.add_rule("app.run", meta.id, "deny")  # the owner turns running this one off
    for response in (home.get(f"/v1/apps/{meta.id}"), home.post(f"/v1/apps/{meta.id}/refresh"), home.post(f"/v1/apps/{meta.id}/actions/tap")):
        assert response.status_code == 409 and response.json()["error"]["code"] == "conflict"
    assert home.get("/v1/apps").status_code == 200  # the list runs nothing


def test_reading_the_code_of_an_app_taints_the_turn(home):
    state = home.app.state.june
    meta, _ = state.apps.create("Echo", "mist", ECHO, [])

    def use(**args):
        turn: dict = {}
        said, *_ = home.portal.call(state._use_tool, {"id": "c1", "function": {"name": "list_apps", "arguments": json.dumps(args)}}, "what they asked", None, turn)
        return said, state.gate.tainted(turn)

    said, tainted = use(id=meta.id)
    assert "Its code" in said and tainted  # a model wrote it, perhaps after reading outside text
    said, tainted = use()
    assert "Echo" in said and not tainted


def test_removing_a_made_app_by_undo_never_deletes_a_later_approved_edit(home, fake_model):
    apps = apps_of(home)
    events, _ = asked(home, fake_model, "make_app", **MAKE)
    decide(home, dict(events)["proposal"])
    app_id = home.get("/v1/apps").json()[0]["id"]
    made = next(i for i in home.get("/v1/activity").json()["items"] if i["kind"] == "made")
    events, _ = asked(home, fake_model, "change_app", id=app_id, description="Say none", code=TALLY.replace("nothing yet", "none"))
    decide(home, dict(events)["proposal"])
    fails(home.post(f"/v1/activity/{made['id']}/undo", json={}), 409, "conflict")
    assert app_id in apps.ids()  # the edit, and what it saved, are still there


def _cloud_edit(home):
    from june_server.apps import revision

    apps, state = apps_of(home), home.app.state.june
    meta, _ = apps.create("Tally", "sage", TALLY, ["money"], origin="home")  # written at home
    newer = TALLY.replace("nothing yet", "none")
    assert apps.change(meta.id, newer, origin="cloud").ok  # an approved edit by Claude
    state.suggestions.changed(meta, "A cloud edit", TALLY, revision(newer), meta.origin)  # what the tool records: the old origin, to restore
    return apps, state, meta, newer, home.get("/v1/activity").json()["items"][0]


def test_putting_an_app_back_restores_who_wrote_the_old_code(home, fake_model):
    apps, _, meta, _, entry = _cloud_edit(home)
    assert home.post(f"/v1/activity/{entry['id']}/undo", json={}).status_code == 200
    assert apps.code(meta.id) == TALLY and apps.meta(meta.id).origin == "home"  # back, and still home's: a cloud model can't see it


def test_putting_an_app_back_passes_the_gate_like_running_it(home, fake_model):
    apps, state, meta, newer, entry = _cloud_edit(home)
    state.gate.sentinel.add_rule("app.run", meta.id, "deny")  # the owner turned running this app off
    fails(home.post(f"/v1/activity/{entry['id']}/undo", json={}), 409, "conflict")
    assert apps.code(meta.id) == newer  # it didn't run


def test_june_making_or_changing_an_apps_code_is_one_kind_app_write(home, fake_model):
    # The contract's Autonomy table has one row, "Make and change her apps". `app.change` is what an installed app's
    # tool does in 0.11 (a grant may cover that), so June rewriting an app's code must never pass the gate as it.
    from june_server import gate, sentinel

    assert gate.TOOL_KINDS["make_app"] == gate.TOOL_KINDS["change_app"] == ("app.write",)
    assert sentinel.KINDS["app.write"].floor == "ask" and sentinel.KINDS["app.write"].default == "ask"
    state = home.app.state.june
    meta, _ = state.apps.create("Echo", "mist", ECHO, [])
    state.gate.sentinel.add_rule("app.write", "*", "deny")  # the owner turns June's app-writing off
    for tool, args in (("make_app", MAKE), ("change_app", {"id": meta.id, "description": "x", "code": ECHO.replace("runs:", "ran:")})):
        events, told = asked(home, fake_model, tool, **args)
        assert "proposal" not in dict(events) and not told.startswith(("It waits", "Waiting"))  # refused, not asked
    assert [m.title for m in apps_of(home).all()] == ["Echo"] and apps_of(home).code(meta.id) == ECHO

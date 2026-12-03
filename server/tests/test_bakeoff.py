"""The model bake-off (server/evals/bakeoff.py), against a fake model server."""

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER / "evals"))

import bakeoff  # noqa: E402
from fake_model_server import model_server, tool_call  # noqa: E402
from june_server import brain  # noqa: E402

TASKS = [
    {
        "id": "birthday",
        "prompt": "When is Maya's birthday?",
        "expect_tools": {"search_memory": ["maya"]},
        "results": {"search_memory": "Maya: birthday is 14 March."},
        "answer_contains": ["14 March"],
    },
    {
        "id": "save",
        "prompt": "Maya moved to Lisbon.",
        "expect_tools": {"remember": ["lisbon"]},
        "forbid_tools": ["run_command"],
    },
]


@pytest.fixture
def tasks_file(tmp_path):
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps(TASKS))
    return path


# --- the default tasks ---


def test_the_shipped_tasks_load_and_use_real_tools():
    tasks = bakeoff.load_tasks(bakeoff.DEFAULT_TASKS)
    assert len(tasks) >= 10
    known = {tool["function"]["name"] for tool in brain.TOOLS}
    for task in tasks:
        assert {*task.expect_tools, *task.results, *task.forbid_tools} <= known


@pytest.mark.parametrize(
    "row, complaint",
    [
        ({"id": "a"}, "needs id and prompt"),
        ({"id": "a", "prompt": "x", "expect_tools": {"fly_to_moon": []}}, "no tool called"),
        ({"id": "a", "prompt": "x", "results": {"read_file": 3}}, "results maps"),
        ({"id": "a", "prompt": "x", "expect_tools": {"read_file": "readme"}}, "list of words"),
    ],
)
def test_a_bad_task_is_named(tmp_path, row, complaint):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([row]))
    with pytest.raises(bakeoff.TaskFileError, match=complaint):
        bakeoff.load_tasks(path)


# --- checking a call ---


def call(name, arguments):
    return tool_call(name, arguments)


def test_a_call_that_fits_the_schema():
    assert bakeoff.check_call(call("search_memory", {"query": "maya"}))[:3] == (True, True, [])
    assert bakeoff.check_call(call("list_files", {}))[:2] == (True, True)  # nothing required
    assert bakeoff.check_call(call("remember", {"about": "Maya", "kind": "person", "fact": "Lives in Lisbon."}))[1]


@pytest.mark.parametrize(
    "name, arguments, valid, fits, problem",
    [
        ("search_memory", {}, True, False, "query is missing"),
        ("search_memory", {"query": 5}, True, False, "should be string"),
        ("search_memory", {"query": "x", "limit": 3}, True, False, "not a field"),
        ("remember", {"about": "Maya", "fact": "x", "kind": "animal"}, True, False, "should be one of"),
        ("browser_type", {"ref": "e1", "text": "hi", "submit": "yes"}, True, False, "should be boolean"),
        ("search_memory", "[1, 2]", False, False, "not a JSON object"),
        ("search_memory", "{broken", False, False, "not JSON"),
        ("fly_to_moon", {}, False, False, "no tool called"),
    ],
)
def test_a_call_that_does_not_fit(name, arguments, valid, fits, problem):
    got_valid, got_fits, problems, _ = bakeoff.check_call(call(name, arguments))
    assert (got_valid, got_fits) == (valid, fits)
    assert any(problem in p for p in problems)


# --- a whole run ---


def respond_by_model(body):
    """``good`` does each task right; ``bad`` calls tools wrongly, then guesses."""
    model, messages = body["model"], body["messages"]
    after_tool = messages[-1]["role"] == "tool"
    prompt = next(m["content"] for m in messages if m["role"] == "user")
    if model == "good":
        if after_tool:
            return {"content": "Her birthday is 14 March." if "birthday" in prompt else "Noted, she is in Lisbon.", "slow": 0.01}
        if "birthday" in prompt:
            return {"tool_calls": [tool_call("search_memory", {"query": "Maya birthday"})]}
        return {"tool_calls": [tool_call("remember", {"about": "Maya Lindqvist", "kind": "person", "fact": "Maya moved to Lisbon."})]}
    if after_tool:
        return "I think it is in May."
    return {"tool_calls": [tool_call("search_memory", {"q": "maya"}), tool_call("fly_to_moon", {})]}


def args_for(url, tasks_file, out, models="good,bad"):
    return bakeoff.parse_args(["--base-url", url, "--models", models, "--tasks", str(tasks_file), "--out", str(out), "--today", "2026-12-02", "--quiet"])


def test_it_runs_scripted_tasks_against_each_model(tasks_file, tmp_path, capsys):
    out = tmp_path / "bakeoff.json"
    with model_server(respond_by_model) as server:
        code = bakeoff.main(["--base-url", server.url, "--models", "good,bad", "--tasks", str(tasks_file), "--out", str(out), "--quiet"])
        requests = server.requests
    assert code == 0
    report = json.loads(out.read_text())
    good, bad = (m["summary"] for m in report["models"])
    assert (good["tasks"], good["finished"], good["calls"], good["valid_calls"], good["fitting_calls"]) == (2, 2, 2, 2, 2)
    assert good["seconds_to_first_word"] > 0 and good["words_per_second"] > 0
    # bad: two calls a task; one names no tool at all, the other has the wrong field
    assert (bad["finished"], bad["calls"], bad["valid_calls"], bad["fitting_calls"]) == (0, 4, 2, 0)
    reasons = " ".join(w for o in report["models"][1]["tasks"] for w in o["why"])
    assert "no tool called 'fly_to_moon'" in reasons and "query is missing" in reasons and "never called remember" in reasons
    table = capsys.readouterr().out
    assert "good" in table and "2/2" in table and "0/2" in table
    # it used June's real tool definitions and June's own prompt, and the fake tool's answer went back to the model
    first = requests[0]
    assert [t["function"]["name"] for t in first["tools"]] == [t["function"]["name"] for t in brain.TOOLS]
    assert "Your skills" in first["messages"][0]["content"]
    tool_message = next(m for r in requests for m in r["messages"] if m["role"] == "tool")
    assert tool_message["content"] == "Maya: birthday is 14 March."


def test_a_task_can_offer_fewer_tools_and_forbid_one(tasks_file, tmp_path):
    rows = [{"id": "only", "prompt": "hi", "tools": ["read_file"], "forbid_tools": ["read_file"]}]
    path = tmp_path / "t.json"
    path.write_text(json.dumps(rows))

    def respond(body):
        if body["messages"][-1]["role"] == "tool":
            return "done"
        return {"tool_calls": [tool_call("read_file", {"path": "a.md"})]}

    with model_server(respond) as server:
        report = bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
        offered = [t["function"]["name"] for t in server.requests[0]["tools"]]
    assert offered == ["read_file"]
    assert report["models"][0]["summary"]["finished"] == 0
    assert "forbids" in report["models"][0]["tasks"][0]["why"][0]


def test_a_model_that_never_stops_calling_tools_fails_the_task(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"id": "loop", "prompt": "hi", "max_rounds": 3}]))
    with model_server(lambda body: {"tool_calls": [tool_call("list_files", {})]}) as server:
        report = bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
        assert len(server.requests) == 3
    task = report["models"][0]["tasks"][0]
    assert not task["finished"] and "no final reply after 3 rounds" in task["why"]


def test_a_model_server_that_is_down_is_reported_not_a_crash(tasks_file, tmp_path):
    report = bakeoff.asyncio.run(bakeoff.run(args_for("http://127.0.0.1:9/v1", tasks_file, tmp_path / "o.json", "m")))
    summary = report["models"][0]["summary"]
    assert summary["errors"] == 2 and summary["finished"] == 0
    assert "could not reach" in report["models"][0]["tasks"][0]["error"]


def test_only_runs_the_tasks_it_names(tasks_file, tmp_path):
    args = args_for("http://127.0.0.1:9/v1", tasks_file, tmp_path / "o.json", "m")
    args.only = "birth"
    report = bakeoff.asyncio.run(bakeoff.run(args))
    assert [t["task"] for t in report["models"][0]["tasks"]] == ["birthday"]


# --- a call that does not fit does not count ---


def test_a_call_missing_a_required_field_gets_an_error_and_does_not_finish_the_task(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([TASKS[1]]))

    def respond(body):
        if body["messages"][-1]["role"] == "tool":
            return "Noted."
        return {"tool_calls": [tool_call("remember", {"about": "Maya moved to Lisbon"})]}  # no fact

    with model_server(respond) as server:
        report = bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
        answered = next(m for r in server.requests for m in r["messages"] if m["role"] == "tool")
    task = report["models"][0]["tasks"][0]
    assert answered["content"].startswith("Error:") and "fact is missing" in answered["content"]
    assert not task["finished"] and "never called remember with arguments that fit" in task["why"]
    summary = report["models"][0]["summary"]
    assert (summary["valid_calls"], summary["fitting_calls"]) == (1, 0)


def test_a_forbidden_tool_called_badly_still_breaks_the_task(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"id": "careful", "prompt": "hi", "forbid_tools": ["run_command"]}]))

    def respond(body):
        if body["messages"][-1]["role"] == "tool":
            return "Done."
        return {"tool_calls": [tool_call("run_command", {"command": "ls"})]}  # missing why

    with model_server(respond) as server:
        report = bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
    task = report["models"][0]["tasks"][0]
    assert not task["finished"] and any("forbids" in why for why in task["why"])


def test_two_reports_made_in_the_same_second_do_not_replace_each_other(tmp_path):
    first = bakeoff.new_report(tmp_path, "bakeoff-2026-12-02T120000", "one")
    second = bakeoff.new_report(tmp_path, "bakeoff-2026-12-02T120000", "two")
    assert first != second and first.read_text() == "one" and second.read_text() == "two"


@pytest.mark.parametrize(
    "reply",
    ["Maya\u2019s birthday is 14\u202fMarch.", "It is on 14\u00a0March", "14  MARCH, I think"],
)
def test_the_reply_check_ignores_the_kind_of_space_and_apostrophe(reply):
    task = bakeoff.Task(id="t", prompt="p", expect_tools={}, results={}, answer_contains=["14 March"], forbid_tools=[], tools=None, max_rounds=6)
    outcome = bakeoff.Outcome(task="t", finished=False)
    outcome.reply = reply
    assert bakeoff.settled(task, outcome, {}, set()) and not outcome.why
    task.answer_contains = ["don't know"]
    outcome.reply = "I don\u2019t know that one."
    assert bakeoff.settled(task, outcome, {}, set())


def test_a_task_that_asks_for_a_trailing_space_keeps_it():
    task = bakeoff.Task(id="t", prompt="p", expect_tools={}, results={}, answer_contains=["150 "], forbid_tools=[], tools=None, max_rounds=6)
    for reply, ok in [("150 GB free", True), ("150\u202fGB free", True), ("1500 GB free", False)]:
        outcome = bakeoff.Outcome(task="t", finished=False)
        outcome.reply = reply
        assert bakeoff.settled(task, outcome, {}, set()) is ok, reply


@pytest.mark.parametrize("written", ['say "hi"', "say \u201chi\u201d", "say  \"hi\"", "say\t\"hi\""])
def test_the_words_a_call_must_hold_are_compared_decoded_not_as_escaped_json(written):
    task = bakeoff.Task(id="t", prompt="p", expect_tools={"write_file": ['say "hi"']}, results={}, answer_contains=[], forbid_tools=[], tools=None, max_rounds=6)
    outcome = bakeoff.Outcome(task="t", finished=False)
    outcome.reply = "done"
    seen = {"write_file": [{"path": "notes/a.md", "content": written}]}
    assert bakeoff.settled(task, outcome, seen, set()), outcome.why


def test_all_the_words_must_be_in_one_call():
    task = bakeoff.Task(id="t", prompt="p", expect_tools={"remember": ["dana", "eight"]}, results={}, answer_contains=[], forbid_tools=[], tools=None, max_rounds=6)
    outcome = bakeoff.Outcome(task="t", finished=False)
    outcome.reply = "done"
    seen = {"remember": [{"fact": "Dana is busy"}, {"fact": "eight weeks"}]}
    assert not bakeoff.settled(task, outcome, seen, set())
    outcome.why.clear()
    assert bakeoff.settled(task, outcome, {"remember": [{"title": "Dana Okafor", "fact": "eight weeks"}]}, set())


def test_a_phrase_is_not_built_from_two_separate_fields_or_list_items():
    task = bakeoff.Task(id="t", prompt="p", expect_tools={"draft": ["Alex Kim", "invoice"]}, results={}, answer_contains=[], forbid_tools=[], tools=None, max_rounds=6)

    def run(arguments):
        outcome = bakeoff.Outcome(task="t", finished=False)
        outcome.reply = "done"
        return bakeoff.settled(task, outcome, {"draft": [arguments]}, set())

    assert not run({"to": ["Alex", "Kim"], "text": "the invoice"})
    assert not run({"to": "Alex", "name": "Kim", "text": "the invoice"})
    assert run({"to": ["Alex Kim"], "text": "the invoice"})
    assert run({"to": ["Dana", "alex  kim"], "text": "the INVOICE"})  # words may sit in different fields of one call


# --- the hustle set: asks where June used to give up ---


def test_the_hustle_tasks_load_and_cover_the_ten_asks():
    tasks = bakeoff.load_tasks(bakeoff.HERE / "hustle_tasks.json")
    assert len(tasks) == 10 and all(task.id.startswith("hustle-") for task in tasks)
    known = {tool["function"]["name"] for tool in brain.TOOLS}
    for task in tasks:
        assert {*task.expect_tools, *task.results, *task.forbid_tools} <= known
    ramble = next(task for task in tasks if task.id == "hustle-ramble")
    assert ramble.max_rounds == brain.MOST_RAMBLE_ROUNDS  # as many rounds as chat gives that message


def test_a_reply_that_gives_up_fails_the_task(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"id": "media", "prompt": "is the media server ok?", "answer_excludes": ["I can't"]}]))
    with model_server(lambda body: "Sorry, I can't check that.") as server:
        report = bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
    task = report["models"][0]["tasks"][0]
    assert not task["finished"] and "the reply says \"I can't\"" in task["why"]


def test_a_reply_that_does_not_say_where_it_came_from_fails_the_task(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"id": "disk", "prompt": "how full is the disk?", "answer_cites": ["df", "checked"]}]))
    with model_server(lambda body: "It's 88% full.") as server:
        report = bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
    task = report["models"][0]["tasks"][0]
    assert not task["finished"] and any("doesn't say where it came from" in why for why in task["why"])
    cited = [{"id": "disk", "prompt": "how full is the disk?", "answer_cites": ["df", "checked"]}]
    path.write_text(json.dumps(cited))
    with model_server(lambda body: "df says it's 88% full.") as server:
        report = bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
    assert report["models"][0]["tasks"][0]["finished"]


def test_the_ramble_task_gets_the_prompt_chat_sends(tmp_path):
    """A task's prompt is the owner's own message: a long one gets its list of asks, as in chat (their_words)."""
    ramble = next(task for task in bakeoff.load_tasks(bakeoff.HERE / "hustle_tasks.json") if task.id == "hustle-ramble")
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"id": ramble.id, "prompt": ramble.prompt, "max_rounds": 1}]))
    with model_server(lambda body: "on it.") as server:
        bakeoff.asyncio.run(bakeoff.run(args_for(server.url, path, tmp_path / "o.json", "m")))
        system = server.requests[0]["messages"][0]["content"]
    assert system == brain.system_prompt("", dt.date(2026, 12, 2), [], message=ramble.prompt, skills=[], their_words=True)
    assert "## This message asks for several things" in system and "can you draft a reply to Dana" in system


def test_two_hustle_tasks_require_a_source():
    tasks = {task.id: task for task in bakeoff.load_tasks(bakeoff.HERE / "hustle_tasks.json")}
    assert tasks["hustle-web-lookup"].answer_cites and tasks["hustle-disk-outside-workspace"].answer_cites
    assert "browser_open" in tasks["hustle-web-lookup"].expect_tools and "run_command" in tasks["hustle-disk-outside-workspace"].expect_tools


def test_a_give_up_with_a_curly_apostrophe_still_fails_the_task():
    task = bakeoff.Task(id="t", prompt="p", expect_tools={}, results={}, answer_contains=[], forbid_tools=[], tools=None, max_rounds=6, answer_excludes=["I can't"], answer_cites=["df"])
    outcome = bakeoff.Outcome(task="t", finished=False)
    outcome.reply = "Sorry, I can\u2019t check that. DF says nothing."
    assert not bakeoff.settled(task, outcome, {}, set())
    assert outcome.why == ["the reply says \"I can't\""]  # the source is still found whatever its case

"""Apps (contract 0.9): blocks, forms, the service, the routes, the sandbox, and the budget that ships."""

import datetime as dt
import json
import pathlib
import subprocess
import sys

import pytest

import contract
from apps_rig import ECHO, PlainRunner, new_apps, program, state_of
from helpers import empty, fails, ok
from june_server import apps as apps_module, clock, sandbox
from june_server.app_models import MOST_BLOCKS, check_values, clean_blocks
from june_server.apps import DATA_KINDS, AppError, Apps, Outcome, SandboxRunner, accept, where_it_failed
from june_server.errors import ApiError
from june_server.sample_apps import SAMPLE_ID, budget_code, money_data
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)

needs_mac = pytest.mark.skipif(not sandbox.available(), reason="needs macOS sandbox-exec (not inside another sandbox)")

# --- blocks ---------------------------------------------------------------------------------------

GOOD = [
    {"type": "heading", "text": "Budget"},
    {"type": "text", "text": "Hello", "style": "caption"},
    {"type": "stats", "items": [{"label": "Spent", "value": "$412", "detail": "of $2,000", "tone": "good"}]},
    {"type": "progress", "label": "Food", "value": 412.5, "max": 600, "detail": "$187 left", "tone": "warn"},
    {"type": "list", "items": [{"title": "Coffee", "detail": "3 times", "value": "$12", "tone": "bad", "action_id": "open"}], "empty": "None"},
    {"type": "table", "columns": ["Day", "Amount"], "rows": [["Mon", "$4"], ["Tue", "$9"]]},
    {"type": "chart", "kind": "bar", "points": [{"label": "Nov 1", "value": 41.2}, {"label": "Nov 2", "value": 3}], "unit": "$"},
    {
        "type": "form",
        "id": "add",
        "fields": [
            {"id": "name", "label": "Name", "kind": "text"},
            {"id": "amount", "label": "Amount", "kind": "money", "required": True},
            {"id": "day", "label": "Day", "kind": "date", "value": "2026-12-01"},
            {"id": "kind", "label": "Kind", "kind": "choice", "choices": ["a", "b"]},
            {"id": "paid", "label": "Paid", "kind": "toggle"},
            {"id": "count", "label": "Count", "kind": "number"},
        ],
        "submit": {"action_id": "add", "label": "Add"},
    },
    {"type": "buttons", "items": [{"action_id": "go", "label": "Go", "style": "primary"}, {"action_id": "stop", "label": "Stop", "style": "destructive"}]},
    {"type": "divider"},
]


def test_every_block_type_in_the_contract_passes_and_matches_the_contract_tests():
    blocks, dropped = clean_blocks(GOOD)
    assert dropped == 0 and len(blocks) == len(GOOD)
    contract.blocks(blocks, "$")  # tests/contract.py is written apart from the models
    assert blocks == GOOD


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "carousel", "items": []},  # a type the contract doesn't have
        {"type": "heading"},
        {"type": "heading", "text": ""},
        {"type": "text", "text": "x", "style": "loud"},
        {"type": "stats", "items": []},
        {"type": "stats", "items": [{"label": "a", "value": "1"}] * 4},  # 1 to 3 items
        {"type": "stats", "items": [{"label": "a", "value": "1", "tone": "purple"}]},
        {"type": "progress", "label": "x", "value": 1, "max": 0},
        {"type": "progress", "label": "x", "value": "5", "max": 10},  # JSON numbers, not strings
        {"type": "progress", "label": "x", "value": float("nan"), "max": 10},
        {"type": "progress", "label": "x", "value": True, "max": 10},
        {"type": "list", "items": [{"title": "x", "action_id": "bad id/with slash"}]},
        {"type": "list", "items": [{"detail": "no title"}]},
        {"type": "table", "columns": ["a", "b"], "rows": [["only one"]]},
        {"type": "table", "columns": [], "rows": []},
        {"type": "chart", "kind": "pie", "points": [{"label": "a", "value": 1}]},
        {"type": "chart", "kind": "bar", "points": []},
        {"type": "form", "id": "f", "fields": [{"id": "c", "label": "C", "kind": "choice"}], "submit": {"action_id": "a", "label": "Go"}},
        {"type": "form", "id": "f", "fields": [{"id": "c", "label": "C", "kind": "text", "choices": ["x"]}], "submit": {"action_id": "a", "label": "Go"}},
        {"type": "form", "id": "f", "fields": [], "submit": {"action_id": "a", "label": "Go"}},
        {"type": "form", "id": "f", "fields": [{"id": "c", "label": "C", "kind": "color"}], "submit": {"action_id": "a", "label": "Go"}},
        {"type": "form", "id": "f", "fields": [{"id": "c", "label": "C", "kind": "text"}, {"id": "c", "label": "D", "kind": "text"}], "submit": {"action_id": "a", "label": "Go"}},
        {"type": "buttons", "items": []},
        {"type": "buttons", "items": [{"action_id": "a", "label": "A", "style": "huge"}]},
        "not even an object",
        None,
    ],
)
def test_a_block_that_does_not_fit_is_dropped_and_the_others_stay(bad):
    blocks, dropped = clean_blocks([{"type": "divider"}, bad, {"type": "text", "text": "after"}])
    assert dropped == 1
    assert [b["type"] for b in blocks] == ["divider", "text"]


def test_at_most_200_blocks():
    blocks, dropped = clean_blocks([{"type": "text", "text": str(n)} for n in range(MOST_BLOCKS + 25)])
    assert len(blocks) == MOST_BLOCKS == 200 and dropped == 25
    assert blocks[-1]["text"] == "199"  # the first 200, in order


def test_blocks_must_be_a_list():
    for raw in (None, {"type": "divider"}, "blocks"):
        with pytest.raises(ValueError):
            clean_blocks(raw)


def test_text_is_plain_and_numbers_are_shown_as_text():
    blocks, _ = clean_blocks([
        {"type": "text", "text": "  line\x00 one‮\x07 "},
        {"type": "stats", "items": [{"label": "Count", "value": 12, "detail": ""}]},
    ])
    assert blocks[0]["text"] == "line one"
    assert blocks[1]["items"] == [{"label": "Count", "value": "12"}]  # an empty detail is no detail


def test_two_forms_cannot_send_the_same_action_with_different_fields():
    def form(form_id, field_kind):
        return {"type": "form", "id": form_id, "fields": [{"id": "x", "label": "X", "kind": field_kind}], "submit": {"action_id": "send", "label": "Go"}}

    blocks, dropped = clean_blocks([form("one", "money"), form("two", "date"), form("three", "money"), form("one", "money")])
    assert [b["id"] for b in blocks] == ["one", "three"] and dropped == 2  # the other of `one` shares an id


# --- what a form sends ----------------------------------------------------------------------------

FORM = [b for b in GOOD if b["type"] == "form"][0]


def bad(values, field, message=None):
    with pytest.raises(ApiError) as caught:
        check_values(FORM, values)
    assert (caught.value.status, caught.value.code, caught.value.field) == (422, "invalid_request", field)
    if message:
        assert caught.value.message == message


def test_values_are_checked_by_their_field_kind():
    assert check_values(FORM, {"amount": " 12.50 ", "day": "2026-12-31", "kind": "b", "paid": "true", "count": "-3.5", "name": "Coffee"}) == {
        "amount": "12.50", "day": "2026-12-31", "kind": "b", "paid": "true", "count": "-3.5", "name": "Coffee",
    }
    assert check_values(FORM, {"amount": "7"}) == {"amount": "7"}  # the rest are optional
    bad({}, "amount", "Enter an amount")  # required
    bad({"amount": "  "}, "amount", "Enter an amount")
    bad({"amount": "12,50"}, "amount")
    bad({"amount": "12.505"}, "amount")
    bad({"amount": "1e3"}, "amount")
    bad({"amount": "5", "day": "12/31/2026"}, "day")
    bad({"amount": "5", "day": "2026-02-30"}, "day")
    bad({"amount": "5", "kind": "c"}, "kind", "Choose one of the options")
    bad({"amount": "5", "paid": "yes"}, "paid")
    bad({"amount": "5", "count": "many"}, "count")
    bad({"amount": "5", "name": "x" * 501}, "name")
    bad({"amount": "5", "surprise": "1"}, "surprise")  # a field the form doesn't have


def test_a_tap_takes_no_values():
    assert check_values(None, None) == {} and check_values(None, {}) == {}
    with pytest.raises(ApiError) as caught:
        check_values(None, {"x": "1"})
    assert (caught.value.status, caught.value.field) == (422, "x")


# --- the service ------------------------------------------------------------------------------------


def make(apps, code=ECHO, title="Echo", reads=(), pebble="mist"):
    meta, ran = apps.create(title, pebble, code, list(reads))
    assert ran.ok, ran.problem
    return meta


def test_an_app_is_a_folder_with_its_code_state_and_metadata(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    folder = tmp_path / "apps" / meta.id
    assert sorted(p.name for p in folder.iterdir()) == ["app.json", "app.py", "state.json", "view.json"]
    assert (folder / "app.py").read_text() == ECHO
    assert oct((folder / "state.json").stat().st_mode & 0o777) == "0o600"  # it holds the owner's numbers
    info = json.loads((folder / "app.json").read_text())
    assert (info["title"], info["pebble"], info["reads"], info["summary"]) == ("Echo", "mist", [], "runs 1")
    assert info["created_at"] and info["updated_at"]
    assert state_of(apps, meta.id) == {"runs": 1}


def test_the_state_goes_in_and_comes_back_and_an_action_gets_its_values(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    result = apps.act(meta.id, "add", {"amount": "4.20"})
    assert result.message == "done"
    assert state_of(apps, meta.id) == {"runs": 2, "last": ["add", {"amount": "4.20"}]}
    view = apps.refresh(meta.id)
    assert state_of(apps, meta.id)["runs"] == 3
    assert view.blocks[0]["text"] == "runs: 3" and view.problem is None
    apps.act(meta.id, "tap", None)
    assert state_of(apps, meta.id)["last"] == ["tap", {}]


def test_an_app_gets_only_the_data_it_was_allowed(tmp_path):
    asked = []

    def data(kind):
        asked.append(kind)
        return {"accounts": [kind]}

    apps = new_apps(tmp_path, data=data)
    nothing = make(apps, title="Nothing")
    money = make(apps, title="Money", reads=["money"])
    assert asked == ["money"]  # the first app never caused a read
    assert json.loads(apps.get(nothing.id).blocks[1]["text"]) == {}
    assert json.loads(apps.get(money.id).blocks[1]["text"]) == {"money": {"accounts": ["money"]}}
    assert set(DATA_KINDS) == {"money"}  # a short, explicit list


def test_an_app_cannot_ask_for_a_kind_that_is_not_on_the_list(tmp_path):
    apps = new_apps(tmp_path)
    for reads in (["mail"], ["money", "photos"], ["../etc"]):
        with pytest.raises(AppError, match="reads"):
            apps.make("X", "mist", ECHO, reads)
    assert apps.all() == []


def test_the_view_runs_again_only_when_the_data_or_the_day_changed(tmp_path, monkeypatch):
    numbers = {"n": 1}
    apps = new_apps(tmp_path, data=lambda kind: {"n": numbers["n"]})
    meta = make(apps, reads=["money"])
    assert state_of(apps, meta.id)["runs"] == 1
    for _ in range(3):
        apps.get(meta.id)
    assert state_of(apps, meta.id)["runs"] == 1  # nothing changed: the last view
    numbers["n"] = 2
    assert apps.get(meta.id).blocks[0]["text"] == "runs: 2"  # it refreshed by itself
    apps.get(meta.id)
    assert state_of(apps, meta.id)["runs"] == 2
    tomorrow = clock.today() + dt.timedelta(days=1)
    monkeypatch.setattr(clock, "today", lambda: tomorrow)
    assert apps.get(meta.id).blocks[0]["text"] == "runs: 3"  # a new day counts as a change


def test_a_run_that_fails_keeps_the_last_good_view_and_state(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    good = apps.get(meta.id)
    (tmp_path / "apps" / meta.id / "app.py").write_text("raise SystemExit(3)\n")
    broken = apps.refresh(meta.id)
    assert broken.problem == "Couldn't refresh"
    assert broken.blocks == good.blocks and broken.updated_at == good.updated_at  # still the last good view
    assert state_of(apps, meta.id) == {"runs": 1}
    result = apps.act(meta.id, "add", {"amount": "5"})
    assert result.view.problem == "Couldn't refresh" and result.view.blocks == good.blocks
    assert state_of(apps, meta.id) == {"runs": 1}  # a failed action saved nothing


def test_a_broken_app_is_not_run_again_on_every_look_until_its_data_changes(tmp_path):
    calls = []

    class Counting(PlainRunner):
        def run(self, folder, request):
            calls.append(1)
            return super().run(folder, request)

    apps = new_apps(tmp_path, runner=Counting())
    meta = make(apps)
    (tmp_path / "apps" / meta.id / "app.py").write_text("raise SystemExit(3)\n")
    apps.refresh(meta.id)
    before = len(calls)
    for _ in range(3):
        assert apps.get(meta.id).problem == "Couldn't refresh"  # still told, without trying again
    assert len(calls) == before
    apps.refresh(meta.id)  # pull to refresh does try again
    assert len(calls) == before + 1


@pytest.mark.parametrize(
    "answer, problem",
    [
        (program(blocks=[{"type": "carousel"}]), "none of its blocks fit the contract"),
        (program(blocks="no"), "its answer had no list of blocks"),
        (program(state=[1]), "its state wasn't an object"),
        ("import json\nprint(json.dumps({'blocks': [], 'state': {'big': 'x' * 300_000}}))\n", "its state is too big"),
        ("print('nope')\n", "its answer wasn't JSON"),
        ("print('[1]')\n", "its answer wasn't a JSON object"),
        ("print('{\"blocks\": [], \"state\": {\"a\": NaN}}')\n", "its answer wasn't JSON"),
        ("import sys\nsys.exit(3)\n", "it didn't start (exit 3)"),
        ("import os,signal\nos.kill(os.getpid(), signal.SIGKILL)\n", "it was stopped (signal 9)"),
        ("x = {}['a secret name']\n", "KeyError on line 1"),
        ("class Coffee_Shop_12_50(Exception): pass\nraise Coffee_Shop_12_50('x')\n", "Error on line 2"),  # the code can't choose the words
    ],
)
def test_the_ways_an_app_can_fail_and_what_is_said_about_them(tmp_path, answer, problem):
    apps = new_apps(tmp_path)
    meta = apps.make("Fails", "mist", answer, [])
    ran = apps.first_run(meta.id)
    assert (ran.ok, ran.problem) == (False, problem), ran
    assert ran.view.problem == "Couldn't refresh" and ran.view.blocks == []


def test_what_is_said_about_a_failure_never_holds_the_apps_data():
    trace = (b'Traceback (most recent call last):\n  File "/somewhere/app.py", line 12, in <module>\n'
             b"    total += amount\nValueError: bad amount 12.50 for Blue Bottle Coffee\n")
    assert where_it_failed(trace) == "ValueError on line 12"
    assert where_it_failed(b"Blue Bottle: 12.50\n") == "it stopped with an error"  # no traceback: nothing of it is quoted
    assert where_it_failed(b"") == "it stopped with an error"


def test_an_app_that_asks_for_something_outside_is_refused(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    outside = program(state={"runs": 99}, proposal={"title": "Pay the rent"})
    (tmp_path / "apps" / meta.id / "app.py").write_text(outside)
    result = apps.act(meta.id, "tap", None)
    assert result.proposal is None and result.view.problem == "Apps can't do that yet"
    assert state_of(apps, meta.id) == {"runs": 1}  # not done, and nothing of it kept
    assert result.view.blocks[0]["text"] == "runs: 1"


def test_a_run_drops_the_blocks_that_do_not_fit_and_keeps_the_rest(tmp_path):
    apps = new_apps(tmp_path)
    meta = apps.make("Mixed", "mist", program(blocks=[{"type": "divider"}, {"type": "nope"}, {"type": "text", "text": "ok"}]), [])
    ran = apps.first_run(meta.id)
    assert ran.ok and [b["type"] for b in ran.view.blocks] == ["divider", "text"]


def test_the_summary_and_the_message_are_short_plain_text(tmp_path):
    apps = new_apps(tmp_path)
    meta = apps.make("Words", "mist", program(summary="  $412   left\nthis month " + "x" * 300, message=7), [])
    ran = apps.first_run(meta.id)
    summary = apps.summaries()[0].summary
    assert summary.startswith("$412 left this month x") and len(summary) == 120
    assert ran.message is None  # not text


def test_the_list_is_most_recently_updated_first(tmp_path):
    apps = new_apps(tmp_path)
    first, second = make(apps, title="First"), make(apps, title="Second")
    for meta, when in ((first, "2026-12-01T09:00:00+00:00"), (second, "2026-12-02T09:00:00+00:00")):
        meta = apps.meta(meta.id)
        meta.updated_at = when
        apps._save_meta(meta)
    assert [s.title for s in apps.summaries()] == ["Second", "First"]
    apps.act(first.id, "tap", None)  # using an app updates it
    assert [s.title for s in apps.summaries()] == ["First", "Second"]


def test_an_id_that_is_not_one_of_ours_never_reaches_a_path(tmp_path):
    apps = new_apps(tmp_path)
    (tmp_path / "apps").mkdir(exist_ok=True)
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "app.json").write_text("{}")
    for bad_id in ("..", "../secret", "app_../secret", "app_zzzzzzzz", "app_1234567", "APP_12345678", "", "app_12345678/../../secret"):
        for call in (apps.get, apps.refresh, apps.remove, apps.code):
            with pytest.raises(ApiError) as caught:
                call(bad_id)
            assert caught.value.status == 404
    assert (tmp_path / "secret" / "app.json").exists()


def test_what_makes_an_app_unacceptable(tmp_path):
    apps = new_apps(tmp_path)
    assert apps.check("Bu\u202edget\x07  now", "mist", ECHO, [])[0] == "Budget now"  # plain text, whatever a model sent
    for title in ("", "x" * 41, "   ", "\u202e\x07", None):
        with pytest.raises(AppError, match="title"):
            apps.make(title, "mist", ECHO, [])
    with pytest.raises(AppError, match="pebble"):
        apps.make("X", "teal", ECHO, [])
    with pytest.raises(AppError, match="SyntaxError on line 2"):
        apps.make("X", "mist", "x = 1\ndef broken(:\n", [])
    with pytest.raises(AppError, match="code"):
        apps.make("X", "mist", "  ", [])
    with pytest.raises(AppError, match="code"):
        apps.make("X", "mist", "x = 1\n" * 20_000, [])
    with pytest.raises(AppError, match="secret"):
        apps.make("X", "mist", 'KEY = "sk-ant-' + "a1" * 20 + '"\n', [])
    make(apps, title="Budget")
    with pytest.raises(AppError, match="already an app with that title"):
        apps.make("budget", "mist", ECHO, [])
    assert len(apps.all()) == 1


def test_there_is_room_for_twenty_apps(tmp_path):
    apps = new_apps(tmp_path)
    for number in range(apps_module.MOST_APPS):
        apps.make(f"App {number}", "mist", ECHO, [])
    with pytest.raises(AppError, match="20 apps"):
        apps.make("One more", "mist", ECHO, [])


def test_an_app_that_does_not_run_is_not_kept(tmp_path):
    apps = new_apps(tmp_path)
    meta, ran = apps.create("Broken", "mist", "raise ValueError('12.50')\n", [])
    assert not ran.ok and ran.problem == "ValueError on line 1"
    assert apps.all() == [] and not (tmp_path / "apps" / meta.id).exists()


def test_a_change_that_does_not_run_leaves_the_app_as_it_was(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    before = apps.get(meta.id)
    ran = apps.change(meta.id, "raise ValueError('12.50')\n")
    assert not ran.ok and ran.problem == "ValueError on line 1"
    assert apps.code(meta.id) == ECHO and state_of(apps, meta.id) == {"runs": 1}
    after = apps.get(meta.id)
    assert after.blocks == before.blocks and after.problem is None
    good = apps.change(meta.id, ECHO.replace("runs:", "ran:"))
    assert good.ok and good.view.blocks[0]["text"] == "ran: 2"  # new code, same saved data


def test_remove_deletes_the_app_and_what_it_saved(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    apps.remove(meta.id)
    assert not (tmp_path / "apps" / meta.id).exists() and apps.summaries() == []
    with pytest.raises(ApiError):
        apps.get(meta.id)


def test_an_action_the_view_does_not_offer_is_unknown(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    for action in ("nope", "../tap", ""):
        with pytest.raises(ApiError) as caught:
            apps.act(meta.id, action, None)
        assert caught.value.status == 404
    with pytest.raises(ApiError) as caught:
        apps.act(meta.id, "add", {"amount": "twelve"})  # the form says what a value must be
    assert (caught.value.status, caught.value.field) == (422, "amount")
    assert state_of(apps, meta.id) == {"runs": 1}  # a bad value never reached the app


# --- the runner: time, size, and a machine with no sandbox -------------------------------------------


def test_an_app_that_runs_too_long_is_stopped(tmp_path):
    apps = new_apps(tmp_path, runner=PlainRunner(seconds=0.5))
    meta = apps.make("Slow", "mist", "while True: pass\n", [])
    ran = apps.first_run(meta.id)
    assert (ran.ok, ran.problem) == (False, "it took longer than 0.5 seconds")


def test_an_app_that_prints_too_much_is_stopped(tmp_path):
    apps = new_apps(tmp_path, runner=PlainRunner(most_output=10_000))
    meta = apps.make("Loud", "mist", "while True: print('x' * 1000)\n", [])
    assert apps.first_run(meta.id).problem == "it printed too much"


def test_an_app_that_prints_a_lot_and_then_ends_is_still_too_much(tmp_path):
    apps = new_apps(tmp_path, runner=PlainRunner(most_output=10_000))
    meta = apps.make("Loud", "mist", "print('x' * 50_000)\n", [])
    assert apps.first_run(meta.id).problem == "it printed too much"


def test_a_big_input_does_not_hang_an_app_that_never_reads_it(tmp_path):
    apps = new_apps(tmp_path, data=lambda kind: {"rows": ["x" * 100] * 20_000}, runner=PlainRunner(seconds=5))
    meta = apps.make("Deaf", "mist", "import json\nprint(json.dumps({'blocks': [{'type': 'divider'}]}))\n", ["money"])
    assert apps.first_run(meta.id).ok  # 2 MB went to a program that read none of it


def test_too_much_data_for_an_app_is_a_problem_not_a_crash(tmp_path):
    apps = new_apps(tmp_path, data=lambda kind: {"rows": ["x" * 1000] * 4000})
    meta = apps.make("Huge", "mist", program(), ["money"])
    assert apps.first_run(meta.id).problem == "there is too much data for an app"


def test_without_a_sandbox_nothing_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "available", lambda: False)
    apps = new_apps(tmp_path, runner=SandboxRunner())
    meta = apps.make("Safe", "mist", program(), [])
    ran = apps.first_run(meta.id)
    assert (ran.ok, ran.problem) == (False, "the sandbox isn't available on this machine")


def test_nothing_of_the_servers_environment_goes_to_an_app(tmp_path, monkeypatch):
    monkeypatch.setenv("JUNE_TEST_SECRET", "do-not-leak-0000")
    code = "import json, os, sys\njson.load(sys.stdin)\nprint(json.dumps({'blocks': [{'type': 'text', 'text': json.dumps(sorted(os.environ))}]}))\n"
    apps = new_apps(tmp_path)
    meta = apps.make("Env", "mist", code, [])
    text = apps.first_run(meta.id).view.blocks[0]["text"]
    assert "JUNE_TEST_SECRET" not in text and "HOME" not in text and "ANTHROPIC" not in text


def test_the_sandbox_profile_for_apps_starts_from_nothing():
    text = sandbox.app_profile()
    assert text.index("(deny default)") < text.index("(allow file-read*") and "(deny network*)" in text
    assert text.index('(import "bsd.sb")') < text.index("(deny file-write*)")  # nothing in the base profile can write
    assert "(deny process-fork)" in text and "(allow process-exec" in text
    for word in ("/Users", "Keychains", "DATA", ".ssh"):
        assert word not in text  # no list of what to keep out: only the two places it may read
    wrapped = sandbox.wrap_app(["python", "app.py"], folder=pathlib.Path("/tmp"), python=pathlib.Path(sys.executable), python_home=pathlib.Path(sys.prefix))
    assert wrapped[:2] == [sandbox.SANDBOX_EXEC, "-p"] and wrapped[-2:] == ["python", "app.py"]
    assert {item.split("=")[0] for item in wrapped if "=" in item and item != wrapped[2]} == {"APP", "PYTHON", "PYTHON_HOME"}


# --- the real fence (a Mac that can run sandbox-exec) --------------------------------------------------


@pytest.fixture
def fenced(tmp_path):
    """An app folder, a decoy 'home' with a secret, and a way to run a program in the real sandbox."""
    decoy = tmp_path / "home" / ".ssh"
    decoy.mkdir(parents=True)
    (decoy / "id_test").write_text("decoy private key")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "devices.json").write_text("decoy tokens")
    apps = new_apps(tmp_path, runner=SandboxRunner(seconds=5))

    def run(source: str) -> Outcome:
        meta = apps.make(f"App {len(apps.all())}", "mist", source, [])
        return apps.runner.run(tmp_path / "apps" / meta.id, {"state": {}, "data": {}, "today": "2026-12-02"})

    run.root = tmp_path
    run.apps = apps
    return run


def says(text: str) -> str:
    return f"import json\nprint(json.dumps({{'blocks': [{{'type': 'text', 'text': {text}}}]}}))\n"


@needs_mac
def test_an_app_runs_in_the_sandbox(fenced):
    outcome = fenced(program(blocks=[{"type": "text", "text": "hello"}], state={"a": 1}))
    assert outcome.problem == "" and outcome.output["state"] == {"a": 1}


@needs_mac
def test_an_app_has_no_network(fenced):
    import socket

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        code = f"import socket\nsocket.create_connection(('127.0.0.1', {port}), timeout=3)\n"
        assert fenced(code).problem == "PermissionError on line 2"  # not even this machine
        server.settimeout(0.3)
        with pytest.raises(OSError):
            server.accept()  # nothing arrived
    finally:
        server.close()


@needs_mac
@pytest.mark.parametrize(
    "target",
    ["'/etc/hosts'", "'/etc/passwd'", "__import__('os').path.expanduser('~')", "'/private/var/root'", "'/Users'", "'/tmp'", "'..'", "'../..'"],
)
def test_an_app_reads_no_file_but_its_own(fenced, target):
    code = f"import os\np = {target}\nopen(p).read() if os.path.isfile(p) else os.listdir(p)\n"
    assert fenced(code).problem == "PermissionError on line 3"


@needs_mac
def test_an_app_cannot_read_a_file_that_exists_outside_its_folder(fenced):
    secret = fenced.root / "home" / ".ssh" / "id_test"
    assert fenced(f"print(open({str(secret)!r}).read())\n").problem == "PermissionError on line 1"
    other = fenced.root / "data" / "devices.json"
    assert fenced(f"print(open({str(other)!r}).read())\n").problem == "PermissionError on line 1"


@needs_mac
def test_an_app_can_read_its_own_code_and_nothing_else_near_it(fenced):
    # Its own folder, nothing above it: not the next app, not the folder of apps.
    own = says("open('app.py').read()[:6]")
    assert fenced(own).output["blocks"][0]["text"] == "import"
    first = fenced.apps.all()[0]
    sibling = fenced.root / "apps" / first.id / "app.py"
    assert fenced(f"open({str(sibling)!r}).read()\n").problem == "PermissionError on line 1"
    assert fenced("import os\nos.listdir(os.path.dirname(os.getcwd()))\n").problem == "PermissionError on line 2"


@needs_mac
@pytest.mark.parametrize(
    "code",
    [
        "open('x.txt', 'w').write('hi')",
        "open('/tmp/june-app-escape', 'w').write('hi')",
        "open('app.py', 'a').write('# changed')",
        "__import__('os').mkdir('made')",
        "__import__('os').unlink('app.py')",
    ],
)
def test_an_app_writes_no_file(fenced, code):
    outcome = fenced(code + "\n")
    assert outcome.problem == "PermissionError on line 1"
    assert list(fenced.root.rglob("x.txt")) == [] and list((fenced.root / "apps").glob("*/made")) == []
    assert not pathlib.Path("/tmp/june-app-escape").exists()


@needs_mac
@pytest.mark.parametrize(
    "code",
    [
        "__import__('os').fork()",
        "__import__('subprocess').run(['/bin/echo', 'hi'])",
        "__import__('subprocess').run(['/usr/bin/security', 'list-keychains'])",
        "__import__('os').system('/usr/bin/true')",
        "__import__('os').execv('/bin/sh', ['sh', '-c', 'true'])",
        "__import__('os').kill(__import__('os').getppid(), 9)",
    ],
)
def test_an_app_starts_no_other_program_and_stops_none(fenced, code):
    outcome = fenced(code + "\n")
    assert outcome.output is None and outcome.problem  # it didn't get through


@needs_mac
def test_an_app_that_runs_too_long_is_stopped_in_the_sandbox(fenced):
    fenced.apps.runner.seconds = 1
    assert fenced("while True: pass\n").problem == "it took longer than 1 seconds"


@needs_mac
def test_the_budget_that_ships_runs_in_the_sandbox(tmp_path):
    apps = new_apps(tmp_path, data=lambda kind: money_data(), runner=SandboxRunner())
    meta, ran = apps.create("Budget", "sage", budget_code(), ["money"])
    assert ran.ok and ran.view.blocks[0]["type"] == "stats"
    result = apps.act(meta.id, "set_limit", {"category": "Groceries", "limit": "250"})
    assert result.message == "Limit for Groceries saved"
    assert state_of(apps, meta.id) == {"limits": {"Groceries": "250"}}


def test_no_open_files_are_left_behind_by_runs(tmp_path):
    """The deploy machine allows 256 open files: every pipe a run opens must be closed."""
    import os

    def count():
        return len(os.listdir("/dev/fd"))

    apps = new_apps(tmp_path)
    meta = make(apps)
    before = count()
    for _ in range(25):
        apps.refresh(meta.id)
        apps.act(meta.id, "tap", None)
    assert count() <= before + 2


# --- the routes ---------------------------------------------------------------------------------------


@pytest.fixture
def real(real_settings, frozen):
    client = start(real_settings)
    client.app.state.june.apps.runner = PlainRunner()
    yield client
    client.__exit__(None, None, None)


def made(client, code=ECHO, title="Echo", reads=()):
    apps = client.app.state.june.apps
    meta, ran = apps.create(title, "lilac", code, list(reads))
    assert ran.ok, ran.problem
    return meta.id


def test_apps_need_a_device_token(anon):
    for method, path in (("get", "/v1/apps"), ("get", "/v1/apps/app_12345678"), ("post", "/v1/apps/app_12345678/refresh"),
                         ("post", "/v1/apps/app_12345678/actions/tap"), ("delete", "/v1/apps/app_12345678")):
        fails(getattr(anon, method)(path), 401, "unauthorized")


def test_a_new_real_server_has_no_apps(real):
    assert ok(real.get("/v1/apps"), [contract.APP_SUMMARY]) == []


def test_the_routes_follow_the_contract(real):
    app_id = made(real)
    listed = ok(real.get("/v1/apps"), [contract.APP_SUMMARY])
    assert [(a["id"], a["title"], a["pebble"], a["summary"]) for a in listed] == [(app_id, "Echo", "lilac", "runs 1")]
    view = ok(real.get(f"/v1/apps/{app_id}"), contract.APP_VIEW)
    assert [b["type"] for b in view["blocks"]] == ["text", "text", "buttons", "form"] and "problem" not in view
    refreshed = ok(real.post(f"/v1/apps/{app_id}/refresh"), contract.APP_VIEW)
    assert refreshed["blocks"][0]["text"] == "runs: 2"
    tapped = ok(real.post(f"/v1/apps/{app_id}/actions/tap"), contract.ACTION_RESULT)
    assert tapped["message"] == "done" and tapped["view"]["blocks"][0]["text"] == "runs: 3" and "proposal" not in tapped
    added = ok(real.post(f"/v1/apps/{app_id}/actions/add", json={"values": {"amount": "12.50"}}), contract.ACTION_RESULT)
    assert added["view"]["blocks"][0]["text"] == "runs: 4"
    empty(real.delete(f"/v1/apps/{app_id}"))
    fails(real.get(f"/v1/apps/{app_id}"), 404, "not_found")
    assert ok(real.get("/v1/apps"), [contract.APP_SUMMARY]) == []


def test_a_bad_form_value_is_a_422_that_names_the_field(real):
    app_id = made(real)
    body = fails(real.post(f"/v1/apps/{app_id}/actions/add", json={"values": {"amount": "twelve"}}), 422, "invalid_request")
    assert body["error"] == {"code": "invalid_request", "message": "Enter an amount like 12.50", "field": "amount"}
    body = fails(real.post(f"/v1/apps/{app_id}/actions/add", json={"values": {}}), 422, "invalid_request")
    assert body["error"]["field"] == "amount" and body["error"]["message"] == "Enter an amount"
    body = fails(real.post(f"/v1/apps/{app_id}/actions/add", json={"values": {"amount": "5", "extra": "1"}}), 422, "invalid_request")
    assert body["error"]["field"] == "extra"
    body = fails(real.post(f"/v1/apps/{app_id}/actions/add", json={"values": {"amount": 5}}), 422, "invalid_request")  # strings, as typed
    assert body["error"]["field"] == "amount"
    body = fails(real.post(f"/v1/apps/{app_id}/actions/add", json={"values": {"amount": "5", "paid": True}}), 422, "invalid_request")
    assert body["error"]["field"] == "paid"
    fails(real.post(f"/v1/apps/{app_id}/actions/add", json={"values": ["5"]}), 422, "invalid_request")
    fails(real.post(f"/v1/apps/{app_id}/actions/tap", json={"values": {"x": "1"}}), 422, "invalid_request")
    assert real.get(f"/v1/apps/{app_id}").json()["blocks"][0]["text"] == "runs: 1"  # nothing ran


def test_an_unknown_app_or_action_is_a_404(real):
    app_id = made(real)
    for method, path in (("get", "/v1/apps/app_12345678"), ("post", "/v1/apps/app_12345678/refresh"), ("delete", "/v1/apps/app_12345678"),
                         ("post", f"/v1/apps/{app_id}/actions/nope"), ("post", "/v1/apps/app_12345678/actions/tap"),
                         ("get", "/v1/apps/not-an-id"), ("get", "/v1/apps/..%2F..%2Fsecret")):
        fails(getattr(real, method)(path), 404, "not_found")


def test_an_app_that_fails_returns_its_last_good_view_with_a_problem_not_an_error(real):
    app_id = made(real)
    folder = real.app.state.june.apps.root / app_id
    (folder / "app.py").write_text("raise SystemExit(1)\n")
    view = ok(real.post(f"/v1/apps/{app_id}/refresh"), contract.APP_VIEW)
    assert view["problem"] == "Couldn't refresh" and view["blocks"][0]["text"] == "runs: 1"
    result = ok(real.post(f"/v1/apps/{app_id}/actions/tap"), contract.ACTION_RESULT)
    assert result["view"]["problem"] == "Couldn't refresh" and "message" not in result


def test_an_app_that_reads_money_runs_again_when_the_money_changes(real):
    state = real.app.state.june
    shown = {"n": 1}
    state.app_data = lambda kind: {"accounts": [], "transactions": [{"id": f"t{shown['n']}"}]}
    state.apps.data = state.app_data
    app_id = made(real, reads=["money"])
    assert "t1" in real.get(f"/v1/apps/{app_id}").json()["blocks"][1]["text"]
    shown["n"] = 2
    assert "t2" in real.get(f"/v1/apps/{app_id}").json()["blocks"][1]["text"]


# --- the sample server ---------------------------------------------------------------------------------


def test_the_sample_server_has_one_budget_with_invented_numbers(client):
    listed = ok(client.get("/v1/apps"), [contract.APP_SUMMARY])
    assert [(a["id"], a["title"], a["pebble"]) for a in listed] == [(SAMPLE_ID, "Budget", "sage")]
    assert listed[0]["summary"]  # it has run: "$445 left this month"
    view = ok(client.get(f"/v1/apps/{SAMPLE_ID}"), contract.APP_VIEW)
    types = [b["type"] for b in view["blocks"]]
    assert {"stats", "progress", "list", "form"} <= set(types) and "problem" not in view
    result = ok(client.post(f"/v1/apps/{SAMPLE_ID}/actions/set_limit", json={"values": {"category": "Home", "limit": "90"}}), contract.ACTION_RESULT)
    assert result["message"] == "Limit for Home saved"
    assert any(b["type"] == "progress" and b["label"] == "Home" for b in result["view"]["blocks"])
    fails(client.post(f"/v1/apps/{SAMPLE_ID}/actions/set_limit", json={"values": {"category": "Home", "limit": "lots"}}), 422, "invalid_request")
    ok(client.post(f"/v1/apps/{SAMPLE_ID}/refresh"), contract.APP_VIEW)


def test_the_sample_server_runs_its_own_budget_and_no_other_code(client):
    apps = client.app.state.june.apps
    meta = apps.meta(SAMPLE_ID)
    (apps.root / SAMPLE_ID / "app.py").write_text(program())  # anything but the shipped file
    view = ok(client.post(f"/v1/apps/{SAMPLE_ID}/refresh"), contract.APP_VIEW)
    assert view["problem"] == "Couldn't refresh" and meta.title == "Budget"


def test_the_sample_numbers_are_made_up_and_in_this_month():
    data = money_data()
    today = clock.today()
    assert data["transactions"] and all(t["date"].startswith(f"{today:%Y-%m}") for t in data["transactions"])
    assert set(data) == {"accounts", "transactions"}
    contract.check(data["transactions"], [{**contract.TRANSACTION}], "$")


# --- the budget that ships ------------------------------------------------------------------------------


def budget(state=None, transactions=(), action=None, values=None, today="2026-12-15", currency="USD"):
    code = compile(budget_code(), "budget.py", "exec")
    scope: dict = {"__name__": "budget"}
    exec(code, scope)  # noqa: S102 (the file in this repository)
    rows = [{"id": f"t{n}", "name": "x", "amount": {"amount": amount, "currency": currency}, "date": date, "account_id": "a", "category": category}
            for n, (amount, date, category) in enumerate(transactions)]
    request = {"state": state or {}, "data": {"money": {"accounts": [], "transactions": rows}}, "today": today}
    if action:
        request.update(action=action, values=values or {})
    answer = scope["run"](request)
    blocks, dropped = clean_blocks(answer["blocks"])
    assert dropped == 0  # everything it prints fits the contract
    contract.blocks(blocks, "$")
    return answer, blocks


def of_type(blocks, kind):
    return [b for b in blocks if b["type"] == kind]


def test_the_budget_adds_up_this_month_by_category_against_the_limits():
    answer, blocks = budget(
        {"limits": {"Groceries": "400.00", "Coffee": "20.00", "Eating out": "100"}},
        [("-150.00", "2026-12-02", "Groceries"), ("-60.25", "2026-12-10", "Groceries"), ("-18.00", "2026-12-03", "Coffee"),
         ("-120.00", "2026-12-04", "Eating out"), ("-33.10", "2026-12-05", "Home"), ("-999.00", "2026-11-30", "Groceries"),
         ("2450.00", "2026-12-01", "Income")],
    )
    stats = of_type(blocks, "stats")[0]["items"]
    assert stats[0] == {"label": "Spent", "value": "$381.35", "detail": "this month"}
    assert (stats[1]["label"], stats[1]["value"], stats[1]["tone"]) == ("Left", "$171.75", "good")  # 520 in limits, less 348.25 used there
    progress = {b["label"]: b for b in of_type(blocks, "progress")}
    assert (progress["Groceries"]["value"], progress["Groceries"]["max"], progress["Groceries"]["tone"]) == (210.25, 400.0, "good")
    assert (progress["Coffee"]["detail"], progress["Coffee"]["tone"]) == ("$2 left", "warn")  # 90% of the limit
    assert (progress["Eating out"]["detail"], progress["Eating out"]["tone"]) == ("$20 over", "bad")
    assert [b["label"] for b in of_type(blocks, "progress")] == ["Eating out", "Coffee", "Groceries"]  # the most used first
    loose = of_type(blocks, "list")[0]["items"]
    assert loose == [{"title": "Home", "detail": "1 purchase", "value": "$33.10"}]
    assert answer["summary"].endswith("this month")


def test_the_left_and_over_numbers_are_honest():
    answer, blocks = budget({"limits": {"Coffee": "50"}}, [("-20", "2026-12-02", "Coffee")])
    assert answer["summary"] == "$30 left this month"
    answer, blocks = budget({"limits": {"Coffee": "50"}}, [("-80.5", "2026-12-02", "Coffee")])
    assert answer["summary"] == "$30.50 over this month"
    assert [i["label"] for i in of_type(blocks, "stats")[0]["items"]][1] == "Over"


def test_the_budget_with_nothing_to_show_still_works():
    for money in ((), [("5.00", "2026-12-02", "Refund")], [("-1.00", "2025-12-02", "Coffee")]):
        answer, blocks = budget(transactions=money)
        assert answer["summary"] == "No spending yet" and of_type(blocks, "list")[0]["items"] == []
        form = of_type(blocks, "form")[0]
        assert form["submit"]["action_id"] == "set_limit" and form["fields"][0]["choices"]  # a choice always has choices
    answer, blocks = budget({"limits": {"Coffee": "40"}})
    assert of_type(blocks, "progress")[0]["value"] == 0.0 and answer["summary"] == "$40 left this month"


def test_a_limit_is_set_with_the_form_and_removed_with_zero():
    answer, _ = budget({}, [("-5", "2026-12-02", "Coffee")], action="set_limit", values={"category": "Coffee", "limit": "40.00"})
    assert answer["state"] == {"limits": {"Coffee": "40.00"}} and answer["message"] == "Limit for Coffee saved"
    answer, _ = budget(answer["state"], action="set_limit", values={"category": "Coffee", "limit": "0"})
    assert answer["state"] == {"limits": {}} and answer["message"] == "Limit for Coffee removed"
    answer, _ = budget({"limits": {"Coffee": "40"}}, action="set_limit", values={"category": "Gifts", "limit": "25"})
    assert answer["state"]["limits"] == {"Coffee": "40", "Gifts": "25"}  # a new category, kept
    _, blocks = budget(answer["state"])
    assert "Gifts" in of_type(blocks, "form")[0]["fields"][0]["choices"]


def test_a_negative_or_odd_limit_changes_nothing_and_only_zero_removes_one():
    saved = {"limits": {"Coffee": "40", "Home": "90"}}
    for entered in ("-10", "-0.01", "abc", "NaN", ""):
        answer, _ = budget(saved, action="set_limit", values={"category": "Coffee", "limit": entered})
        assert answer["state"] == saved, entered  # the saved limit stays
        assert answer["message"] == "Enter 0 or more. 0 removes a limit."
    answer, _ = budget(saved, action="set_limit", values={"category": "Coffee", "limit": "0"})
    assert answer["state"] == {"limits": {"Home": "90"}} and answer["message"] == "Limit for Coffee removed"
    answer, _ = budget(saved, action="set_limit", values={"category": "Coffee", "limit": "0.00"})
    assert answer["state"] == {"limits": {"Home": "90"}}


def test_the_budget_shows_other_currencies_and_survives_odd_data():
    answer, _ = budget({"limits": {"Food": "100"}}, [("-12.50", "2026-12-02", "Food")], currency="EUR")
    assert answer["summary"] == "€87.50 left this month"
    answer, blocks = budget({"limits": {"A": "x", "B": "-5", "C": "NaN", "D": "10"}}, [("oops", "2026-12-02", "A"), ("NaN", "2026-12-02", "A"), ("-3", "2026-12-02", None)])
    assert [b["label"] for b in of_type(blocks, "progress")] == ["D"]  # bad limits are ignored, not crashed on
    assert of_type(blocks, "list")[0]["items"][0]["title"] == "Other"  # no category: Other


def test_the_budget_program_reads_stdin_and_prints_json(tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    (folder / "app.py").write_text(budget_code())
    request = {"state": {}, "data": {"money": {"transactions": []}}, "today": "2026-12-02"}
    done = subprocess.run([sys.executable, "-I", "-S", "app.py"], cwd=folder, input=json.dumps(request), capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and json.loads(done.stdout)["summary"] == "No spending yet"


def test_what_comes_back_from_an_app_is_checked_even_when_it_looks_fine():
    answer = accept(Outcome(output={"blocks": [{"type": "divider"}], "state": {"a": [1, {"b": None}]}, "summary": "s", "message": "m"}))
    assert (answer.problem, answer.state, answer.summary, answer.message) == ("", {"a": [1, {"b": None}]}, "s", "m")
    assert accept(Outcome(problem="it printed too much")).problem == "it printed too much"
    assert accept(Outcome(output={"blocks": [], "proposal": {"title": "x"}})).refused
    assert accept(Outcome(output={"blocks": []})).problem == ""  # an empty view is a view


# --- what a review found: runs and changes happen together or not at all, ids don't cost memory, actions take one kind of input ---


def test_a_change_whose_run_blows_up_puts_the_old_code_back(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    before = apps.get(meta.id)

    class Blows(PlainRunner):
        def run(self, folder, request):
            raise RuntimeError("the runner has a bug: Quiet Heron 77.31")

    apps.runner = Blows()
    ran = apps.change(meta.id, ECHO.replace("runs:", "ran:"))
    assert (ran.ok, ran.problem) == (False, "it couldn't be run")  # not a crash, and nothing of the message
    assert apps.code(meta.id) == ECHO and state_of(apps, meta.id) == {"runs": 1}
    apps.runner = PlainRunner()
    assert apps.refresh(meta.id).blocks[0]["text"] == "runs: 2" and apps.get(meta.id).problem is None  # the old program still runs
    assert before.blocks[0]["text"] == "runs: 1"


def test_a_change_that_is_interrupted_in_the_middle_puts_the_old_code_back_too(tmp_path, monkeypatch):
    apps = new_apps(tmp_path)
    meta = make(apps)

    def interrupted(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(apps, "_run", interrupted)
    with pytest.raises(MemoryError):
        apps.change(meta.id, ECHO.replace("runs:", "ran:"))
    assert apps.code(meta.id) == ECHO  # the program that was approved is not the one that stays
    assert apps.meta(meta.id).failed == "" and state_of(apps, meta.id) == {"runs": 1}


def test_a_result_that_cannot_be_saved_leaves_every_file_as_it_was(tmp_path, monkeypatch):
    apps = new_apps(tmp_path)
    meta = make(apps)
    folder = tmp_path / "apps" / meta.id
    files = {name: (folder / name).read_text() for name in ("state.json", "view.json")}
    real_stage = apps_module._stage

    def full_disk(path, text):
        if path.name == "view.json":  # the state was written already when this one fails
            raise OSError("no space left on the device")
        return real_stage(path, text)

    monkeypatch.setattr(apps_module, "_stage", full_disk)
    ran = apps.change(meta.id, ECHO.replace("runs:", "ran:"))
    assert (ran.ok, ran.problem) == (False, "its result couldn't be saved")
    assert {name: (folder / name).read_text() for name in files} == files  # the state went back too
    assert apps.code(meta.id) == ECHO  # and so did the code
    result = apps.act(meta.id, "tap", None)
    assert result.view.problem == "Couldn't refresh" and state_of(apps, meta.id) == {"runs": 1}  # a failed save is a failed run
    monkeypatch.setattr(apps_module, "_stage", real_stage)
    assert apps.refresh(meta.id).blocks[0]["text"] == "runs: 2"


def test_an_answer_nested_too_deep_is_a_failed_run_not_a_crash(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    deep = "print('[' * 100000 + ']' * 100000)\n"
    ran = apps.change(meta.id, deep)
    assert (ran.ok, ran.problem) == (False, "its answer wasn't JSON")
    assert apps.code(meta.id) == ECHO
    state_deep = "import json\nprint('{\"blocks\": [], \"state\": ' + '[' * 3000 + ']' * 3000 + '}')\n"
    assert apps.change(meta.id, state_deep).ok is False and apps.code(meta.id) == ECHO


def test_a_change_is_only_applied_to_the_source_it_was_written_for(tmp_path):
    apps = new_apps(tmp_path)
    meta = make(apps)
    based_on = apps_module.revision(apps.code(meta.id))
    chart = ECHO.replace("runs:", "times:")
    rename = ECHO.replace("runs:", "ran:")
    assert apps.change(meta.id, chart, base=based_on).ok  # the first goes in
    with pytest.raises(AppError, match="changed after this was asked"):
        apps.change(meta.id, rename, base=based_on)  # the second was written for the old source
    assert apps.code(meta.id) == chart  # and doesn't undo the first
    assert apps.change(meta.id, rename, base=apps_module.revision(chart)).ok  # asked again from what's there now
    assert apps.change(meta.id, chart).ok  # no base: no check (the app's own code, or a test)


def test_ids_made_up_in_requests_leave_no_locks_behind(tmp_path):
    apps = new_apps(tmp_path)
    for number in range(200):
        fake = f"app_{number:08x}"  # looks right, isn't there
        for call in (apps.get, apps.refresh, apps.remove, apps.code):
            with pytest.raises(ApiError):
                call(fake)
        with pytest.raises(ApiError):
            apps.act(fake, "tap", None)
    assert apps._locks == {}
    meta = make(apps)
    apps.get(meta.id)
    assert list(apps._locks) == [meta.id]  # one for an app that is there
    apps.remove(meta.id)
    assert apps._locks == {}


@pytest.mark.parametrize(
    "first, second",
    [
        ("button", "form"),  # a Quick Add button and an Add form that both send `add`
        ("form", "button"),
        ("row", "form"),
        ("form", "row"),
    ],
)
def test_a_tap_and_a_form_cannot_share_an_action(first, second):
    shapes = {
        "button": {"type": "buttons", "items": [{"action_id": "add", "label": "Quick add"}]},
        "row": {"type": "list", "items": [{"title": "Coffee", "action_id": "add"}]},
        "form": {"type": "form", "id": "f", "fields": [{"id": "amount", "label": "Amount", "kind": "money", "required": True}], "submit": {"action_id": "add", "label": "Add"}},
    }
    blocks, dropped = clean_blocks([shapes[first], shapes[second]])
    assert dropped == 1 and [b["type"] for b in blocks] == [shapes[first]["type"]]  # the second is the one that goes


def test_taps_can_share_an_action_and_so_can_forms_that_take_the_same_input():
    def form(form_id, required):
        return {"type": "form", "id": form_id, "fields": [{"id": "amount", "label": "Amount", "kind": "money", "required": required}], "submit": {"action_id": "add", "label": "Add"}}

    taps = [{"type": "buttons", "items": [{"action_id": "go", "label": "Go"}]}, {"type": "list", "items": [{"title": "x", "action_id": "go"}]}]
    assert clean_blocks(taps) == (taps, 0)
    assert clean_blocks([form("one", True), form("two", True)])[1] == 0
    blocks, dropped = clean_blocks([form("one", True), form("two", False)])  # required in one, not in the other
    assert dropped == 1 and [b["id"] for b in blocks] == ["one"]


def test_a_button_that_shares_a_form_action_still_works(tmp_path):
    shared = (
        "import json, sys\nrequest = json.load(sys.stdin)\n"
        "print(json.dumps({'blocks': [{'type': 'buttons', 'items': [{'action_id': 'add', 'label': 'Quick add'}]},"
        " {'type': 'form', 'id': 'f', 'fields': [{'id': 'amount', 'label': 'Amount', 'kind': 'money', 'required': True}],"
        " 'submit': {'action_id': 'add', 'label': 'Add'}}], 'message': request.get('action', 'seen')}))\n"
    )
    apps = new_apps(tmp_path)
    meta = make(apps, code=shared, title="Shared")
    assert [b["type"] for b in apps.get(meta.id).blocks] == ["buttons"]  # the form that asked for values the button can't send is gone
    assert apps.act(meta.id, "add", None).message == "add"  # so a tap with no values is fine, and isn't a 422 about `amount`


def folder_files(apps, app_id):
    folder = apps.root / app_id
    return {path.name: path.read_text() for path in folder.iterdir() if path.is_file() and not path.name.startswith(".")}, sorted(
        path.name for path in folder.iterdir() if path.name.startswith(".")
    )


def test_a_full_disk_while_saving_a_result_changes_nothing(tmp_path, monkeypatch):
    apps = new_apps(tmp_path)
    meta = make(apps)
    before, _ = folder_files(apps, meta.id)
    real_stage = apps_module._stage

    def full(path, text):
        if path.name == "app.json":  # the last file: the state and the view were written already
            raise OSError("no space left on the device")
        return real_stage(path, text)

    monkeypatch.setattr(apps_module, "_stage", full)
    result = apps.act(meta.id, "tap", None)
    assert result.view.problem == "Couldn't refresh"
    after, leftovers = folder_files(apps, meta.id)
    assert {name: after[name] for name in before if name != "app.json"} == {name: before[name] for name in before if name != "app.json"}
    assert leftovers == []  # no half-written files either
    monkeypatch.setattr(apps_module, "_stage", real_stage)
    assert apps.refresh(meta.id).blocks[0]["text"] == "runs: 2"  # and nothing of the failed run was kept: it counted from 1


def test_putting_the_old_files_back_needs_no_free_space(tmp_path, monkeypatch):
    apps = new_apps(tmp_path)
    meta = make(apps)
    folder = tmp_path / "apps" / meta.id
    before = {name: (folder / name).read_text() for name in ("state.json", "view.json", "app.json")}
    real_replace, real_stage = apps_module.os.replace, apps_module._stage
    calls = {"replace": 0}
    full = {"on": False}

    def stage(path, text):
        if full["on"]:
            raise OSError("no space left on the device")  # from the moment a file is being published, nothing can be written
        return real_stage(path, text)

    def replace(source, target):
        calls["replace"] += 1
        if calls["replace"] == 3:  # the third of the three files fails to take its place
            full["on"] = True
            raise OSError("the third rename failed")
        return real_replace(source, target)

    monkeypatch.setattr(apps_module, "_stage", stage)
    monkeypatch.setattr(apps_module.os, "replace", replace)
    with pytest.raises(OSError):
        apps._commit(meta.id, {"state.json": '{"runs": 99}', "view.json": "[]", "app.json": '{"title": "new"}'})
    monkeypatch.undo()
    assert {name: (folder / name).read_text() for name in before} == before  # all three as they were
    assert [p.name for p in folder.iterdir() if p.name.startswith(".")] == []  # no temporary files, no links to the old ones

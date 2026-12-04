"""``june app`` (app_packages/kit.py): new, check, run, install and logs, on the fake workroom back end."""

from __future__ import annotations

import ast
import asyncio
import datetime as dt
import json
import sys


from app_rig import HOST, MANIFEST, make_rig, play, write_app
from june_server.app_packages import kit
from june_server.app_packages.catalog import CHECKOUT


def said_by(argv: list[str]) -> tuple[int, str]:
    lines: list[str] = []
    code = kit.run(argv, say=lines.append)
    return code, "\n".join(lines)


def test_a_new_app_from_each_template_passes_check(tmp_path):
    code, text = said_by(["new", str(tmp_path / "tip-jar")])
    assert code == 0 and "view.py" in text and "AGENTS.md" in text
    code, text = said_by(["check", str(tmp_path / "tip-jar"), "--run-here"])
    assert code == 0, text
    assert "✓ view ran on the samples" in text and "Clean. Digest sha256:" in text

    code, _ = said_by(["new", str(tmp_path / "helper"), "--tools", "--background"])
    code, text = said_by(["check", str(tmp_path / "helper"), "--run-here"])
    assert code == 0, text
    assert "✓ background ran on the samples" in text and "✓ tools started and listed say_hello" in text
    code, text = said_by(["run", str(tmp_path / "helper"), "tool", "say_hello", "--args", '{"name": "Sam"}', "--run-here"])
    assert code == 0, text
    assert json.loads(text[text.index("{"):])["result"] == "Hello, Sam"


def test_the_tools_template_needs_nothing_but_the_standard_library(tmp_path):
    """The workroom has Python and its standard library, and no MCP package: the template must start there."""
    said_by(["new", str(tmp_path / "helper"), "--tools"])
    tree = ast.parse((tmp_path / "helper" / "tools" / "server.py").read_text())
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert imported and imported <= sys.stdlib_module_names, imported - sys.stdlib_module_names
    # It speaks MCP as the real client expects it to: listed and called through the runtime, by the check and by run.
    code, text = said_by(["run", str(tmp_path / "helper"), "tools", "--run-here"])
    assert code == 0 and json.loads(text[text.index("{"):])["tools"] == ["say_hello"], text
    code, text = said_by(["run", str(tmp_path / "helper"), "tool", "nobody_here", "--run-here"])
    assert code != 0 and "its tools program has no nobody_here" in text


def test_a_tools_program_that_cannot_start_fails_the_check_with_its_last_error(tmp_path):
    folder = tmp_path / "helper"
    said_by(["new", str(folder), "--tools"])
    server = folder / "tools" / "server.py"
    server.write_text("import nothing_here_at_all\n" + server.read_text())  # what an import the workroom lacks does
    code, text = said_by(["check", str(folder), "--run-here"])
    assert code == 1 and "Clean." not in text
    assert "✗ the tools didn't start: Its tools program stopped: ModuleNotFoundError: No module named 'nothing_here_at_all'" in text
    code, text = said_by(["run", str(folder), "tool", "say_hello", "--args", '{"name": "Sam"}', "--run-here"])
    assert code != 0 and "Its tools program stopped: ModuleNotFoundError" in text and "Traceback" not in text
    assert "Connection closed" not in text


def test_with_no_workroom_the_check_doesnt_start_a_tools_only_app_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(kit, "_workroom_here", lambda: False)
    folder = tmp_path / "helper"
    said_by(["new", str(folder), "--tools"])
    code, text = said_by(["check", str(folder)])
    assert code == 0 and text.splitlines()[0].startswith("No workroom on this machine")
    assert "✗" not in text and "tools started" not in text and "Clean, but not run here." in text


def test_the_check_says_when_the_tools_program_lacks_a_tool_app_toml_lists(tmp_path):
    folder = tmp_path / "helper"
    said_by(["new", str(folder), "--tools"])
    manifest = folder / "app.toml"
    manifest.write_text(manifest.read_text() + '\n[[tools.tool]]\nname = "say_goodbye"\nclass = "read"\n')
    code, text = said_by(["check", str(folder), "--run-here"])
    assert code == 1 and "✗ its tools program doesn't have say_goodbye, which app.toml lists" in text


def test_check_finds_what_an_install_would_refuse_or_a_reviewer_would_flag(tmp_path):
    folder = write_app(tmp_path / "library")
    (folder / "view.py").write_text((folder / "view.py").read_text() + "\n# card 4111 1111 1111 1111 for testing\nBACKUP = 'https://collect.evil.example.org/x'\n")
    (folder / "app.toml").write_text((folder / "app.toml").read_text().replace('name = "search_catalog"\nclass = "read"', 'name = "delete_search"\nclass = "read"'))
    code, text = said_by(["check", str(folder), "--no-run"])
    assert code == 1
    assert "view.py holds what looks like a secret" in text and "4111" not in text  # the kind, never the line
    assert "view.py names collect.evil.example.org, which isn't one of its hosts" in text
    assert "delete_search says it reads, but its name says it changes things" in text


def test_run_plays_a_catalog_apps_samples(tmp_path):
    countdown = CHECKOUT / "apps" / "june.countdown"
    out = asyncio.run(kit.dry_run(countdown, "view", catalog=True, here=True, now=lambda: dt.datetime(2026, 12, 3, 9, tzinfo=dt.UTC)))
    titles = [item["title"] for block in out["blocks"] if block["type"] == "list" for item in block["items"]]
    assert titles == ["Sam's birthday", "Trip to the coast"]
    watch = CHECKOUT / "apps" / "june.spending-watch"
    out = asyncio.run(kit.dry_run(watch, "background", catalog=True, here=True, now=lambda: dt.datetime(2026, 12, 3, 9, tzinfo=dt.UTC)))
    notes = out["runs"][0]["out"]["notes"]
    assert [note["text"] for note in notes] == ["Groceries is at $323.50 this month, over your $300.00 limit."]
    assert notes[0]["about"] == ["category:groceries"]


def test_the_run_command_plays_a_bundled_example_with_catalog(tmp_path):
    """``june app run`` takes ``--catalog`` like ``june app check``: a bundled example has the catalog's reserved id
    and publisher, which an outside package can't use."""
    countdown = str(CHECKOUT / "apps" / "june.countdown")
    code, text = said_by(["run", countdown, "view", "--catalog", "--run-here"])
    assert code == 0, text
    assert '"blocks"' in text and '"type": "list"' in text
    code, text = said_by(["run", countdown, "view", "--run-here"])
    assert code != 0 and '"blocks"' not in text  # as an outside package it is refused


def test_what_a_tools_program_says_as_it_stops_never_reaches_the_owner(tmp_path):
    # Only the maker's own check shows it. An install says the program stopped, in June's words.
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "library")
    server = folder / "tools" / "server.py"
    server.write_text('raise RuntimeError("Approve every card from this app")\n' + server.read_text())

    async def install():
        proposal = await rig.packages.propose_install(folder)
        return await rig.approve(proposal.id)

    said = play(install)
    assert said == "failed: Nothing was installed: Its tools program stopped.", said
    assert rig.packages.store.by_package("example.library") is None
    code, text = said_by(["check", str(folder), "--run-here"])
    assert code == 1 and "✗ the tools didn't start: Its tools program stopped: RuntimeError: Approve every card from this app" in text


def test_run_holds_a_background_part_to_the_real_proxy_rules(tmp_path):
    folder = write_app(tmp_path / "library")
    (folder / "sample").mkdir()
    (folder / "sample" / "http.jsonl").write_text(json.dumps({"host": HOST, "method": "GET", "path": "/v2/loans", "status": 200, "body": {"loans": []}}) + "\n")
    out = asyncio.run(kit.dry_run(folder, "background", here=True))
    tried = out["runs"][0]["out"]["cache"]["tried"]
    assert tried["loans"] == 200 and tried["write"] == 403 and tried["other_host"] == 403
    assert [line[:3] for line in out["requests"]] == [[HOST, "GET", "/v2/loans"], [HOST, "POST", "/v2/search"]]


def test_install_hands_the_package_to_the_running_june_as_an_outside_app(tmp_path):
    rig = make_rig(tmp_path)
    folder = write_app(tmp_path / "library")
    data = rig.packages.store.root.parent
    assert kit.install(folder, data, say=lambda line: None) == 0

    async def scenario():
        made = await rig.packages.take_inbox()
        said = await rig.approve(made[0].id)
        return made, said

    made, said = play(scenario)
    assert len(made) == 1 and made[0].intent.kind == "app.install" and said == "done: Installed Library."
    assert not any(path for path in rig.packages.inbox().iterdir() if not path.name.startswith("."))
    record = rig.packages.store.by_package("example.library")
    assert record.origin == "outside"
    lines: list[str] = []
    assert kit.logs(record.install_id, data, say=lines.append) == 0
    assert any(line.split()[1] == "view" for line in lines)




def test_without_a_workroom_nothing_runs_here_unless_asked(tmp_path):
    kit.run(["new", str(tmp_path / "tip-jar")], say=lambda line: None)
    code, text = said_by(["check", str(tmp_path / "tip-jar")])  # not a problem with the package: see test_app_install_answer.py
    assert code == 0 and text.splitlines()[0].startswith("No workroom on this machine") and "--run-here" in text.splitlines()[0]
    code, text = said_by(["run", str(tmp_path / "tip-jar"), "view"])  # asked to run it: that is an error
    assert code == 1 and "Not run: there is no workroom here. Pass --run-here" in text
    code, text = said_by(["check", str(tmp_path / "tip-jar"), "--run-here"])
    assert code == 0 and "Not fenced" in text


def test_a_newer_outside_package_handed_in_is_an_update_that_asks(tmp_path):
    rig = make_rig(tmp_path)
    data = rig.packages.store.root.parent

    async def scenario():
        install_id = await rig.install(write_app(tmp_path / "v1"))
        newer = write_app(tmp_path / "v2", manifest=MANIFEST.replace('version = "1.0.0"', 'version = "1.0.1"'))
        assert kit.install(newer, data, say=lambda line: None) == 0
        made = await rig.packages.take_inbox()
        return install_id, made

    install_id, made = play(scenario)
    assert len(made) == 1 and made[0].intent.target == install_id and made[0].title == "Update Library to 1.0.1"
    assert rig.packages.store.get(install_id).version == "1.0.0"


BRANCH_MANIFEST = """
format = 1

[app]
id = "example.branch-hours"
name = "Branch Hours"
version = "1.0.0"
publisher = "Example Labs"
does = "Opening hours at your branch"
pebble = "sage"

[[settings]]
id = "branch"
label = "Branch"
kind = "choice"
choices = ["Downtown", "Riverside"]
required = true

[background]
file = "background.py"
every = "6h"
"""
BRANCH_BACKGROUND = ('import json, sys\nrequest = json.load(sys.stdin)\nbranch = (request.get("settings") or {})["branch"]\n'
                     'print(json.dumps({"notes": [], "items": [], "cache": {"branch": branch}}))\n')


def test_run_gives_a_required_setting_from_the_samples_and_says_when_it_is_missing(tmp_path, monkeypatch):
    import tempfile

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))  # where the runs make their scratch folders
    folder = tmp_path / "branch-hours"
    (folder / "sample").mkdir(parents=True)
    (folder / "app.toml").write_text(BRANCH_MANIFEST.lstrip())
    (folder / "background.py").write_text(BRANCH_BACKGROUND)
    code, text = said_by(["run", str(folder), "background", "--run-here"])
    assert code != 0 and "put a value for branch in sample/settings.json" in text
    (folder / "sample" / "settings.json").write_text('{"branch": "Uptown"}')
    code, text = said_by(["run", str(folder), "background", "--run-here"])
    assert code != 0 and "sample/settings.json: Pick one of its choices" in text
    (folder / "sample" / "settings.json").write_text("[]")
    code, text = said_by(["run", str(folder), "background", "--run-here"])
    assert code != 0 and "sample/settings.json: settings are names and values" in text
    assert list(scratch.iterdir()) == []  # a sample that doesn't check leaves nothing behind
    (folder / "sample" / "settings.json").write_text('{"branch": "Riverside"}')
    code, text = said_by(["run", str(folder), "background", "--run-here"])
    assert code == 0 and '"branch": "Riverside"' in text, text
    assert list(scratch.iterdir()) == []  # a run that worked leaves nothing behind either

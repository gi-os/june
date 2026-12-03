"""``june app`` (app_packages/kit.py): new, check, run, install and logs, on the fake workroom back end."""

from __future__ import annotations

import asyncio
import datetime as dt
import json


from app_rig import HOST, make_rig, play, write_app
from june_server.app_packages import kit
from june_server.app_packages.catalog import CHECKOUT


def said_by(argv: list[str]) -> tuple[int, str]:
    lines: list[str] = []
    code = kit.run(argv, say=lines.append)
    return code, "\n".join(lines)


def test_a_new_app_from_each_template_passes_check(tmp_path):
    code, text = said_by(["new", str(tmp_path / "tip-jar")])
    assert code == 0 and "view.py" in text and "AGENTS.md" in text
    code, text = said_by(["check", str(tmp_path / "tip-jar")])
    assert code == 0, text
    assert "✓ view ran on the samples" in text and "Clean. Digest sha256:" in text

    code, _ = said_by(["new", str(tmp_path / "helper"), "--tools", "--background"])
    code, text = said_by(["check", str(tmp_path / "helper")])
    assert code == 0, text
    assert "✓ background ran on the samples" in text
    code, text = said_by(["run", str(tmp_path / "helper"), "tool", "say_hello", "--args", '{"name": "Sam"}'])
    assert code == 0, text
    assert json.loads(text[text.index("{"):])["result"] == "Hello, Sam"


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
    out = asyncio.run(kit.dry_run(countdown, "view", catalog=True, now=lambda: dt.datetime(2026, 12, 3, 9, tzinfo=dt.UTC)))
    titles = [item["title"] for block in out["blocks"] if block["type"] == "list" for item in block["items"]]
    assert titles == ["Sam's birthday", "Trip to the coast"]
    watch = CHECKOUT / "apps" / "june.spending-watch"
    out = asyncio.run(kit.dry_run(watch, "background", catalog=True, now=lambda: dt.datetime(2026, 12, 3, 9, tzinfo=dt.UTC)))
    notes = out["runs"][0]["out"]["notes"]
    assert [note["text"] for note in notes] == ["Groceries is at $323.50 this month, over your $300.00 limit."]
    assert notes[0]["about"] == ["category:groceries"]


def test_run_holds_a_background_part_to_the_real_proxy_rules(tmp_path):
    folder = write_app(tmp_path / "library")
    (folder / "sample").mkdir()
    (folder / "sample" / "http.jsonl").write_text(json.dumps({"host": HOST, "method": "GET", "path": "/v2/loans", "status": 200, "body": {"loans": []}}) + "\n")
    out = asyncio.run(kit.dry_run(folder, "background"))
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



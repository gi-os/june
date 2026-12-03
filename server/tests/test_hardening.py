"""hardening.py: modes, links, secrets in the wrong place, and settings that matter when June is reachable."""

import os
import subprocess
from pathlib import Path

import pytest

from june_server import hardening as h
from june_server.config import ActionSettings, PrivacySettings, ServerSettings, Settings


def levels(found, text=""):
    return {item.level for item in found if text in item.what}


def messages(found):
    return " | ".join(item.what for item in found)


@pytest.fixture
def data(tmp_path):
    folder = tmp_path / "june-data"
    folder.mkdir(mode=0o700)
    os.chmod(folder, 0o700)
    return folder


def put(folder, name, content="x", mode=0o600):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    os.chmod(path, mode)
    return path


def test_a_missing_folder_exposes_nothing(tmp_path):
    found = h.check_permissions(tmp_path / "nothing")
    assert levels(found, "does not exist") == {"ok"}


def test_a_private_folder_with_private_files_is_clean(data):
    put(data, "devices.json")
    put(data, "connect/access.json")
    put(data, "audit.jsonl")
    found = h.check_permissions(data)
    assert "fail" not in levels(found)
    assert levels(found, "Only you can open") == {"ok"}
    assert levels(found, "Secret files") == {"ok"}


def test_a_folder_others_can_open_fails_and_the_fix_closes_it(data):
    os.chmod(data, 0o755)
    found = h.check_permissions(data)
    assert levels(found, "Other accounts on this Mac") == {"fail"}
    assert "chmod 700" in [item for item in found if item.level == "fail"][0].fix
    fixed = h.check_permissions(data, fix=True)
    assert [item.fix for item in fixed if item.level == "fail"][0].startswith("Done: chmod 700")
    assert data.stat().st_mode & 0o777 == 0o700
    assert "fail" not in levels(h.check_permissions(data))


def test_secret_files_that_others_can_read_fail_and_are_fixed_one_by_one(data):
    token = put(data, "devices.json", "[]", 0o644)
    access = put(data, "connect/access.json", "{}", 0o640)
    key = put(data, "tunnel.key", "k", 0o644)
    ordinary = put(data, "wiki/page.md", "hello", 0o644)
    found = h.check_permissions(data)
    bad = [item for item in found if item.level == "fail"]
    assert len(bad) == 3
    assert not any("page.md" in item.path for item in found)
    h.check_permissions(data, fix=True)
    for path in (token, access, key):
        assert path.stat().st_mode & 0o777 == 0o600
    assert ordinary.stat().st_mode & 0o777 == 0o644  # not a secret: left alone


def test_a_browser_profile_folder_must_be_private(data):
    profile = data / "browser"
    profile.mkdir(mode=0o755)
    os.chmod(profile, 0o755)
    (profile / "Cookies").write_text("x")
    found = h.check_permissions(data)
    assert levels(found, "browser folder") == {"fail"}
    h.check_permissions(data, fix=True)
    assert profile.stat().st_mode & 0o777 == 0o700


def test_files_others_can_rewrite_are_a_warning(data):
    put(data, "notes.txt", "x", 0o666)
    found = h.check_permissions(data)
    assert levels(found, "can be changed by other accounts") == {"warn"}


def test_no_finding_ever_holds_file_contents(data):
    secret = "Zq81mXc4TbR7vLp2Nw9HsKd3Fy6JgA5e"
    put(data, "devices.json", secret, 0o644)
    put(data, "extra.token", secret, 0o644)
    text = h.render(h.check_permissions(data, fix=False)) + repr(h.check_permissions(data))
    assert secret not in text


def test_fix_changes_nothing_when_all_is_well(data):
    put(data, "devices.json")
    before = {path: path.stat().st_mode for path in data.rglob("*")}
    h.check_permissions(data, fix=True)
    assert {path: path.stat().st_mode for path in data.rglob("*")} == before


def test_a_link_in_the_workspace_that_leaves_it_is_found(data, tmp_path):
    work = data / "workspace"
    work.mkdir()
    (work / "inside.txt").write_text("x")
    (work / "ok-link").symlink_to(work / "inside.txt")
    assert levels(h.check_permissions(data), "no links that lead out") == {"ok"}
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (work / "out-link").symlink_to(elsewhere)
    found = h.check_permissions(data)
    assert levels(found, "lead outside") == {"warn"}
    assert "out-link" in [item for item in found if "lead outside" in item.what][0].path


def test_a_workspace_others_can_write_fails(data):
    work = data / "workspace"
    work.mkdir()
    os.chmod(work, 0o775)
    assert levels(h.check_permissions(data), "change files in June's workspace") == {"fail"}


def test_the_data_folder_belongs_to_the_account_running_june(data, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(data).st_uid + 1)
    assert levels(h.check_permissions(data), "belongs to another user") == {"fail"}


def test_running_as_root_fails(data, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert levels(h.check_permissions(data), "running as root") == {"fail"}


def test_a_synced_folder_is_a_warning(tmp_path):
    synced = tmp_path / "OneDrive" / "june"
    synced.mkdir(parents=True, mode=0o700)
    os.chmod(synced, 0o700)
    assert levels(h.check_permissions(synced), "sync service") == {"warn"}


def test_a_folder_that_could_be_committed_fails(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    inside = repo / "data"
    inside.mkdir(mode=0o700)
    os.chmod(inside, 0o700)
    assert levels(h.check_permissions(inside), "git does not ignore") == {"fail"}
    (repo / ".gitignore").write_text("data/\n")
    assert levels(h.check_permissions(inside), "git does not ignore") == set()


def test_the_config_file_must_be_private_and_not_tracked(tmp_path):
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    config = repo / "config" / "june.local.toml"
    config.write_text("[server]\n")
    os.chmod(config, 0o644)
    (repo / ".gitignore").write_text("config/*.local.toml\n")
    found = h.check_config = h._check_config(config, False)
    assert levels(found, "readable by others") == {"fail"}
    assert levels(found, "git does not ignore") == set()
    fixed = h._check_config(config, True)
    assert config.stat().st_mode & 0o777 == 0o600
    assert "Done:" in [item.fix for item in fixed if item.level == "fail"][0]
    tracked = repo / "config" / "june.toml"
    tracked.write_text("[server]\n")
    os.chmod(tracked, 0o600)
    assert levels(h._check_config(tracked, False), "git does not ignore") == {"fail"}
    assert levels(h._check_config(repo / "config" / "absent.toml", False), "no config file") == {"ok"}


def test_settings_that_matter_for_a_reachable_server(tmp_path):
    careful = Settings(
        server=ServerSettings(data_dir=tmp_path, host="127.0.0.1", public_url="https://june.example.org", docs=False),
        actions=ActionSettings(daily_spending_cap="50"),
    )
    assert levels(h.check_settings(careful)) == {"ok"}
    loose = Settings(
        server=ServerSettings(data_dir=tmp_path, host="0.0.0.0", public_url="http://june.example.org", docs=True),
        actions=ActionSettings(daily_spending_cap=""),
        privacy=PrivacySettings(work_accounts=True),
    )
    found = h.check_settings(loose)
    assert levels(found, "plain http") == {"fail"}
    for text in ("documentation pages", "every network interface", "no daily spending cap", "Work accounts"):
        assert levels(found, text) == {"warn"}, text


def test_the_claude_app_s_address_counts_as_a_public_one(tmp_path):
    loose = Settings(server=ServerSettings(data_dir=tmp_path, connect_url="http://june.example.org", docs=True), actions=ActionSettings(daily_spending_cap="50"))
    found = h.check_settings(loose)
    assert levels(found, "connect_url is plain http") == {"fail"}
    assert levels(found, "documentation pages") == {"warn"}


def test_a_laptop_with_no_public_address_only_gets_the_spending_warning(tmp_path):
    found = h.check_settings(Settings(server=ServerSettings(data_dir=tmp_path)))
    assert [item.what for item in found] == ["There is no daily spending cap."]


def test_system_check_says_something_on_a_mac_and_nothing_elsewhere(monkeypatch):
    monkeypatch.setattr(h.platform, "system", lambda: "Linux")
    assert h.check_system() == []
    monkeypatch.setattr(h.platform, "system", lambda: "Darwin")

    class Done:
        stdout = "FileVault is Off.\n"

    monkeypatch.setattr(h.subprocess, "run", lambda *args, **kwargs: Done())
    assert levels(h.check_system(), "not encrypted") == {"fail"}
    Done.stdout = "FileVault is On.\n"
    assert levels(h.check_system(), "encrypted") == {"ok"}

    def broken(*args, **kwargs):
        raise OSError("no such tool")

    monkeypatch.setattr(h.subprocess, "run", broken)
    assert levels(h.check_system(), "Could not tell") == {"warn"}


def test_render_puts_the_worst_first_and_shows_the_fix(data):
    found = [
        h.Finding("ok", "All fine."),
        h.Finding("fail", "Broken.", "~/x", "chmod 700 ~/x"),
        h.Finding("warn", "Careful.", fix="Do something."),
    ]
    out = h.render(found).splitlines()
    assert out[0].startswith("FAIL") and "chmod 700 ~/x" in out[1]
    assert out[2].startswith("warn") and out[4].startswith("ok")


def test_check_all_runs_every_part(data, tmp_path):
    settings = Settings(server=ServerSettings(data_dir=data))
    found = h.check_all(settings)
    assert levels(found, "Only you can open") == {"ok"}
    assert levels(found, "spending cap") == {"warn"}


def test_a_relative_config_path_is_checked_like_the_absolute_one(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("*.local.toml\n")
    (tmp_path / "config").mkdir()
    config = tmp_path / "config" / "june.local.toml"
    config.write_text("x")
    monkeypatch.chdir(tmp_path)
    assert h._git_ignores(config) is True
    assert h._git_ignores(Path("config/june.local.toml")) is True

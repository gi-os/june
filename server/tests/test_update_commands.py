"""The two commands the updater runs against a new release: ``june-server config-check`` and ``june-server wait-ready``."""

import http.server
import json
import os
import plistlib
import socket
import threading
from pathlib import Path

import pytest

from june_server import app as app_module
from june_server import cli, started


def write(tmp_path, text: str) -> Path:
    path = tmp_path / "june.toml"
    path.write_text(text, encoding="utf-8")
    return path


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Healthy(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/healthz" else 404)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *args):
        pass


def test_config_check_accepts_a_config_the_server_can_start_on(tmp_path, capsys):
    cli.config_check(["--config", str(write(tmp_path, "[server]\nport = 9100\n"))])
    assert capsys.readouterr().out.startswith("config ok:")


def test_config_check_refuses_with_one_plain_line_and_its_own_exit_code(tmp_path, capsys):
    path = write(tmp_path, '[server]\ngit_commit_email = "june"\n')
    with pytest.raises(SystemExit) as refused:
        cli.config_check(["--config", str(path)])
    assert refused.value.code == cli.REFUSED_CONFIG == 78  # not 1, which is what uv itself exits with when it fails
    err = capsys.readouterr().err
    assert err.startswith("june-server: ") and "git_commit_email" in err
    assert err.count("\n") == 1 and "Traceback" not in err


def test_config_check_refuses_a_config_that_isnt_toml(tmp_path, capsys):
    with pytest.raises(SystemExit) as refused:
        cli.config_check(["--config", str(write(tmp_path, "[server\nport = 1\n"))])
    assert refused.value.code == 78 and "line 1" in capsys.readouterr().err


def test_config_check_names_a_file_that_is_not_there(tmp_path, capsys):
    with pytest.raises(SystemExit) as refused:
        cli.config_check(["--config", str(tmp_path / "nothing.toml")])
    assert refused.value.code == 78 and "june-server: " in capsys.readouterr().err


def test_main_runs_both_commands(tmp_path, capsys):
    path = write(tmp_path, "[server]\nport = 9100\n")
    cli.main(["config-check", "--config", str(path)])
    assert "config ok" in capsys.readouterr().out


def test_wait_ready_returns_when_the_server_answers(tmp_path, capsys):
    port = free_port()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Healthy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        cli.wait_ready(["--config", str(write(tmp_path, f"[server]\nport = {port}\n")), "--seconds", "10"])
    finally:
        server.shutdown()
    assert f"June answers at http://127.0.0.1:{port}" in capsys.readouterr().out


def test_wait_ready_gives_up_with_one_line_when_nothing_answers(tmp_path):
    port = free_port()
    with pytest.raises(SystemExit) as gave_up:
        cli.wait_ready(["--config", str(write(tmp_path, f"[server]\nport = {port}\n")), "--seconds", "1"])
    assert str(gave_up.value) == f"june-server: June did not answer at http://127.0.0.1:{port} within 1 seconds"


def test_wait_ready_looks_at_this_machine_when_the_server_listens_everywhere(tmp_path):
    port = free_port()
    with pytest.raises(SystemExit, match=rf"http://127\.0\.0\.1:{port}"):
        cli.wait_ready(["--config", str(write(tmp_path, f'[server]\nhost = "0.0.0.0"\nport = {port}\n')), "--seconds", "1"])


# --- the config is found the way the service finds it ---------------------------------------------


def service_file(tmp_path, *, config=None, folder=None, env=None) -> Path:
    arguments = ["/somewhere/.venv/bin/june-server"] + (["--config", str(config)] if config else [])
    data = {"Label": "io.github.gi-os.june-server", "ProgramArguments": arguments, "EnvironmentVariables": {"PATH": "/usr/bin", **(env or {})}}
    if folder:
        data["WorkingDirectory"] = str(folder)
    path = tmp_path / "service.plist"
    path.write_bytes(plistlib.dumps(data))
    return path


@pytest.fixture
def where_the_check_runs(tmp_path, monkeypatch):
    """A folder with no config of its own, and none named by the environment: what the updater's own run looks like."""
    monkeypatch.delenv("JUNE_CONFIG", raising=False)
    monkeypatch.delenv("JUNE_HOME", raising=False)
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)
    return nowhere


def test_the_check_uses_the_config_named_in_the_service_file_not_the_one_it_would_find(tmp_path, where_the_check_runs, capsys):
    # A good config in the default place, a bad one where the service really looks. Without the service file the check passes.
    (where_the_check_runs / "config").mkdir()
    (where_the_check_runs / "config" / "june.local.toml").write_text("[server]\nport = 9100\n")
    elsewhere = tmp_path / "somewhere-else" / "june.toml"
    elsewhere.parent.mkdir()
    elsewhere.write_text('[server]\ngit_commit_email = "june"\n')
    cli.config_check([])  # the default place is fine
    capsys.readouterr()
    with pytest.raises(SystemExit) as refused:
        cli.config_check(["--service-plist", str(service_file(tmp_path, config=elsewhere))])
    assert refused.value.code == 78 and "git_commit_email" in capsys.readouterr().err


def test_the_check_takes_the_config_from_the_environment_the_service_sets(tmp_path, where_the_check_runs, capsys):
    bad = write(tmp_path, '[server]\ngit_commit_email = "june"\n')
    with pytest.raises(SystemExit) as refused:
        cli.config_check(["--service-plist", str(service_file(tmp_path, env={"JUNE_CONFIG": str(bad)}))])
    assert refused.value.code == 78


def test_the_check_starts_in_the_folder_the_service_starts_in(tmp_path, where_the_check_runs, capsys):
    folder = tmp_path / "repo"
    (folder / "config").mkdir(parents=True)
    (folder / "config" / "june.local.toml").write_text('[server]\ngit_commit_email = "june"\n')
    with pytest.raises(SystemExit) as refused:
        cli.config_check(["--service-plist", str(service_file(tmp_path, folder=folder))])
    assert refused.value.code == 78  # found the config in that folder, as the service does
    assert Path.cwd().resolve() == folder.resolve()


def test_a_service_file_that_cannot_be_read_is_not_a_refusal_of_the_config(tmp_path, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.config_check(["--service-plist", str(tmp_path / "missing.plist")])
    assert stopped.value.code != 78 and "can't read the service file missing.plist" in str(stopped.value)


def test_a_service_file_with_a_relative_config_flag_or_the_equals_form_is_read(tmp_path, where_the_check_runs):
    good = write(tmp_path, "[server]\nport = 9100\n")
    plist = tmp_path / "service.plist"
    plist.write_bytes(plistlib.dumps({"ProgramArguments": ["june-server", f"--config={good}"]}))
    assert cli.service_view(plist) == good


# --- the start stamp ----------------------------------------------------------------------------------


def test_the_stamp_holds_the_version_and_the_commit_and_is_read_back(tmp_path):
    started.write(tmp_path / "data")
    stamp = started.read(tmp_path / "data")
    assert set(stamp) == {"version", "commit", "at"} and stamp["version"]
    assert stamp["commit"] == started.code_commit()
    assert not (tmp_path / "data" / f"{started.STAMP}.tmp").exists()


def test_a_missing_or_damaged_stamp_reads_as_empty(tmp_path):
    assert started.read(tmp_path) == {}
    (tmp_path / started.STAMP).write_text("{not json")
    assert started.read(tmp_path) == {}
    (tmp_path / started.STAMP).write_text("[1]")
    assert started.read(tmp_path) == {}


def test_start_stamp_prints_the_commit_in_the_stamp_and_nothing_when_there_is_none(tmp_path, capsys):
    path = write(tmp_path, f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    cli.start_stamp(["--config", str(path)])
    assert capsys.readouterr().out == "\n"
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / started.STAMP).write_text(json.dumps({"version": "9.9.9", "commit": "abc123", "at": "now"}))
    cli.start_stamp(["--config", str(path)])
    assert capsys.readouterr().out == "abc123\n"


class Stopped(Exception):
    pass


def test_the_server_writes_its_stamp_before_it_opens_anything(tmp_path, monkeypatch):
    seen = {}

    def create_app(settings):
        seen["stamp"] = started.read(settings.server.data_dir)  # at the moment the app starts to be built
        raise Stopped

    monkeypatch.setattr(app_module, "create_app", create_app)
    path = write(tmp_path, f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    with pytest.raises(Stopped):
        cli.main(["--config", str(path)])
    assert seen["stamp"].get("version") and "commit" in seen["stamp"]


def test_a_server_that_cannot_write_its_stamp_does_not_start(tmp_path, monkeypatch):
    def create_app(settings):
        raise AssertionError("the app was built without a stamp")

    monkeypatch.setattr(app_module, "create_app", create_app)
    blocked = tmp_path / "data"
    blocked.write_text("a file where the data folder should be")
    path = write(tmp_path, f'[server]\ndata_dir = "{blocked}"\n')
    with pytest.raises(SystemExit, match="can't write the start stamp"):
        cli.main(["--config", str(path)])

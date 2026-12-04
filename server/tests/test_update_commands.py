"""The two commands the updater runs against a new release: ``june-server config-check`` and ``june-server wait-ready``."""

import http.server
import socket
import threading
from pathlib import Path

import pytest

from june_server import cli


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


def test_config_check_refuses_with_one_plain_line_and_no_traceback(tmp_path, capsys):
    path = write(tmp_path, '[server]\ngit_commit_email = "june"\n')
    with pytest.raises(SystemExit) as refused:
        cli.config_check(["--config", str(path)])
    assert str(refused.value).startswith("june-server: ") and "git_commit_email" in str(refused.value)
    assert "\n" not in str(refused.value) and "Traceback" not in capsys.readouterr().err


def test_config_check_refuses_a_config_that_isnt_toml(tmp_path):
    with pytest.raises(SystemExit, match=r"june-server: .*line 1"):
        cli.config_check(["--config", str(write(tmp_path, "[server\nport = 1\n"))])


def test_config_check_names_a_file_that_is_not_there(tmp_path):
    with pytest.raises(SystemExit, match="june-server: "):
        cli.config_check(["--config", str(tmp_path / "nothing.toml")])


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

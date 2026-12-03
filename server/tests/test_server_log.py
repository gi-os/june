"""The log of a real ``june-server`` on a scratch config: one plain line a request, and nothing private in it."""

import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

FAKE_KEY = "sk-" + "ant-" + "api03-" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0hJ"  # joined here, never whole in the source
FAKE_CODE, FAKE_STATE = "Qx7" + "code" + "4821", "Zr2" + "state" + "9935"
ACCESS = re.compile(r'INFO: +127\.0\.0\.1:\d+ - "GET (?P<path>.+) HTTP/1\.1" (?P<status>\d{3})')


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _get(port: int, path: str) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as answer:
            return answer.status
    except urllib.error.HTTPError as error:
        return error.code


def _serve(tmp_path, port: int):
    config = tmp_path / "config.toml"
    config.write_text(f'[server]\nhost = "127.0.0.1"\nport = {port}\ndata_dir = "{tmp_path / "data"}"\n\n[worker]\nenabled = false\n')
    env = {name: value for name, value in os.environ.items() if name not in ("JUNE_CONFIG", "JUNE_PAIR_CODE")}
    env["HOME"], env["PYTHONIOENCODING"] = str(tmp_path), "utf-8"
    out = open(tmp_path / "server.log", "wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "june_server.cli", "--config", str(config)], cwd=tmp_path, env=env, stdout=out, stderr=subprocess.STDOUT
    )
    return server, out


def _ready(server, port: int) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        assert server.poll() is None, "the server stopped while starting"
        try:
            if _get(port, "/healthz") == 200:
                return
        except OSError:  # not listening yet
            pass
        time.sleep(0.2)
    raise AssertionError("the server did not start within a minute")


def _stop(server) -> None:
    server.terminate()  # SIGTERM, as the background service is stopped
    try:
        server.wait(timeout=30)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


def test_each_request_writes_one_plain_redacted_line(tmp_path):
    port = _free_port()
    server, out = _serve(tmp_path, port)
    requests = [
        ("/healthz?probe=1", 200),  # a query string
        ("/no/such/page", 404),  # a route that is not there
        ("/v1/today", 401),  # a route that needs a device token
        (f"/connectors/callback?code={FAKE_CODE}&state={FAKE_STATE}", 400),  # a sign-in that has expired
        (f"/healthz?key={FAKE_KEY}", 200),  # a key in the address
    ]
    try:
        _ready(server, port)
        for path, status in requests:
            assert _get(port, path) == status
    finally:
        _stop(server)
        out.close()

    log = (tmp_path / "server.log").read_text(encoding="utf-8")
    assert "Logging error" not in log and "Traceback" not in log
    assert FAKE_CODE not in log and FAKE_STATE not in log and FAKE_KEY not in log
    lines = log.splitlines()
    serving = next(n for n, line in enumerate(lines) if "Uvicorn running on" in line)
    stopping = next(n for n, line in enumerate(lines) if "Shutting down" in line)
    between = lines[serving + 1 : stopping]
    assert [ACCESS.fullmatch(line) is not None for line in between] == [True] * len(between), between
    assert [(m["path"], int(m["status"])) for m in map(ACCESS.fullmatch, between)] == [
        ("/healthz", 200),  # the one that found the server up
        ("/healthz?probe=1", 200),
        ("/no/such/page", 404),
        ("/v1/today", 401),
        ("/connectors/callback?code=…&state=…", 400),  # the sign-in code and state are hidden
        ("/healthz?key=[key removed]", 200),  # the log redaction is installed in the real server
    ]

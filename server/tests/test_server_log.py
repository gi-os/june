"""The log of a real ``june-server`` on a scratch config: one plain line a request, and nothing private in it."""

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

FAKE_KEY = "sk-" + "ant-" + "api03-" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0hJ"  # joined here, never whole in the source
FAKE_CODE, FAKE_STATE = "Qx7" + "code" + "4821", "Zr2" + "state" + "9935"
PAIR_CODE = "Wv5" + "pair" + "Kd8"  # a fixed pairing code, as for development: letters, so no redaction could hide it
ACCESS = re.compile(r'INFO: +127\.0\.0\.1:\d+ - "(?P<method>[A-Z]+) (?P<path>.+) HTTP/1\.1" (?P<status>\d{3})')


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _call(port: int, path: str, body: dict | None = None) -> tuple[int, dict | None]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, json.loads(answer.read() or b"null") if data else None
    except urllib.error.HTTPError as error:
        return error.code, None


def _serve(tmp_path, port: int):
    config = tmp_path / "config.toml"
    config.write_text(f'[server]\nhost = "127.0.0.1"\nport = {port}\ndata_dir = "{tmp_path / "data"}"\n\n[worker]\nenabled = false\n')
    env = {name: value for name, value in os.environ.items() if name not in ("JUNE_CONFIG", "JUNE_PAIR_CODE")}
    env["HOME"], env["PYTHONIOENCODING"], env["JUNE_PAIR_CODE"] = str(tmp_path), "utf-8", PAIR_CODE
    out = open(tmp_path / "server.log", "wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "june_server.cli", "--config", str(config)], cwd=tmp_path, env=env, stdout=out, stderr=subprocess.STDOUT
    )
    return server, out


def _ready(server, port: int) -> None:
    deadline = time.monotonic() + 150  # a busy machine can take a while to import the app
    while time.monotonic() < deadline:
        assert server.poll() is None, "the server stopped while starting"
        try:
            if _call(port, "/healthz")[0] == 200:
                return
        except OSError:  # not listening yet
            pass
        time.sleep(0.2)
    raise AssertionError("the server did not start within two and a half minutes")


def _stop(server) -> None:
    server.terminate()  # SIGTERM, as the background service is stopped
    try:
        server.wait(timeout=30)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


@pytest.mark.timeout(180)  # it starts a whole server
def test_each_request_writes_one_plain_redacted_line(tmp_path):
    port = _free_port()
    server, out = _serve(tmp_path, port)
    try:
        _ready(server, port)
        assert _call(port, "/healthz?probe=1")[0] == 200  # a query string
        assert _call(port, "/no/such/page")[0] == 404  # a route that is not there
        assert _call(port, "/v1/today")[0] == 401  # a route that needs a device token
        assert _call(port, f"/connectors/callback?code={FAKE_CODE}&state={FAKE_STATE}")[0] == 400  # a sign-in that has expired
        assert _call(port, f"/no/such/{FAKE_KEY}")[0] == 404  # a key in the path
        assert _call(port, "/pair")[0] == 200  # the page a pairing link opens: the code stays after "#", in the browser
        status, paired = _call(port, "/v1/pair", {"code": PAIR_CODE, "device_name": "Test phone"})
        assert status == 200 and paired["token"]
    finally:
        _stop(server)
        out.close()

    log = (tmp_path / "server.log").read_text(encoding="utf-8")
    assert "Logging error" not in log and "Traceback" not in log
    for secret in (FAKE_CODE, FAKE_STATE, FAKE_KEY, PAIR_CODE, paired["token"]):
        assert secret not in log
    lines = log.splitlines()
    serving = next(n for n, line in enumerate(lines) if "Uvicorn running on" in line)
    stopping = next(n for n, line in enumerate(lines) if "Shutting down" in line)
    found = [(m["method"], m["path"], int(m["status"])) if (m := ACCESS.fullmatch(line)) else line for line in lines[serving + 1 : stopping]]
    assert found == [
        ("GET", "/healthz", 200),  # the one that found the server up
        ("GET", "/healthz", 200),  # the path only: no query string, ever
        ("GET", "/no/such/page", 404),
        ("GET", "/v1/today", 401),
        ("GET", "/connectors/callback", 400),  # no sign-in code or state
        ("GET", "/no/such/[key removed]", 404),  # the log redaction is installed in the real server
        ("GET", "/pair", 200),
        "A device paired.",
        ("POST", "/v1/pair", 200),
    ]

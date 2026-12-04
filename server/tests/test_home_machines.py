"""Looking at the real home machines: /status with a config file, the check
command, and the container's health route."""

import dataclasses
import http.server
import json
import threading

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import ok
from june_server import probe
from june_server.app import create_app
from june_server.cli import main
from june_server.config import GpuSettings, MacSettings


@pytest.fixture
def model_server():
    """A stand-in for the model server on the GPU box: it lists two models."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            listed = {"data": [{"id": "gpt-oss-120b"}, {"id": "some-other-model"}]}
            body = json.dumps(listed if self.path == "/v1/models" else {}).encode()
            self.send_response(200 if self.path == "/v1/models" else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1", server.server_address[1]
    server.shutdown()


def status_with(settings, tmp_path, **changes):
    configured = dataclasses.replace(settings, source=tmp_path / "june.local.toml", **changes)
    with TestClient(create_app(configured), client=("127.0.0.1", 50000)) as client:
        token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
        body = ok(client.get("/v1/status", headers={"Authorization": f"Bearer {token}"}), contract.STATUS)
    return {machine["role"]: machine for machine in body["machines"]}, {model["id"]: model for model in body["models"]}


def test_without_a_config_the_status_is_sample_data(client):
    body = ok(client.get("/v1/status"), contract.STATUS)
    assert [machine["online"] for machine in body["machines"]] == [True, True, False]


def test_status_reports_the_machines_that_answer(settings, tmp_path, model_server, monkeypatch):
    url, port = model_server
    monkeypatch.setattr(probe, "reach", lambda host, *args, **more: "up" if probe.socket.create_connection(("127.0.0.1", port), timeout=1).close() is None else "down")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-value-not-a-key")
    machines, models = status_with(settings, tmp_path, gpu=GpuSettings(base_url=url), mac=MacSettings(ssh_host="mac"))
    assert machines["gpu"]["online"] and machines["gpu"]["detail"] == "2 models ready"
    assert machines["server"]["online"] and machines["mac"]["online"]
    # Ready means the GPU box really lists it; the cloud models follow the key.
    assert models[settings.gpu.main_model]["ready"] is True
    assert models[settings.gpu.fast_model]["ready"] is False
    assert models[settings.claude.default_model]["ready"] is True


def test_status_says_so_when_nothing_answers(settings, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(probe, "reach", lambda *args, **more: "down")
    nobody = GpuSettings(base_url="http://127.0.0.1:9/v1")  # nothing listens on the discard port
    machines, models = status_with(settings, tmp_path, gpu=nobody, mac=MacSettings(ssh_host="mac"))
    assert not machines["gpu"]["online"] and not machines["mac"]["online"]
    assert machines["server"]["online"]
    assert not any(model["ready"] for model in models.values())

    machines, _ = status_with(settings, tmp_path)  # a config file that names no machines
    assert "config" in machines["gpu"]["detail"] and "config" in machines["mac"]["detail"]


def test_looks_are_remembered_for_a_moment(settings, model_server, monkeypatch):
    url, _ = model_server
    looks = []
    real = probe.look_at
    monkeypatch.setattr(probe, "look_at", lambda *args, **more: looks.append(1) or real(*args, **more))
    probes = probe.Probes(dataclasses.replace(settings, gpu=GpuSettings(base_url=url)))
    assert probes.gpu_models() == probes.gpu_models() == ["gpt-oss-120b", "some-other-model"]
    assert len(looks) == 1


def test_only_web_addresses_are_looked_at():
    assert probe.models_at("file:///etc/hostname") is None
    assert probe.models_at("not a url") is None
    assert probe.uptime(30) == "Just started" and probe.uptime(3700) == "Up 1 hour" and probe.uptime(200000) == "Up 2 days"


def write_config(tmp_path, gpu_url):
    path = tmp_path / "june.local.toml"
    path.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n\n[machines.gpu]\nbase_url = "{gpu_url}"\nmain_model = "gpt-oss-120b"\nfast_model = "missing-model"\n')
    return path


def test_check_says_what_to_fix(tmp_path, model_server, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(SystemExit) as stopped:
        main(["check", "--config", str(write_config(tmp_path, model_server[0]))])
    said = capsys.readouterr().out
    assert "ok  GPU box" in said and "ok  Main model" in said
    assert "!!  Fast model   missing-model is not on the GPU box" in said
    assert "--  Mac" in said and "not set" in said
    assert str(stopped.value.code) == "1 thing to fix."


def test_check_never_prints_the_key(tmp_path, model_server, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-secret-that-must-not-appear")
    path = write_config(tmp_path, model_server[0])
    path.write_text(path.read_text().replace("missing-model", "some-other-model"))
    main(["check", "--config", str(path)])
    said = capsys.readouterr().out
    assert "$ANTHROPIC_API_KEY is set" in said and "Nothing to fix." in said
    assert "a-secret-that-must-not-appear" not in said


def test_check_with_a_config_that_cannot_be_read(tmp_path):
    with pytest.raises(SystemExit, match="cannot read the config"):
        main(["check", "--config", str(tmp_path / "nope.toml")])
    broken = tmp_path / "broken.toml"
    broken.write_text("[server\n")
    with pytest.raises(SystemExit, match="cannot read the config"):
        main(["check", "--config", str(broken)])


def test_the_health_route_says_only_that_the_server_is_up(anon):
    response = anon.get("/healthz")
    assert (response.status_code, response.json()) == (200, {"ok": True})
    assert "/healthz" not in anon.app.openapi()["paths"]

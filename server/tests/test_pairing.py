"""Pairing, device tokens and status."""

import dataclasses
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import empty, fails, ok
from june_server.app import create_app
from june_server.cli import main
from june_server.devices import Devices, DevicesFileError
from june_server.errors import ApiError

PROTECTED = [
    "/v1/status",
    "/v1/today",
    "/v1/days/2026-11-30",
    "/v1/days?from=2026-11-01&to=2026-11-30",
    "/v1/chat/messages",
    "/v1/wiki/pages",
    "/v1/wiki/pages/pg_sam",
    "/v1/map",
    "/v1/map/boards/bd_people",
    "/v1/learned/nights",
    "/v1/agents",
    "/v1/tasks",
    "/v1/tasks/task_0001/events",
    "/v1/today/stream",
    "/v1/setup",
    "/v1/setup/questions",
    "/v1/setup/profile",
    "/v1/proposals",
    "/v1/proposals/prop_latte",
    "/v1/drafts/drf_cabin_photos",
    "/v1/settings/privacy",
    "/v1/meetings",
    "/v1/money",
]


@pytest.mark.parametrize("path", PROTECTED)
def test_no_token_no_answer(anon, path):
    response = anon.get(path)
    fails(response, 401, "unauthorized")
    assert response.headers["www-authenticate"] == "Bearer"


def test_writes_need_a_token_too(anon):
    fails(anon.post("/v1/chat/messages", json={"text": "hello"}), 401, "unauthorized")
    fails(anon.patch("/v1/wiki/pages/pg_sam", json={"summary": "x"}), 401, "unauthorized")
    fails(anon.post("/v1/tasks", json={"title": "t", "agent_id": "local", "prompt": "p"}), 401, "unauthorized")


def test_an_unknown_token_is_refused(anon):
    response = anon.get("/v1/today", headers={"Authorization": "Bearer not-a-real-token"})
    fails(response, 401, "unauthorized")


def test_pairing_gives_a_token_that_works(anon):
    body = ok(anon.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}), contract.PAIR)
    response = anon.get("/v1/status", headers={"Authorization": f"Bearer {body['token']}"})
    ok(response, contract.STATUS)


def test_a_wrong_code_is_refused(anon):
    fails(anon.post("/v1/pair", json={"code": "000000", "device_name": "iPhone"}), 401, "invalid_code")


def test_pairing_needs_both_fields(anon):
    fails(anon.post("/v1/pair", json={"code": PAIR_CODE}), 422, "invalid_request")
    fails(anon.post("/v1/pair", json={"device_name": "iPhone"}), 422, "invalid_request")


def test_a_paired_device_survives_a_restart(settings):
    with TestClient(create_app(settings)) as first:
        token = first.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
    with TestClient(create_app(settings)) as second:
        ok(second.get("/v1/status", headers={"Authorization": f"Bearer {token}"}), contract.STATUS)


def test_the_token_itself_is_not_stored(settings):
    with TestClient(create_app(settings)) as client:
        token = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}).json()["token"]
    saved = (settings.server.data_dir / "devices.json").read_text()
    assert token not in saved


def test_a_random_code_works_once(settings):
    app = create_app(dataclasses.replace(settings, pair_code=None))
    code = app.state.devices.code
    assert len(code) == 6 and code.isdigit()
    with TestClient(app) as client:
        ok(client.post("/v1/pair", json={"code": code, "device_name": "iPhone"}), contract.PAIR)
        assert app.state.devices.code != code
        fails(client.post("/v1/pair", json={"code": code, "device_name": "iPad"}), 401, "invalid_code")


def test_a_random_code_changes_after_five_wrong_guesses(settings):
    app = create_app(dataclasses.replace(settings, pair_code=None))
    code = app.state.devices.code
    wrong = "000000" if code != "000000" else "111111"
    with TestClient(app) as client:
        for _ in range(5):
            fails(client.post("/v1/pair", json={"code": wrong, "device_name": "iPhone"}), 401, "invalid_code")
        assert app.state.devices.code != code
        fails(client.post("/v1/pair", json={"code": code, "device_name": "iPhone"}), 401, "invalid_code")


class Clock:
    """A clock the test moves by hand."""

    def __init__(self):
        self.time = 1000.0

    def __call__(self):
        return self.time


def refused(devices, code):
    with pytest.raises(ApiError) as error:
        devices.pair(code, "iPhone")
    assert (error.value.status, error.value.code) == (401, "invalid_code")


def test_guessing_gets_slower_every_time(tmp_path):
    clock = Clock()
    devices = Devices(tmp_path, now=clock)

    def five_wrong_codes():
        wrong = "000000" if devices.code != "000000" else "111111"
        for _ in range(5):
            refused(devices, wrong)

    # First five wrong codes: a new code, and a minute's pause in which even
    # the right code is refused.
    five_wrong_codes()
    refused(devices, devices.code)
    clock.time += 59
    refused(devices, devices.code)
    clock.time += 2
    # Wrong again straight away: the pause doubles.
    five_wrong_codes()
    clock.time += 61
    refused(devices, devices.code)
    clock.time += 60
    assert devices.pair(devices.code, "iPhone")
    # A good pairing wipes the slate: back to a minute.
    five_wrong_codes()
    clock.time += 61
    assert devices.pair(devices.code, "iPad")


def test_a_fixed_code_turns_pairing_off_after_five_wrong_codes(settings):
    with TestClient(create_app(settings)) as client:
        for _ in range(5):
            fails(client.post("/v1/pair", json={"code": "000000", "device_name": "iPhone"}), 401, "invalid_code")
        # Even the right code is refused now, until a restart.
        fails(client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}), 401, "invalid_code")
    with TestClient(create_app(settings)) as restarted:
        ok(restarted.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "iPhone"}), contract.PAIR)


def test_one_code_pairs_one_device_even_when_two_ask_at_once(tmp_path):
    devices = Devices(tmp_path)
    code = devices.code

    def attempt(name):
        try:
            return devices.pair(code, name)
        except ApiError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        tokens = [token for token in pool.map(attempt, [f"Phone {number}" for number in range(8)]) if token]
    assert len(tokens) == 1


def test_forget_this_phone(client, settings):
    ok(client.get("/v1/status"), contract.STATUS)
    empty(client.delete("/v1/pair"))
    # The token stops working at once, and is gone from disk.
    fails(client.get("/v1/status"), 401, "unauthorized")
    fails(client.delete("/v1/pair"), 401, "unauthorized")
    assert json.loads((settings.server.data_dir / "devices.json").read_text()) == {}


def test_forgetting_one_phone_leaves_the_others(anon):
    def pair(name):
        return anon.post("/v1/pair", json={"code": PAIR_CODE, "device_name": name}).json()["token"]

    phone, tablet = {"Authorization": f"Bearer {pair('iPhone')}"}, {"Authorization": f"Bearer {pair('iPad')}"}
    empty(anon.delete("/v1/pair", headers=phone))
    fails(anon.get("/v1/today", headers=phone), 401, "unauthorized")
    ok(anon.get("/v1/today", headers=tablet), contract.TODAY)


def test_a_damaged_devices_file_is_explained_in_one_line(settings, tmp_path, monkeypatch, capsys):
    settings.server.data_dir.mkdir(parents=True)
    (settings.server.data_dir / "devices.json").write_text("{ not json")
    with pytest.raises(DevicesFileError, match="damaged"):
        create_app(settings)

    # The command says so and stops, without a traceback.
    monkeypatch.delenv("JUNE_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main([])
    assert "devices.json is damaged" in str(stopped.value.code)


def test_status(client, settings):
    body = ok(client.get("/v1/status"), contract.STATUS)
    assert {machine["role"] for machine in body["machines"]} == {"gpu", "server", "mac"}
    ids = {model["id"] for model in body["models"]}
    # Model names come from config, never from code.
    assert {settings.gpu.main_model, settings.claude.default_model, settings.claude.hard_model} <= ids

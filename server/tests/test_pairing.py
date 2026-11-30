"""Pairing, device tokens and status."""

import dataclasses

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import fails, ok
from june_server.app import create_app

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
        fails(client.post("/v1/pair", json={"code": code, "device_name": "iPhone"}), 401, "invalid_code")


def test_status(client, settings):
    body = ok(client.get("/v1/status"), contract.STATUS)
    assert {machine["role"] for machine in body["machines"]} == {"gpu", "server", "mac"}
    ids = {model["id"] for model in body["models"]}
    # Model names come from config, never from code.
    assert {settings.gpu.main_model, settings.claude.default_model, settings.claude.hard_model} <= ids

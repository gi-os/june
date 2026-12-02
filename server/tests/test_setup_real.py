"""Setup on a real home server (a config file was loaded): real sources only."""

import dataclasses

import pytest
from fastapi.testclient import TestClient

from conftest import PAIR_CODE
from june_server.app import create_app


def _client(settings):
    client = TestClient(create_app(settings), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    return client


@pytest.fixture
def real(settings, tmp_path):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    real_settings = dataclasses.replace(settings, source=config)
    client = _client(real_settings)
    yield client, real_settings
    client.__exit__(None, None, None)


def sources(client):
    return {source["id"]: source for source in client.get("/v1/setup").json()["sources"]}


def test_every_source_starts_off(real):
    client, _ = real
    setup = client.get("/v1/setup").json()
    assert {source["status"] for source in setup["sources"]} == {"off"}
    assert setup["stage"] == "connect"
    assert client.get("/v1/setup/questions").json() == []
    assert client.get("/v1/setup/profile").json() == []
    assert setup["progress"] == {"items_read": 0, "pages_made": 0}


def test_sources_the_server_cant_read_yet_say_so(real):
    client, _ = real
    for source_id in ("notes",):  # mail and Messages are read now: see test_mail_and_messages.py
        response = client.post(f"/v1/sources/{source_id}/connect", json={})
        assert response.status_code == 409 and response.json()["error"]["code"] == "conflict"
        assert (sources(client)[source_id]["status"], sources(client)[source_id]["detail"]) == ("off", "Not built yet")


def test_a_phone_source_stays_on_after_a_restart(real):
    client, settings = real
    assert client.post("/v1/sources/calendar/connect", json={}).json() == {"next": "on_phone"}
    client.post("/v1/ingest", json={"source": "calendar", "items": [
        {"id": "e1", "kind": "event", "at": "2026-11-20T18:30:00Z", "title": "Dinner", "people": ["Robin Vale"]},
        {"id": "e2", "kind": "event", "at": "2026-11-21T09:00:00Z", "title": "Dentist"},
    ]})  # fmt: skip
    assert (sources(client)["calendar"]["status"], sources(client)["calendar"]["items"]) == ("on", 2)
    progress = client.get("/v1/setup").json()["progress"]
    assert progress == {"items_read": 2, "pages_made": 2}  # Robin Vale and Calendar

    again = _client(settings)  # the server restarts on the same data folder
    try:
        calendar = sources(again)["calendar"]
        assert (calendar["status"], calendar["items"]) == ("on", 2)
        assert sources(again)["contacts"]["status"] == "off"
    finally:
        again.__exit__(None, None, None)


def test_forgetting_a_source_takes_out_what_it_taught(real):
    client, _ = real
    client.post("/v1/sources/calendar/connect", json={})
    client.post("/v1/ingest", json={"source": "calendar", "items": [
        {"id": "e1", "kind": "event", "at": "2026-11-20T18:30:00Z", "title": "Dinner", "people": ["Robin Vale"]},
    ]})  # fmt: skip
    state = client.app.state.june
    assert [fact.text for fact in state.mine.store.find("Robin Vale").facts] == ["Dinner with Robin Vale"]
    assert client.delete("/v1/sources/calendar", params={"forget": "true"}).status_code == 204
    assert state.mine.store.find("Robin Vale").facts == []
    assert state.importer.items("calendar") == {}
    assert sources(client)["calendar"]["status"] == "off"

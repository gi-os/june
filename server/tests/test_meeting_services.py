"""Meetings from a notes service you already use (contract 0.6), against a mock MCP notes server."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from helpers import fails, ok
from june_server.app import create_app
from june_server.config import MeetingServiceSettings, PrivacySettings, YouSettings
from june_server.notes_service import found
from mock_notes_server import Running

TOKEN_ENV = "JUNE_TEST_NOTES_TOKEN"


@pytest.fixture
def notes():
    with Running(token="test-token") as running:
        yield running


def configured(settings, tmp_path, url, work_accounts=True):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    service = MeetingServiceSettings(id="svc_notes", name="Notes", url=url, space="work", token_env=TOKEN_ENV)
    return dataclasses.replace(
        settings, source=config, you=YouSettings(name="Sam"), meeting_services=(service,),
        privacy=PrivacySettings(work_accounts=work_accounts),
    )


@pytest.fixture
def june(settings, tmp_path, notes, monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, "test-token")
    real = configured(settings, tmp_path, notes.url)
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as client:
        paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
        client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
        assert client.post("/v1/sources/svc_notes/connect", json={}).json() == {"next": "done"}
        client.data_dir = real.server.data_dir
        yield client


def day(offset: int) -> str:
    return (dt.date.today() + dt.timedelta(days=offset)).isoformat()


def service_meeting(client, title: str, offset: int) -> dict:
    meetings = ok(client.get("/v1/meetings", params={"date": day(offset)}), [contract.MEETING])
    return next(m for m in meetings if m["title"] == title)


def test_the_service_is_a_work_source_in_setup(june):
    setup = ok(june.get("/v1/setup"), contract.SETUP)
    source = next(s for s in setup["sources"] if s["id"] == "svc_notes")
    assert source == {"id": "svc_notes", "name": "Notes", "where": "server", "status": "on", "items": 3, "kind": "meetings", "space": "work"}
    privacy = ok(june.get("/v1/settings/privacy"), contract.PRIVACY)
    assert privacy["spaces"] == [{"id": "work", "label": "Work", "cloud": "never", "keep_action_items": False, "sources": ["svc_notes"]}]


def test_meetings_are_links_and_notes_are_read_when_opened(june):
    listed = service_meeting(june, "Pricing review", -1)
    assert listed["service"] == {"source_id": "svc_notes", "name": "Notes", "url": "https://notes.example.com/m/101"}
    assert listed["space"] == "work" and listed["recording"] == "none" and "notes" not in listed
    assert listed["people"] == [{"name": "Sam"}, {"name": "Robin"}]

    opened = ok(june.get(f"/v1/meetings/{listed['id']}"), contract.MEETING)
    assert opened["notes"]["decisions"] == ["Two plans, not three", "Annual discount stays at 10%"]
    assert opened["notes"]["owed"] == [{"text": "Send Robin the quote", "due": day(2), "to": "Robin"}]  # only yours
    assert opened["notes"]["action_items"] == ["Send Robin the quote", "Update the pricing page"]


def test_no_transcript_or_email_ever_comes_through(june):
    first = service_meeting(june, "Launch planning", -7)
    text = json.dumps([first, june.get(f"/v1/meetings/{first['id']}").json(), june.get("/v1/today").json()])
    assert "transcript" not in text and "whole transcript" not in text and "@notes" not in text


def test_june_does_not_record_a_meeting_the_service_records(june):
    meeting = service_meeting(june, "Pricing review", -1)
    fails(june.post(f"/v1/meetings/{meeting['id']}/recording", content=b"audio", headers={"Content-Type": "audio/mp4"}), 409, "conflict")


def test_what_you_owe_is_on_today(june):
    today = ok(june.get("/v1/today"), contract.TODAY)
    owed = [card for card in today["cards"] if card["kind"] == "promise"]
    weekday = (dt.date.today() + dt.timedelta(days=2)).strftime("%A")
    assert [card["title"] for card in owed] == [f"Send Robin the quote by {weekday}", f"Book the venue, due {dt.date.today() - dt.timedelta(days=2):%b %-d}"]
    assert all(card["tag"] == "You owe · Notes" for card in owed)
    pricing = service_meeting(june, "Pricing review", -1)
    assert owed[0]["actions"] == [{"id": "act_open", "label": "Open", "kind": "link", "target": f"june://meetings/{pricing['id']}"}]
    assert owed[0]["sources"][0]["kind"] == "meeting" and owed[0]["sources"][0]["url"] == "https://notes.example.com/m/101"


def test_prep_comes_from_earlier_meetings_with_the_same_people(june):
    soon = dt.datetime.now().astimezone() + dt.timedelta(hours=1)
    meeting = service_meeting(june, "Launch check-in", (soon.date() - dt.date.today()).days)
    assert "Last met" in meeting["prep"]["summary"] and "Pricing review" in meeting["prep"]["summary"]
    assert [doc["title"] for doc in meeting["prep"]["docs"]] == ["Pricing review", "Launch planning"]
    assert "You: Send Robin the quote" in meeting["prep"]["open_items"]
    prep = [card for card in june.get("/v1/today").json()["cards"] if card["tag"] == "Prep · Notes"]
    assert prep and prep[0]["actions"][0]["target"] == f"june://meetings/{meeting['id']}"


def test_work_action_items_are_saved_only_when_you_allow_it(june):
    owed_file = june.data_dir / "connectors" / "svc_notes.owed.json"
    assert not owed_file.exists()
    fails(june.patch("/v1/settings/privacy", json={"spaces": [{"id": "home", "keep_action_items": True}]}), 422, "invalid_request")
    changed = ok(june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": True}]}), contract.PRIVACY)
    assert changed["spaces"][0]["keep_action_items"] is True and changed["spaces"][0]["cloud"] == "never"
    june.post("/v1/sources/svc_notes/connect", json={})  # reads the service again
    saved = owed_file.read_text()
    assert "Send Robin the quote" in saved and "Book the venue" in saved
    assert "Update the pricing page" not in saved and "summary" not in saved and "Two plans" not in saved

    june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": False}]})
    june.post("/v1/sources/svc_notes/connect", json={})
    assert not owed_file.exists()


def test_signing_out_and_forgetting(june):
    june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": True}]})
    june.post("/v1/sources/svc_notes/connect", json={})
    assert june.delete("/v1/sources/svc_notes", params={"forget": "true"}).status_code == 204
    assert not (june.data_dir / "connectors" / "svc_notes.owed.json").exists()
    assert all(m.get("service") is None for m in june.get("/v1/meetings", params={"date": day(-1)}).json())


def test_work_meetings_stay_off_the_cloud(june):
    assert june.app.state.june.privacy.route("auto", "search the web for news about my meeting", 0).where == "local"


def test_work_accounts_off_in_config_keeps_it_off(settings, tmp_path, notes, monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, "test-token")
    real = configured(settings, tmp_path, notes.url, work_accounts=False)
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as client:
        client.headers["Authorization"] = "Bearer " + client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Phone"}).json()["token"]
        source = next(s for s in client.get("/v1/setup").json()["sources"] if s["id"] == "svc_notes")
        assert source["status"] == "off"
        fails(client.post("/v1/sources/svc_notes/connect", json={}), 409, "conflict")


def test_a_service_that_wont_let_june_in_is_an_error_not_a_crash(settings, tmp_path, notes, monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    real = configured(settings, tmp_path, notes.url)
    with TestClient(create_app(real), client=("127.0.0.1", 50000)) as client:
        client.headers["Authorization"] = "Bearer " + client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Phone"}).json()["token"]
        fails(client.post("/v1/sources/svc_notes/connect", json={}), 503, "unavailable")
        source = next(s for s in client.get("/v1/setup").json()["sources"] if s["id"] == "svc_notes")
        assert source["status"] == "error"


def test_common_field_names_are_understood():
    meeting = found({
        "meeting_id": 7, "subject": "Standup", "start": "2026-12-01T09:00:00Z",
        "participants": [{"display_name": "Robin"}, "someone@notes"],
        "tasks": [{"title": "Fix the build", "assigned_to": {"name": "Sam"}, "due_at": "2026-12-03T17:00:00Z"}],
        "link": "http://insecure.example.com/7",
    })
    assert meeting.ext_id == "7" and meeting.title == "Standup" and meeting.people == ["Robin"]
    assert meeting.ends_at - meeting.starts_at == dt.timedelta(minutes=30)
    assert meeting.items[0].owner == "Sam" and meeting.items[0].due == dt.date(2026, 12, 3)
    assert meeting.url is None  # links back must be https
    assert found({"title": "No id"}) is None


def test_a_signed_out_service_shows_nothing(june):
    meeting = service_meeting(june, "Pricing review", -1)
    assert june.delete("/v1/sources/svc_notes").status_code == 204
    fails(june.get(f"/v1/meetings/{meeting['id']}"), 404, "not_found")


def test_a_meeting_deleted_in_the_service_is_gone_here(june, monkeypatch):
    from june_server.notes_service import Service

    meeting = service_meeting(june, "Pricing review", -1)
    reading = Service.read_list

    async def without_pricing(self, start, end):
        return [m for m in await reading(self, start, end) if m.title != "Pricing review"]

    monkeypatch.setattr(Service, "read_list", without_pricing)
    june.post("/v1/sources/svc_notes/connect", json={})
    assert all(m["title"] != "Pricing review" for m in june.get("/v1/meetings", params={"date": day(-1)}).json())
    fails(june.get(f"/v1/meetings/{meeting['id']}"), 404, "not_found")
    assert not [c for c in june.get("/v1/today").json()["cards"] if "quote" in c["title"]]


def test_saved_items_outlast_the_window_june_reads(june):
    june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": True}]})
    owed_file = june.data_dir / "connectors" / "svc_notes.owed.json"
    old = {"m-1": {"title": "Kickoff", "at": "2020-01-06T10:00:00+00:00", "url": None, "owed": [{"text": "Old promise", "due": None, "to": None}]}}
    owed_file.parent.mkdir(parents=True, exist_ok=True)
    owed_file.write_text(json.dumps(old))
    june.post("/v1/sources/svc_notes/connect", json={})
    saved = json.loads(owed_file.read_text())
    assert "m-1" in saved and "m-101" in saved


def test_changed_notes_reach_today(june, monkeypatch):
    from june_server.notes_service import Service

    reading = Service.read_one

    async def edited(self, ext_id):
        meeting = await reading(self, ext_id)
        if meeting and ext_id == "m-101":
            meeting.items = [item for item in meeting.items if "quote" not in item.text]
        return meeting

    monkeypatch.setattr(Service, "read_one", edited)
    june.post("/v1/sources/svc_notes/connect", json={})
    assert not [c for c in june.get("/v1/today").json()["cards"] if "quote" in c["title"]]


def test_one_meeting_failing_does_not_stop_the_rest(june, monkeypatch):
    from june_server.notes_service import Service

    reading, listing = Service.read_one, Service.read_list

    async def broken(self, ext_id):
        if ext_id == "m-101":
            raise RuntimeError("the service is having a bad day")
        return await reading(self, ext_id)

    async def renamed(self, start, end):
        meetings = await listing(self, start, end)
        for meeting in meetings:
            if meeting.ext_id == "m-102":
                meeting.title = "Launch check-in (moved)"
        return meetings

    monkeypatch.setattr(Service, "read_one", broken)
    monkeypatch.setattr(Service, "read_list", renamed)
    june.post("/v1/sources/svc_notes/connect", json={})
    soon = dt.datetime.now().astimezone() + dt.timedelta(hours=1)
    assert service_meeting(june, "Launch check-in (moved)", (soon.date() - dt.date.today()).days)
    assert [c for c in june.get("/v1/today").json()["cards"] if "quote" in c["title"]]  # what June had before


def test_saved_files_are_private_from_the_start(tmp_path, monkeypatch):
    import os

    from june_server import notes_service

    made = []
    opening = os.open

    def watch(path, flags, mode=0o777, *args, **kwargs):
        made.append(mode)
        return opening(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(notes_service.os, "open", watch)
    notes_service._write_private(tmp_path / "x" / "tokens.json", "{}")
    assert made == [0o600] and (tmp_path / "x" / "tokens.json").stat().st_mode & 0o777 == 0o600


def test_the_today_stream_starts_with_the_same_cards(june):
    from helpers import live

    wanted = [card["id"] for card in june.get("/v1/today").json()["cards"]]
    seen = []
    with june.stream("GET", "/v1/today/stream") as response:
        for name, data in live(response, contract.TODAY_EVENTS):
            if name == "ready":
                break
            seen.append(data["id"])
    assert seen == wanted and any("quote" in c["title"] for c in june.get("/v1/today").json()["cards"])


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1.attacker.example/mcp", "http://localhost.attacker.example/mcp", "http://notes.example.com/mcp", "https:///mcp"],
)
def test_only_https_or_this_machine(url):
    with pytest.raises(ValueError):
        MeetingServiceSettings(id="svc_notes", name="Notes", url=url)


def test_local_addresses_are_fine():
    for url in ("http://127.0.0.1:8790/mcp", "http://localhost/mcp", "http://[::1]:8790/mcp", "https://notes.example.com/mcp"):
        MeetingServiceSettings(id="svc_notes", name="Notes", url=url)


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "HOME", "june_lower", "JUNE_"])
def test_the_token_variable_must_be_june_s(name):
    with pytest.raises(ValueError):
        MeetingServiceSettings(id="svc_notes", name="Notes", url="https://notes.example.com/mcp", token_env=name)


def test_any_june_variable_name_is_fine():
    MeetingServiceSettings(id="svc_notes", name="Notes", url="https://notes.example.com/mcp", token_env="JUNE_notes_token")


def again(real):
    """The same server, restarted."""
    client = TestClient(create_app(real), client=("127.0.0.1", 50000))
    client.__enter__()
    client.headers["Authorization"] = "Bearer " + client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Phone"}).json()["token"]
    return client


def notes_source(client) -> dict:
    return next(s for s in client.get("/v1/setup").json()["sources"] if s["id"] == "svc_notes")


def test_keeping_your_action_items_outlasts_a_restart(june):
    june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": True, "cloud": "ask"}]})
    june.post("/v1/sources/svc_notes/connect", json={})
    owed_file = june.data_dir / "connectors" / "svc_notes.owed.json"
    assert owed_file.exists()
    restarted = again(june.app.state.june.settings)
    try:
        work = next(s for s in restarted.get("/v1/settings/privacy").json()["spaces"] if s["id"] == "work")
        assert work["keep_action_items"] is True and work["cloud"] == "ask"
        restarted.post("/v1/sources/svc_notes/connect", json={})
        assert owed_file.exists()
    finally:
        restarted.__exit__(None, None, None)


def test_sign_in_comes_back_to_the_address_the_phone_used(june):
    june.post("/v1/sources/svc_notes/connect", json={})
    assert june.app.state.june.services.services["svc_notes"].callback_url == "http://testserver/connectors/callback"


def test_a_turned_down_token_asks_again_instead_of_saying_done(june, monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, "not-the-token")
    fails(june.post("/v1/sources/svc_notes/connect", json={}), 503, "unavailable")
    assert notes_source(june)["status"] == "error"
    monkeypatch.setenv(TOKEN_ENV, "test-token")
    assert june.post("/v1/sources/svc_notes/connect", json={}).json() == {"next": "done"}
    assert notes_source(june)["status"] == "on"


def test_turned_off_stays_off_after_a_restart(june):
    assert june.delete("/v1/sources/svc_notes").status_code == 204
    restarted = again(june.app.state.june.settings)
    try:
        assert notes_source(restarted)["status"] == "off"
        assert all(m.get("service") is None for m in restarted.get("/v1/meetings", params={"date": day(-1)}).json())
        assert restarted.post("/v1/sources/svc_notes/connect", json={}).json() == {"next": "done"}
        assert notes_source(restarted)["status"] == "on"
    finally:
        restarted.__exit__(None, None, None)


def test_a_list_with_only_summaries_still_gets_decisions_and_action_items(june, monkeypatch):
    from june_server.notes_service import Service

    listing = Service.read_list

    async def summaries_only(self, start, end):
        meetings = await listing(self, start, end)
        for meeting in meetings:
            meeting.summary = meeting.summary or "A summary"
            meeting.decisions = meeting.items = None
        return meetings

    monkeypatch.setattr(Service, "read_list", summaries_only)
    june.post("/v1/sources/svc_notes/connect", json={})
    assert [c for c in june.get("/v1/today").json()["cards"] if "quote" in c["title"]]


def test_signing_out_during_a_read_keeps_nothing_of_it(june, monkeypatch):
    from june_server.notes_service import Service

    june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": True}]})
    services = june.app.state.june.services
    listing = Service.read_list

    async def signed_out_meanwhile(self, start, end):
        meetings = await listing(self, start, end)
        services.disconnect("svc_notes", forget=True)
        self.status = "on"  # even if something turned it back on before the read ended
        return meetings

    monkeypatch.setattr(Service, "read_list", signed_out_meanwhile)
    june.post("/v1/sources/svc_notes/connect", json={})
    assert not (june.data_dir / "connectors" / "svc_notes.owed.json").exists()


def test_not_keeping_action_items_deletes_them_even_when_signed_out(june):
    june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": True}]})
    june.post("/v1/sources/svc_notes/connect", json={})
    owed_file = june.data_dir / "connectors" / "svc_notes.owed.json"
    assert owed_file.exists()
    assert june.delete("/v1/sources/svc_notes").status_code == 204
    june.patch("/v1/settings/privacy", json={"spaces": [{"id": "work", "keep_action_items": False}]})
    assert not owed_file.exists()

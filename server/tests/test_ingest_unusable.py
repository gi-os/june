"""POST /ingest keeps what June can use and refuses the rest, and one odd date can't take Today and Days down.

An item of the wrong kind for its source, one that sits in time but has none, and one dated in the year 1 or the year 9999
(Apple's distantPast, for one) are refused as ``invalid`` in the reply, per item, so the rest of the batch is kept and the
phone is told. What was kept before, and sits in the data folder, is skipped when it can't be shown in the server's time zone."""

from __future__ import annotations

import datetime as dt

import pytest

import contract
from helpers import ok
from june_server import clock
from june_server.models import IngestItem
from test_real_server import real_settings, start  # noqa: F401 (fixture)

EAST, WEST = dt.timezone(dt.timedelta(hours=14)), dt.timezone(dt.timedelta(hours=-5))
LOW, HIGH = "0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z"
SOURCES = ["calendar", "reminders", "photos", "location", "contacts", "health"]
DAY = "2026-12-01"


@pytest.fixture(params=[WEST, EAST], ids=["west of UTC", "east of UTC"])
def server(request, monkeypatch, real_settings):
    """A real home server whose time zone is west or east of UTC: the year 1 falls out of range in the one, the year 9999 in the other."""
    here = dt.datetime(2026, 12, 1, 9, 0, tzinfo=request.param)
    monkeypatch.setattr(clock, "now", lambda: here)
    client = start(real_settings)
    client.here = here
    yield client
    client.__exit__(None, None, None)


def good(server, source: str, item_id: str = "ok", **more) -> dict:
    at = (server.here + dt.timedelta(hours=1)).isoformat()
    items = {
        "calendar": {"kind": "event", "at": at, "title": "Standup"},
        "reminders": {"kind": "reminder", "at": at, "title": "Pay rent"},
        "photos": {"kind": "photo", "at": at, "place": "Harbor Cafe, Seaview"},
        "location": {"kind": "visit", "at": at, "place": "Harbor Cafe, Seaview"},
        "contacts": {"kind": "contact", "at": at, "title": "Robin Vale"},
        "health": {"kind": "workout", "at": at},
    }
    return {"id": item_id, **items[source], **more}


def send(server, source: str, *items) -> dict:
    assert server.post(f"/v1/sources/{source}/connect", json={}).status_code == 200
    return ok(server.post("/v1/ingest", json={"source": source, "items": list(items)}), contract.INGEST)


def count(server, source: str) -> int:
    return next(s for s in server.get("/v1/setup").json()["sources"] if s["id"] == source)["items"]


def screens_work(server) -> dict:
    """Today and Days answer, as they have to whatever was kept."""
    assert server.get("/v1/today").status_code == 200
    assert server.get("/v1/days", params={"from": "2026-11-30", "to": DAY}).status_code == 200
    page = server.get(f"/v1/days/{DAY}")
    assert page.status_code == 200
    return page.json()


# --- at the door -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("source", SOURCES)
def test_an_item_dated_at_the_edge_of_time_is_refused_and_the_rest_of_the_batch_is_kept(server, source):
    sent = [good(server, source, "low", at=LOW), good(server, source, "ok"), good(server, source, "high", at=HIGH)]
    result = send(server, source, *sent)
    assert result == {"accepted": 1, "refused": [{"id": "low", "reason": "invalid"}, {"id": "high", "reason": "invalid"}]}
    assert count(server, source) == 1
    screens_work(server)


@pytest.mark.parametrize(
    ("at", "kept"),
    [
        ("1900-01-01T00:00:00Z", True), ("1899-12-31T23:59:59Z", False),
        ("2199-12-31T23:59:59Z", True), ("2200-01-01T00:00:00Z", False),
        ("2026-12-01T09:00:00", True),  # no zone: read as UTC, as the server reads it everywhere
        ("0001-01-01T12:00:00+00:00", False), ("1604-01-01T00:00:00Z", False),
    ],
)  # fmt: skip
def test_the_years_an_item_may_be_in(server, at, kept):
    result = send(server, "calendar", good(server, "calendar", "e1", at=at))
    assert result == ({"accepted": 1} if kept else {"accepted": 0, "refused": [{"id": "e1", "reason": "invalid"}]})
    screens_work(server)


def test_an_item_of_the_wrong_kind_for_its_source_is_refused_and_the_count_stays_true(server):
    sent = [good(server, "calendar", "ev1"), {"id": "bad", "kind": "photo"}, {"id": "ev9", "kind": "event"}, good(server, "calendar", "ev2")]
    result = send(server, "calendar", *sent)
    assert result == {"accepted": 2, "refused": [{"id": "bad", "reason": "invalid"}, {"id": "ev9", "reason": "invalid"}]}
    assert count(server, "calendar") == 2


@pytest.mark.parametrize(
    ("source", "kind", "needs_a_time"),
    [
        ("calendar", "event", True), ("photos", "photo", True), ("location", "visit", True), ("health", "workout", True),
        ("contacts", "contact", False), ("reminders", "reminder", False),
    ],
)  # fmt: skip
def test_only_what_sits_in_time_needs_a_time(server, source, kind, needs_a_time):
    result = send(server, source, {"id": "x", "kind": kind, "title": "Something"})
    assert result == ({"accepted": 0, "refused": [{"id": "x", "reason": "invalid"}]} if needs_a_time else {"accepted": 1})


def test_a_deletion_is_taken_whatever_its_kind_or_time_for_what_it_removes_may_have_been_kept_before(server):
    state = server.app.state.june
    server.post("/v1/sources/calendar/connect", json={})
    state.importer._save(state.importer.folder / "calendar.json", {"old": {"id": "old", "kind": "photo", "at": LOW}})  # from before the door checked
    result = ok(server.post("/v1/ingest", json={"source": "calendar", "items": [{"id": "old", "kind": "photo", "deleted": True}]}), contract.INGEST)
    assert result == {"accepted": 1} and state.importer.items("calendar") == {}


# --- what was kept before the door checked ----------------------------------------------------------------------------


@pytest.mark.parametrize("source", SOURCES)
def test_dates_kept_before_the_door_checked_do_not_take_today_and_days_down(server, source):
    state = server.app.state.june
    kept = {"low": good(server, source, "low", at=LOW), "high": good(server, source, "high", at=HIGH), "ok": good(server, source, "ok")}
    state.importer._save(state.importer.folder / f"{source}.json", kept)  # as an older server kept them
    page = screens_work(server)
    if source == "calendar":
        assert [entry["text"] for entry in page["entries"]] == ["Standup"]  # the item that can be shown still is


@pytest.mark.parametrize(("source", "kind"), [("calendar", "event"), ("reminders", "reminder")])
def test_the_importer_survives_an_item_at_the_edge_when_it_is_handed_one_anyway(server, source, kind):
    state = server.app.state.june
    items = [IngestItem(id=name, kind=kind, at=at, title="Edge") for name, at in (("low", LOW), ("high", HIGH))]
    state.importer.take(source, items)  # not through the route: the layer under it does not raise either
    assert set(state.importer.items(source)) == {"low", "high"}
    screens_work(server)

"""Issues 492 and 515: POST /ingest keeps what June can use and refuses the rest, and one odd date cannot take Today and Days down.

An item of the wrong kind for its source, one that sits in time but has no time, and one dated in the year 1 (Apple's
`Date.distantPast`) or the year 9999 used to be kept. The year 1 then broke the import (500 for the whole batch, so the phone sent
it again) and Today and Days (500 on every read) on a server west of UTC, and the year 9999 does the same east of it. Fixed in
#584; these tests failed on the code before it (17473f3).
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

LOW, HIGH = "0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z"
ZONES = [pytest.param("America/New_York", id="west of UTC"), pytest.param("Pacific/Kiritimati", id="east of UTC")]
SOURCES = {"calendar": ("event", {"title": "Standup"}), "photos": ("photo", {"place": "Harbor Cafe, Seaview"})}


def item(source: str, item_id: str, **more) -> dict:
    kind, extra = SOURCES[source]
    at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).replace(microsecond=0).isoformat()
    return {"id": item_id, "kind": kind, "at": at, **extra, **more}


def count(phone, source: str) -> int:
    return next(s for s in phone.get("/setup").json()["sources"] if s["id"] == source)["items"]


def screens_work(phone) -> None:
    """Today and Days answer, whatever was kept."""
    today = dt.datetime.now(dt.timezone.utc).date()
    assert phone.get("/today").status_code == 200
    assert phone.get("/days", params={"from": str(today - dt.timedelta(days=2)), "to": str(today + dt.timedelta(days=2))}).status_code == 200
    for day in (today - dt.timedelta(days=1), today, today + dt.timedelta(days=1)):
        assert phone.get(f"/days/{day}").status_code == 200


@pytest.mark.parametrize("zone", ZONES)
def test_an_item_at_the_edge_of_time_is_refused_and_the_rest_of_the_batch_is_kept(make_server, zone):
    phone = make_server(env={"TZ": zone}).pair("iPhone")
    for source in SOURCES:
        assert phone.post(f"/sources/{source}/connect", {}).status_code == 200
        sent = [item(source, "ok"), item(source, "low", at=LOW), item(source, "high", at=HIGH)]
        reply = phone.post("/ingest", {"source": source, "items": sent})
        assert reply.status_code == 200, f"{source}: {reply.status_code} {reply.text[:200]}"
        body = reply.json()
        assert body["accepted"] == 1, body
        assert {r["id"]: r["reason"] for r in body["refused"]} == {"low": "invalid", "high": "invalid"}, body
        assert count(phone, source) == 1
        screens_work(phone)


def test_an_item_of_the_wrong_kind_or_with_no_time_is_refused_and_not_counted(make_server):
    phone = make_server().pair("iPhone")
    assert phone.post("/sources/calendar/connect", {}).status_code == 200
    photo = {"id": "photo-to-calendar", "kind": "photo", "at": item("calendar", "x")["at"], "place": "Harbor Cafe, Seaview"}
    no_time = {"id": "no-time", "kind": "event", "title": "No time"}
    reply = phone.post("/ingest", {"source": "calendar", "items": [item("calendar", "ok"), photo, no_time]})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["accepted"] == 1, body
    assert {r["id"]: r["reason"] for r in body["refused"]} == {"photo-to-calendar": "invalid", "no-time": "invalid"}, body
    assert count(phone, "calendar") == 1  # the count in Setup is what was kept


@pytest.mark.parametrize("zone", ZONES)
def test_dates_an_older_server_kept_do_not_take_today_and_days_down(make_server, zone):
    server = make_server(env={"TZ": zone})
    phone = server.pair("iPhone")
    assert phone.post("/sources/calendar/connect", {}).status_code == 200
    server.stop()
    kept = {name: item("calendar", name, **more) for name, more in (("low", {"at": LOW}), ("high", {"at": HIGH}), ("ok", {}))}
    folder = server.data / "import"  # as 0.7.0 kept them: the phone's items, one file a source
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "calendar.json").write_text(json.dumps(kept))
    server.start()
    screens_work(phone)

"""Meetings and the read-only money view."""

import datetime as dt
from decimal import Decimal

import pytest

import contract
from helpers import RUN_DAY, fails, ok, until

pytestmark = pytest.mark.usefixtures("pinned_day")  # the server's day and TODAY stay the same day, midnight or not
TODAY = RUN_DAY


def days(client, back=40, ahead=20):
    for offset in range(-back, ahead):
        day = TODAY + dt.timedelta(days=offset)
        yield day, ok(client.get("/v1/meetings", params={"date": day.isoformat()}), [contract.MEETING])


def test_meetings_default_to_today(client):
    assert client.get("/v1/meetings").json() == client.get("/v1/meetings", params={"date": TODAY.isoformat()}).json()
    fails(client.get("/v1/meetings", params={"date": "soon"}), 422, "invalid_request")


def test_meetings_over_two_months(client):
    meetings = [meeting for _, found in days(client) for meeting in found]
    assert len(meetings) > 30
    assert len({meeting["id"] for meeting in meetings}) == len(meetings)
    for field in ("location", "prep", "notes"):
        assert {field in meeting for meeting in meetings} == {True, False}
    people = [person for meeting in meetings for person in meeting["people"]]
    assert {"page_id" in person for person in people} == {True, False}
    assert {meeting["recording"] for meeting in meetings} == {"none", "done"}
    for meeting in meetings:
        assert meeting["starts_at"] < meeting["ends_at"]
        # Prep is for what is coming; notes are for what was recorded.
        assert ("notes" in meeting) == (meeting["recording"] == "done")
    pages = {page["id"] for page in client.get("/v1/wiki/pages", params={"limit": 100}).json()}
    assert {person["page_id"] for person in people if "page_id" in person} <= pages


def test_each_meeting_opens_by_id(client):
    for _, found in days(client, back=3, ahead=3):
        for meeting in found:
            assert ok(client.get(f"/v1/meetings/{meeting['id']}"), contract.MEETING) == meeting
    for bad in ("mtg_nope", "mtg_20260230_1", f"mtg_{TODAY:%Y%m%d}_9"):
        fails(client.get(f"/v1/meetings/{bad}"), 404, "not_found")


def a_meeting(client):
    return next(meeting for _, found in days(client, back=0, ahead=10) for meeting in found if meeting["recording"] == "none")


def test_a_recording_turns_into_notes(client):
    meeting = a_meeting(client)
    url = f"/v1/meetings/{meeting['id']}/recording"
    response = client.post(url, content=bytes(4096), headers={"Content-Type": "audio/mp4"})
    assert response.status_code == 202 and response.content == b""

    done = until(lambda: client.get(f"/v1/meetings/{meeting['id']}").json()["recording"] == "done" and ok(client.get(f"/v1/meetings/{meeting['id']}"), contract.MEETING))
    assert done["notes"]["decisions"] and done["notes"]["action_items"]
    # The list for that day shows the same.
    listed = client.get("/v1/meetings", params={"date": done["starts_at"][:10]}).json()
    assert done in listed


def test_recordings_that_are_refused(client):
    meeting = a_meeting(client)
    url = f"/v1/meetings/{meeting['id']}/recording"
    fails(client.post(url, content=bytes(64), headers={"Content-Type": "audio/wav"}), 422, "invalid_request")
    fails(client.post(url, content=b"", headers={"Content-Type": "audio/mp4"}), 422, "invalid_request")
    fails(client.post("/v1/meetings/mtg_nope/recording", content=bytes(64), headers={"Content-Type": "audio/mp4"}), 404, "not_found")
    assert client.get(f"/v1/meetings/{meeting['id']}").json()["recording"] == "none"


def test_money_is_a_read_only_overview(client):
    money = ok(client.get("/v1/money"), contract.MONEY_OVERVIEW)
    accounts = {account["id"]: account for account in money["accounts"]}
    assert {account["kind"] for account in accounts.values()} == {"checking", "savings", "card"}

    dates = [point["date"] for point in money["series"]]
    assert len(dates) == 30 and dates == sorted(dates) and dates[-1] == TODAY.isoformat()

    recent = money["recent"]
    assert [entry["date"] for entry in recent] == sorted((entry["date"] for entry in recent), reverse=True)
    assert {entry["account_id"] for entry in recent} <= set(accounts)
    assert len({entry["id"] for entry in recent}) == len(recent)
    assert {"category" in entry for entry in recent} == {True, False}
    # Negative is money out, and amounts are exact decimal strings.
    assert {Decimal(entry["amount"]["amount"]) < 0 for entry in recent} == {True, False}
    assert len(recent) == 12
    # The series is a total, in the accounts' currency.
    assert {point["balance"]["currency"] for point in money["series"]} == {account["balance"]["currency"] for account in accounts.values()}

    # Nothing can be changed here.
    for method in (client.post, client.patch, client.delete):
        fails(method("/v1/money"), 405, "method_not_allowed")

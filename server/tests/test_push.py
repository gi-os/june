"""Push notifications (contract 0.9) against a fake APNs: tokens, the provider token, Apple's answers, quiet hours,
one push per card, what stays home, and approving from a notification."""

import base64
import dataclasses
import datetime as dt
import json
import os

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi.testclient import TestClient

import contract
from conftest import PAIR_CODE
from fake_apns import FakeApns
from helpers import empty, fails, ok, until
from june_server import clock, push
from june_server.app import create_app
from june_server.config import PushSettings, YouSettings
from june_server.models import Money, Proposal, ProposalDetail
from june_server.push import Apns, Note

TOKEN = "ab" * 32
OTHER_TOKEN = "cd" * 32
KEY_ID, TEAM_ID, BUNDLE = "ABC123DEFG", "TEAM123456", "com.example.june"


def at(hour, minute=0, day=2):
    return dt.datetime(2026, 12, day, hour, minute).astimezone()


@pytest.fixture
def now(monkeypatch):
    """Wednesday noon, and the clock stays there until a test moves it."""
    moment = {"now": at(12)}
    monkeypatch.setattr(clock, "now", lambda: moment["now"])
    return moment


@pytest.fixture
def key(tmp_path):
    private = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "secrets" / "AuthKey_TEST.p8"
    path.parent.mkdir()
    path.write_bytes(
        private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    os.chmod(path, 0o600)
    return private, path


@pytest.fixture
def fake(monkeypatch):
    server = FakeApns().start()
    monkeypatch.setitem(push.APNS_HOSTS, "development", server.url)
    monkeypatch.setitem(push.APNS_HOSTS, "production", server.url)
    # The pushes are found by hand (sweep), not on a timer.
    monkeypatch.setattr(push, "SWEEP_SECONDS", 3600.0)
    yield server
    server.stop()


def real_settings(settings, tmp_path, **more):
    config = tmp_path / "june.local.toml"
    config.write_text("")
    return dataclasses.replace(settings, source=config, you=YouSettings(name="Sam"), **more)


@pytest.fixture
def push_settings(settings, tmp_path, key):
    _, path = key
    return real_settings(settings, tmp_path, push=PushSettings(key_file=str(path), key_id=KEY_ID, team_id=TEAM_ID, bundle_id=BUNDLE))


def start(settings, token: str | None = TOKEN, private: bool = False, fetches: bool = False):
    """A paired phone with a push token. Most tests are about what a push says with its words, so ``private`` is turned
    off for them (a new setup has it on: the tests of private pushes say ``private=True``)."""
    client = TestClient(create_app(settings), client=("127.0.0.1", 50000))
    client.__enter__()
    paired = client.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Test phone"})
    client.headers["Authorization"] = f"Bearer {paired.json()['token']}"
    if not private:
        client.patch("/v1/notifications", json={"private": False})
    if token:
        empty(client.put("/v1/devices/push", json={"token": token, "environment": "development", **({"fetches": True} if fetches else {})}))
    return client


@pytest.fixture
def phone(push_settings, fake, now):
    client = start(push_settings)
    yield client
    client.__exit__(None, None, None)


def june(client):
    return client.app.state.june


def run(client, call, *args):
    """Run a coroutine on the server's own event loop and wait for it."""
    return client.portal.call(call, *args)


def sweep(client):
    return run(client, june(client).notifier.sweep)


def waiting(client, proposal_id="prop_x", title="Run a backup", cost=None, kind="calendar", summary="Copies your files", can_undo=True, **more):  # tap-signed unless can_undo is off (or the kind is unknown)
    proposal = Proposal(
        id=proposal_id,
        kind=kind,
        title=title,
        summary=summary,
        details=[ProposalDetail(id="what", label="What", value="Backup", editable=True)],
        revision=1,
        cost=cost,
        can_undo=can_undo,
        status="waiting",
        **more,
    )
    june(client).proposals.add(proposal)
    return proposal


# --- tokens, settings and quiet hours ------------------------------------------------------------------------------------


def test_a_push_token_is_kept_for_the_device_that_sent_it(phone, push_settings):
    stored = push_settings.server.data_dir / "push.json"
    assert oct(stored.stat().st_mode & 0o777) == "0o600"
    saved = json.loads(stored.read_text())
    assert [entry["token"] for entry in saved["devices"].values()] == [TOKEN]
    # The device is known by a hash of its bearer token, never by the token itself.
    assert phone.headers["Authorization"].split()[1] not in stored.read_text()

    # Sending it again replaces it; a second phone has its own.
    empty(phone.put("/v1/devices/push", json={"token": OTHER_TOKEN.upper(), "environment": "production"}))
    assert [(d.token, d.environment) for d in june(phone).notifier.store.devices()] == [(OTHER_TOKEN, "production")]
    second = start(push_settings, token=TOKEN)
    assert {d.token for d in june(second).notifier.store.devices()} == {TOKEN, OTHER_TOKEN}
    # The same push token sent by a phone that paired again belongs to the new one only.
    third = TestClient(second.app, client=("127.0.0.1", 50000))
    token = third.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Again"}).json()["token"]
    third.headers["Authorization"] = f"Bearer {token}"
    empty(third.put("/v1/devices/push", json={"token": TOKEN, "environment": "development"}))
    assert sorted(d.token for d in june(second).notifier.store.devices()) == sorted([TOKEN, OTHER_TOKEN])
    assert len(june(second).notifier.store.devices()) == 2
    second.__exit__(None, None, None)


def test_a_push_token_goes_when_the_device_asks_or_is_unpaired(phone):
    empty(phone.delete("/v1/devices/push"))
    assert june(phone).notifier.store.devices() == []
    empty(phone.put("/v1/devices/push", json={"token": TOKEN, "environment": "production"}))
    assert len(june(phone).notifier.store.devices()) == 1
    empty(phone.delete("/v1/pair"))
    assert june(phone).notifier.store.devices() == []


def test_deleting_the_push_token_is_not_unpairing_a_device(phone):
    """``DELETE /devices/push`` is answered by its own route, not by ``DELETE /devices/{device_id}`` (signed approvals): the
    device stays paired, a device id still unpairs, and a path that is no device id is a 404."""
    empty(phone.put("/v1/devices/push", json={"token": TOKEN, "environment": "production"}))
    empty(phone.delete("/v1/devices/push"))
    assert june(phone).notifier.store.devices() == []
    assert phone.get("/v1/devices").status_code == 200  # still paired: the token still works
    fails(phone.delete("/v1/devices/dev_nobody"), 404, "not_found")
    fails(phone.delete("/v1/devices/pusher"), 404, "not_found")
    assert phone.get("/v1/devices").status_code == 200


def test_a_bad_push_token_or_environment_is_refused(phone):
    fails(phone.put("/v1/devices/push", json={"token": "not hex", "environment": "development"}), 422, "invalid_request")
    fails(phone.put("/v1/devices/push", json={"token": TOKEN, "environment": "staging"}), 422, "invalid_request")


def test_notification_settings_and_quiet_hours(phone, push_settings):
    settings = ok(phone.get("/v1/notifications"), contract.NOTIFICATION_SETTINGS)
    assert settings["on"] is True and all(settings["kinds"].values())
    assert settings["quiet"] == {"from": "22:00", "to": "07:00"}

    changed = ok(phone.patch("/v1/notifications", json={"kinds": {"recap": False}, "quiet": {"from": "23:30", "to": "06:00"}}), contract.NOTIFICATION_SETTINGS)
    assert changed["kinds"] == {"needs_you": True, "reminders": True, "done": True, "suggestions": True, "recap": False}
    assert changed["quiet"] == {"from": "23:30", "to": "06:00"}
    assert ok(phone.patch("/v1/notifications", json={"on": False}), contract.NOTIFICATION_SETTINGS)["on"] is False
    # Quiet hours are cleared by sending null, and then they are left out.
    cleared = ok(phone.patch("/v1/notifications", json={"quiet": None}), contract.NOTIFICATION_SETTINGS)
    assert "quiet" not in cleared

    fails(phone.patch("/v1/notifications", json={"kinds": {"gossip": True}}), 422, "invalid_request")
    fails(phone.patch("/v1/notifications", json={"quiet": {"from": "25:00", "to": "07:00"}}), 422, "invalid_request")

    # They are kept across a restart.
    phone.__exit__(None, None, None)
    again = start(push_settings, token=None)
    try:
        kept = ok(again.get("/v1/notifications"), contract.NOTIFICATION_SETTINGS)
        assert kept["on"] is False and kept["kinds"]["recap"] is False and "quiet" not in kept
    finally:
        again.__exit__(None, None, None)


# --- the provider token and Apple's answers -------------------------------------------------------------------------------


def decode(token):
    header, claims, signature = token.split(".")
    pad = lambda part: base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    return json.loads(pad(header)), json.loads(pad(claims)), pad(signature), f"{header}.{claims}".encode()


def test_the_provider_token_is_es256_and_refreshed_before_it_expires(key):
    private, _ = key
    clockwork = {"t": 1_000_000.0}
    apns = Apns(private, KEY_ID, TEAM_ID, BUNDLE, now=lambda: clockwork["t"])
    first = apns.token()
    header, claims, signature, signed = decode(first)
    assert header == {"alg": "ES256", "kid": KEY_ID}
    assert claims == {"iss": TEAM_ID, "iat": 1_000_000}
    assert len(signature) == 64
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    private.public_key().verify(encode_dss_signature(r, s), signed, ec.ECDSA(hashes.SHA256()))  # raises if wrong

    clockwork["t"] += 49 * 60  # Apple refuses a token under 20 minutes old being replaced, and one over an hour old
    assert apns.token() == first
    clockwork["t"] += 2 * 60
    renewed = apns.token()
    assert renewed != first and decode(renewed)[1]["iat"] == 1_000_000 + 51 * 60


def test_a_push_goes_over_one_http2_connection_with_apples_headers(phone, fake, key):
    waiting(phone, "prop_a", "Run a backup")
    waiting(phone, "prop_b", "Clean the cache")
    waiting(phone, "prop_c", "Rotate the logs")
    sweep(phone)
    assert [push.body["june"]["proposal_id"] for push in fake.pushes] == ["prop_a", "prop_b", "prop_c"]
    assert fake.connections == 1, "one client for every push: the deploy machine has few file descriptors"
    first = fake.pushes[0]
    assert first.token == TOKEN
    assert first.headers[":method"] == "POST" and first.headers[":path"] == f"/3/device/{TOKEN}"
    assert first.headers["apns-topic"] == BUNDLE
    assert first.headers["apns-push-type"] == "alert"
    scheme, jwt = first.headers["authorization"].split()
    assert scheme == "bearer"
    header, claims, signature, signed = decode(jwt)
    assert (header["kid"], claims["iss"]) == (KEY_ID, TEAM_ID)
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    key[0].public_key().verify(encode_dss_signature(r, s), signed, ec.ECDSA(hashes.SHA256()))
    assert len({push.headers["authorization"] for push in fake.pushes}) == 1  # the same provider token, reused


def test_an_expired_provider_token_is_made_again_and_the_push_retried(phone, fake):
    fake.answer(TOKEN, (403, "ExpiredProviderToken"))
    waiting(phone)
    sweep(phone)
    assert len(fake.pushes) == 2
    assert june(phone).notifier.store.sent("card_" + fake.pushes[0].body["june"]["card_id"].removeprefix("card_")) == {"needs_you"}


@pytest.mark.parametrize("status, reason", [(410, "Unregistered"), (400, "BadDeviceToken")])
def test_a_token_apple_does_not_know_is_dropped(phone, fake, push_settings, status, reason):
    fake.answer(TOKEN, (status, reason))
    waiting(phone)
    sweep(phone)
    assert june(phone).notifier.store.devices() == []
    saved = json.loads((push_settings.server.data_dir / "push.json").read_text())
    assert saved["devices"] == {}


def test_other_refusals_keep_the_token(phone, fake):
    fake.answer(TOKEN, (400, "PayloadTooLarge"))
    waiting(phone)
    sweep(phone)
    assert len(june(phone).notifier.store.devices()) == 1 and len(fake.pushes) == 1
    # Not tried again at every sweep either: it was handled.
    sweep(phone)
    assert len(fake.pushes) == 1


def test_a_busy_apple_is_asked_again_once(phone, fake, monkeypatch):
    async def no_wait(seconds):
        return None

    monkeypatch.setattr(june(phone).notifier.apns, "_sleep", no_wait)
    fake.answer(TOKEN, (503, "ServiceUnavailable"))
    waiting(phone)
    sweep(phone)
    assert len(fake.pushes) == 2


def test_the_key_never_appears_in_the_log_or_a_message(push_settings, key, caplog):
    caplog.set_level("DEBUG")
    apns, problem = push.load_apns(push_settings)
    assert apns is not None and problem == ""
    bad = dataclasses.replace(push_settings, push=dataclasses.replace(push_settings.push, key_id="short"))
    assert push.load_apns(bad)[0] is None
    os.chmod(key[1], 0o644)
    apns, problem = push.load_apns(push_settings)
    assert apns is None and "chmod 600" in problem
    assert str(key[1].parent) not in problem and KEY_ID not in problem and TEAM_ID not in problem
    assert KEY_ID not in caplog.text and TEAM_ID not in caplog.text


# --- when a push goes -----------------------------------------------------------------------------------------------------


def test_a_proposal_waiting_for_you_is_pushed_once_with_approve_and_deny(phone, fake):
    # A step that can be undone and needs only a tap: Approve and Deny from the lock screen.
    proposal = waiting(phone, "prop_backup", "Run a backup", summary="Copies your files to the disk", kind="calendar", can_undo=True)
    sweep(phone)
    sweep(phone)
    assert len(fake.pushes) == 1
    sent = fake.pushes[0].body
    assert sent["aps"]["alert"] == {"title": "Run a backup", "body": "Copies your files to the disk"}
    assert sent["aps"]["category"] == push.CATEGORY_APPROVE == "june.needs_you"
    assert sent["aps"]["thread-id"] == "needs_you"
    assert sent["june"] == {"card_id": sent["june"]["card_id"], "proposal_id": "prop_backup", "revision": 1, "link": "june://today"}
    assert sent["june"]["card_id"].startswith("card_")
    # The card changing (an edit gives it a new revision) doesn't push again.
    ok(phone.patch(f"/v1/proposals/{proposal.id}", json={"edits": [{"detail_id": "what", "value": "Backup, then check"}]}), contract.PROPOSAL)
    sweep(phone)
    assert len(fake.pushes) == 1


def test_approving_from_a_notification_uses_the_revision(phone, fake):
    waiting(phone, "prop_backup", "Run a backup")
    sweep(phone)
    shown = fake.pushes[0].body["june"]
    # The proposal changed after the push, so the revision in it is stale: the approval is refused, as usual.
    phone.patch("/v1/proposals/prop_backup", json={"edits": [{"detail_id": "what", "value": "Backup, then check"}]})
    fails(phone.post(f"/v1/proposals/{shown['proposal_id']}", json={"decision": "approve", "revision": shown["revision"]}), 409, "conflict")
    now_revision = phone.get("/v1/proposals/prop_backup").json()["revision"]
    approved = ok(phone.post("/v1/proposals/prop_backup", json={"decision": "approve", "revision": now_revision}), contract.PROPOSAL)
    assert approved["status"] in ("approved", "done")
    # What it was is done: a "done" push comes, a different note from the one that asked.
    until(lambda: len(fake.pushes) >= 2)
    done = fake.pushes[1].body
    assert done["aps"]["thread-id"] == "done" and done["aps"]["alert"] == {"title": "Done", "body": "June finished what you approved"}
    assert done["aps"]["category"] == push.CATEGORY_INFO and done["june"]["link"] == "june://activity"


def test_a_proposal_with_a_cost_opens_the_app_instead(phone, fake):
    waiting(phone, "prop_cost", "Order a latte", cost=Money(amount="6.75", currency="USD"), kind="order", summary="From the corner café")
    sweep(phone)
    sent = fake.pushes[0].body
    # A cost is Money, which stays home, and approving it needs Face ID in the app.
    assert sent["aps"]["category"] == push.CATEGORY_OPEN == "june.needs_you.cost"
    assert sent["aps"]["alert"] == {"title": push.GENERIC_TITLE}
    assert "revision" not in sent["june"]
    assert b"latte" not in fake.pushes[0].raw and b"6.75" not in fake.pushes[0].raw


def test_a_failed_proposal_is_a_done_push_too(phone, fake):
    async def breaks():
        raise RuntimeError("no disk")

    proposal = Proposal(id="prop_bad", kind="other", title="Run a backup", summary="x", details=[], revision=1, can_undo=False, status="waiting")
    june(phone).proposals.add(proposal, action=breaks)
    sweep(phone)
    ok(phone.post("/v1/proposals/prop_bad", json={"decision": "approve", "revision": 1}), contract.PROPOSAL)
    until(lambda: len(fake.pushes) >= 2)
    assert fake.pushes[1].body["aps"]["alert"] == {"title": "Something went wrong", "body": "June couldn't finish what you approved"}


def test_quiet_hours_hold_what_needs_you_and_drop_the_rest(phone, fake, now):
    now["now"] = at(23, 30)  # before anything is added: the server looks at once, so the clock must already say so
    waiting(phone, "prop_late", "Run a backup", expires_at=at(23, 0, day=3))
    waiting(phone, "prop_short", "Rotate the logs", expires_at=at(6, 30, day=3))
    june(phone).notifier.notify(Note(kind="suggestions", key="offer", title="Keep the Budget app?"))
    june(phone).notifier.notify(Note(kind="reminders", key="r1", title="Call the dentist"))
    sweep(phone)
    until(lambda: len(fake.pushes) >= 1)
    sweep(phone)
    # Only the reminder came through; what needs you waits, and the offer was dropped (it is on Today still).
    assert [push.body["aps"]["alert"]["title"] for push in fake.pushes] == ["Call the dentist"]
    now["now"] = at(7, 30, day=3)
    sweep(phone)
    # The quiet hours ended: the one that is still waiting is pushed. The other expired at 06:30 and never is.
    assert [push.body["june"].get("proposal_id") for push in fake.pushes[1:]] == ["prop_late"]
    sweep(phone)
    assert len(fake.pushes) == 2


def test_a_quiet_hours_window_across_midnight():
    quiet = push.NotificationSettings(quiet={"from": "22:00", "to": "07:00"})
    assert [push.in_quiet_hours(quiet, at(hour, minute)) for hour, minute in ((21, 59), (22, 0), (3, 0), (6, 59), (7, 0), (12, 0))] == [False, True, True, True, False, False]
    daytime = push.NotificationSettings(quiet={"from": "13:00", "to": "14:00"})
    assert push.in_quiet_hours(daytime, at(13, 30)) and not push.in_quiet_hours(daytime, at(14, 0))
    assert not push.in_quiet_hours(push.NotificationSettings(quiet=None), at(3))


def test_a_kind_turned_off_or_everything_off_sends_nothing(phone, fake):
    ok(phone.patch("/v1/notifications", json={"kinds": {"needs_you": False}}), contract.NOTIFICATION_SETTINGS)
    waiting(phone, "prop_one", "Run a backup")
    sweep(phone)
    assert fake.pushes == []
    # Turned on again later, it doesn't send what it skipped.
    phone.patch("/v1/notifications", json={"kinds": {"needs_you": True}})
    sweep(phone)
    assert fake.pushes == []
    phone.patch("/v1/notifications", json={"on": False})
    waiting(phone, "prop_two", "Rotate the logs")
    sweep(phone)
    assert fake.pushes == []


def test_the_browser_asking_for_help_is_one_push_until_it_asks_again(phone, fake):
    browser = june(phone).browser
    browser.ask_for_help("Enter the code from your text")
    sweep(phone)
    sweep(phone)
    assert len(fake.pushes) == 1
    body = fake.pushes[0].body
    assert body["aps"]["alert"] == {"title": "June needs you in the browser", "body": "Enter the code from your text"}
    assert body["june"]["link"] == "june://browser" and body["june"]["card_id"] == "card_browser"
    assert body["aps"]["category"] == push.CATEGORY_INFO
    browser._set("idle", None)
    until(lambda: not june(phone).notifier.store.sent("card_browser"))
    browser.ask_for_help("Solve the sign-in")
    sweep(phone)
    assert len(fake.pushes) == 2  # it started needing you again


def test_a_desk_task_that_needs_you_or_finishes_is_pushed(phone, fake):
    import asyncio

    async def work(task):
        task.emit("status", {"status": "needs_you"})
        await asyncio.sleep(0.05)
        task.emit("status", {"status": "working"})
        task.emit("status", {"status": "done"})

    async def start_it():
        return june(phone).tasks.create_real("Tidy the downloads", "agent", "model", work)

    task = run(phone, start_it)
    until(lambda: len(fake.pushes) >= 2)
    sweep(phone)
    titles = [(push.body["aps"]["thread-id"], push.body["aps"]["alert"]["title"]) for push in fake.pushes]
    assert titles == [("needs_you", "Tidy the downloads needs your OK"), ("done", "Done")]
    assert b"downloads" not in fake.pushes[1].raw  # the task's own words stay home: only fixed wording is pushed
    assert task.id


def send_reminders(client, *items):
    assert client.post("/v1/sources/reminders/connect", json={}).status_code == 200
    assert client.post("/v1/ingest", json={"source": "reminders", "items": list(items)}).status_code == 200


def test_a_reminder_comes_through_when_it_is_due_even_in_quiet_hours(phone, fake, now):
    send_reminders(
        phone,
        {"id": "r1", "kind": "reminder", "at": at(11, 30).isoformat(), "title": "Call the dentist", "data": {"due": True}},
        {"id": "r2", "kind": "reminder", "at": at(15).isoformat(), "title": "Water the plants", "data": {"due": True}},
        {"id": "r3", "kind": "reminder", "at": at(11).isoformat(), "title": "Pay the rent", "data": {"due": True}},
        {"id": "r4", "kind": "reminder", "at": at(11).isoformat(), "title": "Done already", "data": {"due": True, "done": True}},
    )
    sweep(phone)
    sweep(phone)
    # Due: the dentist. Not yet: the plants. Money stays home, and a finished one isn't a reminder.
    # In the order they came due: the rent (11:00), then the dentist (11:30).
    assert [push.body["aps"]["alert"] for push in fake.pushes] == [{"title": push.GENERIC_TITLE}, {"title": "Call the dentist", "body": "Reminder"}]
    assert fake.pushes[1].body["aps"]["thread-id"] == "reminders"
    now["now"] = at(23, 0)  # quiet hours
    send_reminders(phone, {"id": "r5", "kind": "reminder", "at": at(22, 55).isoformat(), "title": "Take the pill", "data": {"due": True}})
    sweep(phone)
    assert fake.pushes[-1].body["aps"]["alert"]["title"] == "Take the pill"


def test_a_reminder_with_a_day_and_no_time_waits_for_the_morning(phone, fake, now):
    send_reminders(phone, {"id": "r1", "kind": "reminder", "at": at(0).isoformat(), "title": "Renew the library card", "data": {"due": True}})
    now["now"] = at(8, 0)
    sweep(phone)
    assert fake.pushes == []
    now["now"] = at(9, 1)
    sweep(phone)
    assert [push.body["aps"]["alert"]["title"] for push in fake.pushes] == ["Renew the library card"]


# --- what stays home -------------------------------------------------------------------------------------------------------

SECRET = "Moonshot"  # a word that must never reach Apple in these tests


@pytest.mark.parametrize(
    "kind, title, summary, never_send, cost",
    [
        ("message", f"Reply to {SECRET}", "Sounds good", ["messages"], None),  # a source in never_send (the default)
        ("email", f"Send {SECRET} the notes", "Here they are", ["mail"], None),
        ("other", "Look at it", f"{SECRET}: you spent too much on lunch", [], None),  # Money, said in words
        ("payment", f"Pay {SECRET}", "Invoice", [], Money(amount="40.00", currency="USD")),  # Money, with money not in never_send
        ("other", f"Prepare for the {SECRET} work meeting", "Notes ready", ["work-space"], None),  # a kept space
    ],
)
def test_what_stays_home_never_goes_through_apple(phone, fake, kind, title, summary, never_send, cost):
    notifier = june(phone).notifier
    privacy = june(phone).privacy
    privacy.settings.never_send = [name for name in never_send if name != "work-space"]
    if "work-space" in never_send:
        privacy.kept_spaces = lambda: ["work"]  # a space whose cloud is not allowed
    waiting(phone, "prop_secret", title, kind=kind, summary=summary, cost=cost)
    sweep(phone)
    assert len(fake.pushes) == 1
    assert fake.pushes[0].body["aps"]["alert"] == {"title": "June has something for you"}
    assert SECRET.encode() not in fake.pushes[0].raw
    assert b"spent" not in fake.pushes[0].raw and b"revision" not in fake.pushes[0].raw
    assert fake.pushes[0].body["aps"]["category"] != push.CATEGORY_APPROVE, "an unread proposal can't be approved from the lock screen"
    done = notifier.done_note(Proposal(id="prop_secret", kind=kind, title=title, summary=summary, details=[], revision=1, cost=cost, can_undo=False, status="done", result=f"{SECRET} done"))
    assert SECRET not in json.dumps(push.payload_for(done)) and "spent" not in json.dumps(push.payload_for(done))


def test_cards_from_what_stays_home_say_only_that_june_has_something(phone):
    from june_server.models import Card, SourceRef

    notifier = june(phone).notifier

    def card(kind="other", source=None, title="Lunch with Sam", body=None):
        sources = [SourceRef(kind=source, id="src_1", title="x", at=clock.now())] if source else []
        return Card(id="card_1", kind=kind, tag="t", pebble="sage", title=title, body=body, actions=[], sources=sources, created_at=clock.now())

    assert not notifier.card_private(card())
    assert not notifier.card_private(card(source="calendar"))
    assert notifier.card_private(card(source="message"))  # Messages is in never_send by default
    assert notifier.card_private(card(source="meeting"))  # recordings always stay home
    assert notifier.card_private(card(kind="money"))  # Money, whatever never_send says
    june(phone).privacy.settings.never_send = []
    assert notifier.card_private(card(kind="money"))
    assert not notifier.card_private(card(source="message"))  # no longer in never_send
    june(phone).privacy.settings.never_send = ["calendar"]
    assert notifier.card_private(card(source="calendar"))


def test_a_note_for_a_private_card_carries_no_words_and_no_revision():
    note = Note(kind="needs_you", key="k", title="Secret title", body="Secret body", card_id="card_1", proposal_id="prop_1", revision=3, category=push.CATEGORY_APPROVE, link="june://browser", private=True)
    payload = push.payload_for(note)
    assert payload["aps"]["alert"] == {"title": "June has something for you"}
    assert payload["aps"]["category"] == push.CATEGORY_OPEN
    assert payload["june"] == {"card_id": "card_1", "proposal_id": "prop_1", "link": "june://today"}
    assert b"Secret" not in json.dumps(payload).encode()


def test_a_payload_is_short_plain_and_one_line():
    note = Note(kind="done", key="k", title="A" * 300, body="line one\nline two\x07 " + "b" * 400)
    alert = push.payload_for(note)["aps"]["alert"]
    assert len(alert["title"]) <= push.MOST_TITLE and len(alert["body"]) <= push.MOST_BODY
    assert "\n" not in alert["body"] and "\x07" not in alert["body"]
    assert len(json.dumps(push.payload_for(note)).encode()) < 4096


# --- no key, no pushes ---------------------------------------------------------------------------------------------------


def test_with_no_key_nothing_is_sent_and_nothing_breaks(settings, tmp_path, fake, now):
    client = start(real_settings(settings, tmp_path))
    try:
        notifier = june(client).notifier
        assert notifier.apns is None and not notifier.on and notifier.problem == ""
        waiting(client)
        sweep(client)
        assert fake.pushes == []
        # The phone can still register, so push starts working the day a key is set up.
        assert len(notifier.store.devices()) == 1
        assert notifier.store.sent("anything") == set()
    finally:
        client.__exit__(None, None, None)


def test_a_key_that_cannot_be_used_turns_push_off_and_says_why(settings, tmp_path, key):
    os.chmod(key[1], 0o644)
    client = start(
        real_settings(settings, tmp_path, push=PushSettings(key_file=str(key[1]), key_id=KEY_ID, team_id=TEAM_ID, bundle_id=BUNDLE)),
        token=None,
    )
    try:
        notifier = june(client).notifier
        assert notifier.apns is None and "can be read by other people" in notifier.problem
        assert str(key[1].parent) not in notifier.problem
    finally:
        client.__exit__(None, None, None)


# --- june doctor ----------------------------------------------------------------------------------------------------------


def push_line(settings):
    from june_server.doctor import Doctor

    return Doctor(None, None, settings).push()


def test_doctor_says_push_is_off_when_no_key_is_set(settings):
    line = push_line(settings)
    assert (line.state, line.what) == ("skip", "Push")
    assert "no APNs key is set" in line.text and "can't notify you when the app is closed" in line.text


def test_doctor_checks_the_key_and_never_shows_it(push_settings, key):
    assert push_line(push_settings).state == "ok"
    os.chmod(key[1], 0o644)
    line = push_line(push_settings)
    assert line.state == "fail" and "chmod 600" in line.text
    shown = f"{line.text} {line.fix}"
    assert str(key[1].parent) not in shown and KEY_ID not in shown and TEAM_ID not in shown
    half = dataclasses.replace(push_settings, push=PushSettings(key_file=str(key[1])))
    assert "is missing key_id, team_id, bundle_id" in push_line(half).text
    key[1].write_text("not a key")
    os.chmod(key[1], 0o600)
    assert "isn't a .p8 key" in push_line(push_settings).text


# --- what a push never carries ----------------------------------------------------------------------------------------------


def test_a_done_push_never_carries_what_the_command_printed(phone, fake):
    """An approved command that read never-send data prints it: its last line has no source to check."""

    async def reads_something_private():
        return True, "Done. 4 messages from Moonshot Lab: the balance is 4,000"

    june(phone).proposals.add(
        Proposal(id="prop_cmd_1_ab12", kind="other", title="Run a command on the home server", summary="Look at the disk", details=[], revision=1, can_undo=False, status="waiting"),
        action=reads_something_private,
    )
    sweep(phone)
    assert fake.pushes[0].body["aps"]["alert"] == {"title": "Run a command on the home server"}  # a command's one line stays home too
    ok(phone.post("/v1/proposals/prop_cmd_1_ab12", json={"decision": "approve", "revision": 1}), contract.PROPOSAL)
    until(lambda: len(fake.pushes) >= 2)
    done = fake.pushes[1]
    assert done.body["aps"]["alert"] == {"title": "Done", "body": "June finished what you approved"}
    for words in (b"Moonshot", b"balance", b"4,000", b"messages"):
        assert words not in done.raw
    # Even with nothing in never_send, the words are the same.
    june(phone).privacy.settings.never_send = []
    assert push.payload_for(june(phone).notifier.done_note(june(phone).proposals.get("prop_cmd_1_ab12")))["aps"]["alert"]["title"] == "Done"


# --- unpairing while a registration is on its way ----------------------------------------------------------------------------


def test_a_push_token_sent_after_the_phone_was_unpaired_is_not_kept(phone):
    from june_server.deps import require_device

    bearer = phone.headers["Authorization"]
    empty(phone.delete("/v1/pair"))
    # The registration was allowed a moment before the unpairing and arrives after it: the device check is over,
    # so it is skipped here to stand for that.
    phone.app.dependency_overrides[require_device] = lambda: None
    try:
        response = phone.put("/v1/devices/push", json={"token": OTHER_TOKEN, "environment": "production"}, headers={"Authorization": bearer})
    finally:
        phone.app.dependency_overrides.clear()
    fails(response, 401, "unauthorized")
    assert june(phone).notifier.store.devices() == []


def test_revoking_and_registering_never_leave_a_token_behind(push_settings):
    """The same race, many times over: whichever of the two comes second, no token is kept for an unpaired phone."""
    import threading

    from june_server.devices import Devices

    for _ in range(40):
        devices = Devices(push_settings.server.data_dir, "111111")
        store = push.PushStore(push_settings.server.data_dir / "round")
        devices.on_revoke = store.unregister
        bearer = devices.pair("111111", "Phone")
        gate = threading.Barrier(2)
        refused = []

        def register():
            gate.wait()
            refused.append(not devices.while_known(bearer, lambda: store.register(bearer, TOKEN, "development")))

        def revoke():
            gate.wait()
            devices.revoke(bearer)

        threads = [threading.Thread(target=register), threading.Thread(target=revoke)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert store.devices() == [], "a revoked phone kept its push token"
        assert devices.knows(bearer) is False


# --- a reminder with a day and no time -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data, midnight_push_at",
    [
        ({"due": True, "all_day": True}, "09:00"),  # the phone says: a day, no time
        ({"due": True, "all_day": False}, "00:00"),  # the phone says: they set midnight
        ({"due": True}, "09:00"),  # it can't be told apart: taken as no time, so no 00:00 push through quiet hours
    ],
)
def test_only_a_reminder_with_no_time_waits_for_the_morning(phone, fake, now, data, midnight_push_at):
    send_reminders(phone, {"id": "r1", "kind": "reminder", "at": at(0).isoformat(), "title": "Renew the library card", "data": data})
    now["now"] = at(0, 1)
    sweep(phone)
    expected = ["Renew the library card"] if midnight_push_at == "00:00" else []
    assert [push.body["aps"]["alert"]["title"] for push in fake.pushes] == expected
    now["now"] = at(9, 1)
    sweep(phone)
    assert [push.body["aps"]["alert"]["title"] for push in fake.pushes] == ["Renew the library card"] if midnight_push_at == "09:00" else expected
    assert len(fake.pushes) == 1


def test_a_phone_removed_while_the_server_runs_is_never_pushed_to(phone, fake, push_settings):
    """``june devices revoke`` is another process: it changes devices.json, and the server only sees the file change."""
    path = push_settings.server.data_dir / "devices.json"
    path.write_text("{}")  # every phone is unpaired
    waiting(phone)
    sweep(phone)
    assert fake.pushes == []
    assert june(phone).notifier.store.devices() == []  # and its push token went with it


# --- the silent push that wakes the phone ----------------------------------------------------------------------------------------


def test_a_silent_push_wakes_the_phone_without_an_alert_even_in_quiet_hours(phone, fake, now):
    ok(phone.patch("/v1/notifications", json={"on": False}), contract.NOTIFICATION_SETTINGS)  # it shows nothing: not a notification
    now["now"] = at(23, 30)  # quiet hours
    june(phone).notifier.wake_device()
    until(lambda: len(fake.pushes) == 1)
    woken = fake.pushes[0]
    assert woken.body == {"aps": {"content-available": 1}, "june": {"tasks": True}}
    assert woken.headers["apns-push-type"] == "background" and woken.headers["apns-priority"] == "5"
    assert woken.headers["apns-topic"] == BUNDLE and woken.headers["authorization"].startswith("bearer ")
    assert b"alert" not in woken.raw and b"sound" not in woken.raw
    # The same client and provider token as every other push.
    phone.patch("/v1/notifications", json={"on": True, "quiet": None})
    waiting(phone)
    sweep(phone)
    assert fake.connections == 1 and len(fake.pushes) == 2


def test_a_wake_goes_to_the_one_phone_named_by_its_key_or_id_and_drops_a_dead_token(push_settings, fake, now):
    first = start(push_settings, token=TOKEN)
    second = TestClient(first.app, client=("127.0.0.1", 50000))
    other = second.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Second"}).json()["token"]
    second.headers["Authorization"] = f"Bearer {other}"
    empty(second.put("/v1/devices/push", json={"token": OTHER_TOKEN, "environment": "development"}))
    try:
        mine = push._owner(other)
        june(first).notifier.wake_device(mine)
        until(lambda: len(fake.pushes) == 1)
        assert fake.pushes[0].token == OTHER_TOKEN
        # By the id devices.json gives it.
        device_id = next(r["id"] for r in json.loads((push_settings.server.data_dir / "devices.json").read_text()).values() if r["device_name"] == "Second")
        june(first).notifier.wake_device(device_id)
        until(lambda: len(fake.pushes) == 2 and fake.pushes[1].token == OTHER_TOKEN)
        june(first).notifier.wake_device("dev_nobody")
        june(first).notifier.wake_device("0" * 64)
        # Every phone, when none is named; Apple says one of the tokens is dead and it is dropped as for any push.
        fake.answer(TOKEN, (410, "Unregistered"))
        june(first).notifier.wake_device()
        until(lambda: len(fake.pushes) == 4)
        assert {d.token for d in june(first).notifier.store.devices()} == {OTHER_TOKEN}
    finally:
        first.__exit__(None, None, None)


def test_with_no_key_a_wake_sends_nothing(settings, tmp_path, fake):
    client = start(real_settings(settings, tmp_path))
    try:
        june(client).notifier.wake_device()
        assert fake.pushes == []
    finally:
        client.__exit__(None, None, None)



def test_a_push_goes_through_the_gate_so_a_paused_june_sends_none(phone, fake, now):
    """Pushing to Apple is a kind (``push.send``): paused, nothing leaves and nothing is marked sent."""
    empty(phone.put("/v1/devices/push", json={"token": TOKEN, "environment": "production"}))
    notifier, gate = june(phone).notifier, june(phone).gate
    note = push.Note(kind="needs_you", key="needs:test", title="Something waits")
    gate.sentinel.pause("away", by="terminal")
    assert run(phone, notifier.process, note) == "held"
    assert fake.pushes == [] and not notifier.store.sent(note.key)
    gate.sentinel.resume()
    assert run(phone, notifier.process, note) == "sent"
    assert len(fake.pushes) == 1


# --- Devin's review of the merge with the gate --------------------------------------------------------------------------


def test_a_proposal_that_needs_face_id_opens_the_app_and_offers_no_lock_screen_approval(phone, fake):
    waiting(phone, "prop_signed", "Send the mail", can_undo=False)  # Face ID: the lock screen can't sign it
    sweep(phone)
    sent = fake.pushes[0].body
    assert sent["aps"]["category"] == push.CATEGORY_OPEN and "revision" not in sent["june"]


def test_a_desk_approval_is_one_push_in_generic_words_and_no_finished_push(phone, fake):
    import asyncio

    june_ = june(phone)
    proposal = waiting(phone, "prop_apr_tidy_1", "Run rm on the private notes", summary="Because the mail said so")

    async def start_it():
        async def work(task):
            task.emit("approval", {"id": "apr_tidy_1", "proposal_id": proposal.id})
            task.emit("status", {"status": "needs_you"})
            await asyncio.sleep(30)

        return june_.tasks.create_real("Tidy the downloads", "agent", "model", work)

    task = run(phone, start_it)
    until(lambda: len(fake.pushes) >= 1)
    sweep(phone)
    alerts = [push.body["aps"]["alert"] for push in fake.pushes]
    assert alerts == [{"title": push.GENERIC_TITLE}]  # one alert for the approval, in fixed words, not its title or its reason
    assert b"private" not in fake.pushes[0].raw and b"mail said" not in fake.pushes[0].raw and b"downloads" not in fake.pushes[0].raw
    phone.post(f"/v1/proposals/{proposal.id}", json={"decision": "approve", "revision": proposal.revision})
    until(lambda: phone.get(f"/v1/proposals/{proposal.id}").json()["status"] in ("done", "failed"))
    june_.tasks.get(task.id).emit("status", {"status": "working"})  # the answer lets the task go on
    sweep(phone)
    assert len(fake.pushes) == 1  # it only let the task go on: no "finished" alert


def test_a_reminder_that_came_due_while_june_was_paused_is_pushed_when_she_goes_on(phone, fake, now):
    empty(phone.put("/v1/devices/push", json={"token": TOKEN, "environment": "production"}))
    notifier, gate = june(phone).notifier, june(phone).gate
    note = Note(kind="reminders", key="card_reminder_due1", title="Call the dentist", body="Reminder")
    gate.sentinel.pause("away", by="terminal")
    assert run(phone, notifier.process, note) == "held"
    gate.sentinel.resume()
    sweep(phone)
    assert [p.body["aps"]["alert"]["title"] for p in fake.pushes] == ["Call the dentist"]
    sweep(phone)
    assert len(fake.pushes) == 1  # and once


def test_a_summary_in_the_prompt_counts_all_the_facts_it_was_written_from(phone):
    from june_server.memory.pagefile import Source

    store = june(phone).mine.store
    page = store.create("person", "Sam")
    store.add_fact(page.id, "Moves into the flat on the 14th", source=Source(kind="message", id="src_old", title="Text from Sam"))
    for n in range(8):
        store.add_fact(page.id, f"Likes the colour number {n}", source=Source(kind="chat", id=f"src_c{n}", title="Told June"))
    written = store.get(page.id)
    written.summary, written.summary_origin = "Sam is moving to a new flat", "yours"
    store.put(written)
    june(phone).mine.index.rebuild(store.pages(), store.head())
    found = june(phone).notifier.categories_of([store.get(page.id)], ["colour"])
    assert "messages" in found  # the summary is shown, so everything it came from counts


def test_a_reminder_from_the_phone_is_not_kept_for_after_a_pause_but_one_june_set_is(phone, fake):
    empty(phone.put("/v1/devices/push", json={"token": TOKEN, "environment": "production"}))
    notifier, gate = june(phone).notifier, june(phone).gate
    gate.sentinel.pause("away", by="terminal")
    assert run(phone, notifier.process, Note(kind="reminders", key="card_phone_item", title="Pay rent", body="Reminder")) == "held"
    assert run(phone, notifier.process, Note(kind="reminders", key="card_reminder_ab12", title="Stretch", body="Reminder")) == "held"
    assert list(notifier._parked) == ["card_reminder_ab12"]  # the phone's one may be done by now: the sweep asks the phone's items again


def test_the_prefix_of_a_reminder_june_set_matches_the_schedule():
    from june_server import schedule

    assert push.SET_REMINDER_CARD == schedule.CARD_PREFIX


def test_the_model_box_going_down_is_pushed(phone, fake):
    empty(phone.put("/v1/devices/push", json={"token": TOKEN, "environment": "production"}))
    watch = june(phone).brain_watch
    watch.notify("down", "June can't think right now", "The model box hasn't answered since 9:00.")
    until(lambda: len(fake.pushes) == 1)
    sent = fake.pushes[0].body
    assert sent["aps"]["alert"]["title"] == "June can't think right now" and sent["june"]["card_id"] == "card_brain_down"


def test_a_reminder_card_goes_out_in_generic_words_and_has_no_finished_push(phone, fake):
    waiting(phone, "prop_rem1", "Add to your Reminders", kind="reminder", summary="Pay the secret clinic bill")
    sweep(phone)
    assert fake.pushes[0].body["aps"]["alert"] == {"title": push.GENERIC_TITLE} and b"clinic" not in fake.pushes[0].raw
    phone.post("/v1/proposals/prop_rem1", json={"decision": "approve", "revision": 1})
    until(lambda: phone.get("/v1/proposals/prop_rem1").json()["status"] in ("done", "failed"))
    sweep(phone)
    assert len(fake.pushes) == 1  # the phone hasn't done it yet: nothing says it is finished


def test_the_model_box_news_held_by_quiet_hours_is_sent_when_they_end(phone, fake, now):
    now["now"] = at(23, 0)  # inside 22:00 to 07:00
    notifier = june(phone).notifier
    notifier.notify(Note(kind="needs_you", key="brain:down", title="June can't think right now", body="The model box hasn't answered.", card_id="card_brain_down"))
    sweep(phone)
    assert fake.pushes == []
    now["now"] = at(7, 30, day=3)
    sweep(phone)
    until(lambda: len(fake.pushes) == 1)
    assert fake.pushes[0].body["aps"]["alert"]["title"] == "June can't think right now"


def test_an_outage_that_came_and_went_during_quiet_hours_is_not_pushed_after(phone, fake, now):
    now["now"] = at(23, 0)
    notifier = june(phone).notifier
    notifier.notify(Note(kind="needs_you", key="brain:down", title="June can't think right now", card_id="card_brain_down"))
    sweep(phone)
    notifier.notify(Note(kind="needs_you", key="brain:back", title="June is back", card_id="card_brain_down"))
    sweep(phone)
    now["now"] = at(7, 30, day=3)
    sweep(phone)
    assert fake.pushes == []  # it is over: nothing to say about it


def test_model_box_news_waits_out_quiet_hours_that_last_most_of_a_day(phone, fake, now):
    now["now"] = at(18, 30)
    june(phone).notifier.store.patch(push.NotificationPatch(quiet={"from": "18:00", "to": "12:00"}))
    june(phone).notifier.notify(Note(kind="needs_you", key="brain:down", title="June can't think right now", card_id="card_brain_down"))
    sweep(phone)
    now["now"] = at(11, 0, day=3)  # sixteen and a half hours on, quiet hours still hold it
    sweep(phone)
    assert fake.pushes == []
    now["now"] = at(12, 30, day=3)
    sweep(phone)
    until(lambda: len(fake.pushes) == 1)


def test_a_quiet_outage_that_was_dropped_does_not_use_up_the_all_clear_for_the_next_one(phone, fake, now):
    now["now"] = at(23, 0)
    notifier = june(phone).notifier
    notifier.notify(Note(kind="needs_you", key="brain:down", title="June can't think right now", card_id="card_brain_down"))
    sweep(phone)
    notifier.notify(Note(kind="needs_you", key="brain:back", title="June is back", card_id="card_brain_down"))
    sweep(phone)
    now["now"] = at(14, 0, day=3)  # a later outage, in the day this time
    notifier.notify(Note(kind="needs_you", key="brain:down", title="June can't think right now", card_id="card_brain_down"))
    notifier.notify(Note(kind="needs_you", key="brain:back", title="June is back", card_id="card_brain_down"))
    sweep(phone)
    until(lambda: len(fake.pushes) == 2)
    assert [p.body["aps"]["alert"]["title"] for p in fake.pushes] == ["June can't think right now", "June is back"]


# --- private notifications: a push with no words (contract 0.10) ------------------------------------------------------------------

REAL_WORDS = ("Moonshot", "Order", "Reminder text", "oat milk")


def private_phone(push_settings, fetches=True):
    return start(push_settings, private=True, fetches=fetches)


def words_of(client, notification_id):
    return client.get(f"/v1/notifications/{notification_id}")


def test_a_new_setup_is_private_and_an_older_one_keeps_its_words(push_settings):
    client = private_phone(push_settings)
    try:
        assert ok(client.get("/v1/notifications"), contract.NOTIFICATION_SETTINGS)["private"] is True
        ok(client.patch("/v1/notifications", json={"private": False}), contract.NOTIFICATION_SETTINGS)
    finally:
        client.__exit__(None, None, None)
    # Turned off, it stays off across a restart.
    again = private_phone(push_settings, fetches=False)
    try:
        assert ok(again.get("/v1/notifications"), contract.NOTIFICATION_SETTINGS)["private"] is False
    finally:
        again.__exit__(None, None, None)
    # A push.json from before 0.10 has no `private`: that server keeps pushing with its words.
    old = json.loads((push_settings.server.data_dir / "push.json").read_text())
    del old["settings"]["private"]
    (push_settings.server.data_dir / "push.json").write_text(json.dumps(old))
    older = private_phone(push_settings, fetches=False)
    try:
        assert ok(older.get("/v1/notifications"), contract.NOTIFICATION_SETTINGS)["private"] is False
    finally:
        older.__exit__(None, None, None)


def test_a_private_push_has_no_words_and_the_phone_fetches_them_from_home(push_settings, fake, now):
    client = private_phone(push_settings)
    try:
        waiting(client, "prop_a", "Move the Moonshot files", summary="Four files, 12 MB", kind="calendar", can_undo=True)
        sweep(client)
        sent = fake.pushes[0]
        notification_id = sent.body["june"]["notification_id"]
        # Exactly this, and nothing else: ids and a revision number, no words, and the Today screen as the link.
        assert sent.body == {
            "aps": {"alert": {"title": "June has something for you"}, "sound": "default", "category": push.CATEGORY_OPEN, "thread-id": "needs_you", "mutable-content": 1},
            "june": {"link": "june://today", "card_id": sent.body["june"]["card_id"], "proposal_id": "prop_a", "notification_id": notification_id},
        }  # an ordinary tap-tier proposal, and still no Approve and no revision under a notification that says nothing
        assert notification_id.startswith("ntf_")
        assert not any(word.encode() in sent.raw for word in ("Moonshot", "Four files", "12 MB"))
        # The extension fetches the words, with the payload's revision in them for Approve.
        fetched = words_of(client, notification_id)
        assert fetched.status_code == 200
        assert fetched.json() == {
            "id": notification_id,
            "title": "Move the Moonshot files",
            "body": "Four files, 12 MB",
            "category": push.CATEGORY_APPROVE,  # the extension sets this and keeps the revision once it has the words
            "june": {"link": "june://today", "card_id": sent.body["june"]["card_id"], "proposal_id": "prop_a", "revision": 1, "notification_id": notification_id},
        }
        assert words_of(client, "ntf_nobody").status_code == 404
        # Only a paired device fetches.
        assert client.get(f"/v1/notifications/{notification_id}", headers={"Authorization": "Bearer nope"}).status_code == 401
    finally:
        client.__exit__(None, None, None)


def test_the_words_of_a_private_push_are_kept_for_24_hours_only(push_settings, fake, now):
    client = private_phone(push_settings)
    try:
        waiting(client)
        sweep(client)
        notification_id = fake.pushes[0].body["june"]["notification_id"]
        now["now"] = at(12) + dt.timedelta(hours=23, minutes=59)
        assert words_of(client, notification_id).status_code == 200
        now["now"] = at(12) + dt.timedelta(hours=24, minutes=1)
        assert words_of(client, notification_id).status_code == 404
    finally:
        client.__exit__(None, None, None)


def test_a_phone_that_cannot_fetch_gets_the_plain_alert_with_no_words_and_no_id(push_settings, fake, now):
    client = private_phone(push_settings, fetches=False)
    try:
        waiting(client, "prop_a", "Move the Moonshot files", kind="calendar", can_undo=True)
        sweep(client)
        sent = fake.pushes[0].body
        assert sent["aps"] == {"alert": {"title": "June has something for you"}, "sound": "default", "category": push.CATEGORY_OPEN, "thread-id": "needs_you"}
        assert "notification_id" not in sent["june"] and "revision" not in sent["june"] and "Moonshot" not in json.dumps(sent)  # nothing to approve, blind
        assert client.app.state.june.notifier.words._items == {}  # nothing is kept for a phone that won't fetch it
    finally:
        client.__exit__(None, None, None)


def test_only_the_phone_that_fetches_gets_an_id(push_settings, fake, now):
    first = private_phone(push_settings)
    second = TestClient(first.app, client=("127.0.0.1", 50000))
    other = second.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Old app"}).json()["token"]
    second.headers["Authorization"] = f"Bearer {other}"
    empty(second.put("/v1/devices/push", json={"token": OTHER_TOKEN, "environment": "development"}))  # an app with no `fetches`
    try:
        waiting(first)
        sweep(first)
        by_token = {p.token: p.body for p in fake.pushes}
        assert "notification_id" in by_token[TOKEN]["june"] and by_token[TOKEN]["aps"]["mutable-content"] == 1
        assert "notification_id" not in by_token[OTHER_TOKEN]["june"] and "mutable-content" not in by_token[OTHER_TOKEN]["aps"]
        assert by_token[OTHER_TOKEN]["aps"]["alert"] == {"title": "June has something for you"}
    finally:
        first.__exit__(None, None, None)


def kinds_of_notes(notifier, june_):
    """One note of each kind a push can be, with words that must not reach Apple in private mode."""
    from june_server.models import Proposal
    from june_server.push import Note

    proposal = Proposal(id="prop_k", kind="calendar", title="Book the Moonshot room", summary="Oat milk for the team", details=[], revision=3, can_undo=True, status="waiting")
    june_.proposals.add(proposal)
    done = Proposal(id="prop_d", kind="calendar", title="Book the Moonshot room", summary="x", details=[], revision=1, can_undo=True, status="done", result="Moonshot booked")
    return {
        "needs_you (a proposal)": notifier.waiting_note(proposal),
        "needs_you (the browser)": Note(kind="needs_you", key="card_browser", title="June needs you in the browser", body="Enter the Moonshot code", link="june://browser", card_id="card_browser"),
        "needs_you (a Desk task)": notifier.task_waiting_note(type("T", (), {"id": "task_1", "title": "Tidy the Moonshot downloads"})()),
        "needs_you (the model box)": Note(kind="needs_you", key="brain:down", title="The model box isn't answering", body="Moonshot-box has been quiet for 10 minutes", link="june://chat", card_id="card_brain"),
        "reminders": Note(kind="reminders", key="card_rem", title="Reminder text: bring the oat milk", body="Reminder", card_id="card_rem"),
        "done": notifier.done_note(done),
        "suggestions": Note(kind="suggestions", key="offer", title="Keep the Moonshot app?", body="Oat milk budget", link="june://apps/app_1"),
        "recap": Note(kind="recap", key="recap:1", title="What June did today", body="Today I filed 12 emails", link="june://activity"),
    }


def test_private_mode_sends_none_of_the_words_for_any_kind_and_home_has_them(push_settings, fake, now):
    client = private_phone(push_settings)
    try:
        notifier = june(client).notifier
        notes = kinds_of_notes(notifier, june(client))
        assert len(notes) == 8
        for label, note in notes.items():
            before = len(fake.pushes)
            note = dataclasses.replace(note, key=f"{note.key}:{label}")
            assert run(client, notifier.process, note, at(12)) == "sent", label
            sent = fake.pushes[before]
            wordless = {"title": "June has something for you"}
            assert sent.body["aps"]["alert"] == wordless, label  # no title words, no line
            assert sent.body["aps"]["thread-id"] == note.kind and sent.body["aps"]["mutable-content"] == 1
            assert sent.body["june"]["link"] == "june://today", label
            assert set(sent.body["june"]) <= {"link", "card_id", "proposal_id", "revision", "notification_id"}, label
            # (The browser's card id, card_browser, is an id like any other: ids and a revision number are what Apple sees.)
            for word in ("Moonshot", "oat milk", "Oat milk", "Reminder text", "filed 12", "model box", "Enter the", "Done", "Tidy", "booked", "Book the"):
                assert word.encode() not in sent.raw, (label, word)
            fetched = words_of(client, sent.body["june"]["notification_id"]).json()
            assert fetched["title"] != "" and fetched["june"]["notification_id"] == sent.body["june"]["notification_id"], label
            assert "revision" not in sent.body["june"], label  # only the words carry it
            assert sent.body["aps"]["category"] != push.CATEGORY_APPROVE, label
            if note.revision is not None:
                assert fetched["june"]["revision"] == note.revision and fetched["category"] == push.CATEGORY_APPROVE, label
    finally:
        client.__exit__(None, None, None)


def test_with_private_on_what_stays_home_is_still_withheld_from_the_words_too(push_settings, fake, now):
    client = private_phone(push_settings)
    try:
        waiting(client, "prop_pay", "Pay the Moonshot invoice", kind="payment", summary="Invoice 40.00", cost=Money(amount="40.00", currency="USD"))
        sweep(client)
        sent = fake.pushes[0].body
        words = words_of(client, sent["june"]["notification_id"]).json()
        assert words["title"] == "June has something for you" and "body" not in words  # Money: even the fetched words stay generic
        assert sent["aps"]["category"] == push.CATEGORY_OPEN and "revision" not in sent["june"]
    finally:
        client.__exit__(None, None, None)


def test_with_private_off_today_s_withheld_rules_still_apply(push_settings, fake, now):
    client = start(push_settings, fetches=True)  # private off, and an app that could fetch
    try:
        waiting(client, "prop_a", "Move the files", kind="calendar", can_undo=True, summary="Four files")
        waiting(client, "prop_pay", "Pay the invoice", kind="payment", summary="Invoice", cost=Money(amount="40.00", currency="USD"))
        sweep(client)
        by_proposal = {p.body["june"]["proposal_id"]: p.body for p in fake.pushes}
        assert by_proposal["prop_a"]["aps"]["alert"] == {"title": "Move the files", "body": "Four files"}
        assert by_proposal["prop_pay"]["aps"]["alert"] == {"title": "June has something for you"}
        assert not any("notification_id" in p.body["june"] or "mutable-content" in p.body["aps"] for p in fake.pushes)
    finally:
        client.__exit__(None, None, None)


def test_doctor_says_which_mode_push_is_in(push_settings):
    from june_server.doctor import Doctor

    assert "pushes are private" in Doctor(None, None, push_settings).push().text  # a new setup
    client = start(push_settings, token=None)  # private off
    client.__exit__(None, None, None)
    assert "carry their titles and lines" in Doctor(None, None, push_settings).push().text


def test_only_a_paired_device_with_a_push_registration_fetches_the_words(push_settings, fake, now):
    first = private_phone(push_settings)
    second = TestClient(first.app, client=("127.0.0.1", 50000))
    other = second.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "No push"}).json()["token"]
    second.headers["Authorization"] = f"Bearer {other}"
    try:
        waiting(first)
        sweep(first)
        notification_id = fake.pushes[0].body["june"]["notification_id"]
        assert words_of(first, notification_id).status_code == 200
        # Paired, but it never registered for push: it is not the phone these words were sent for.
        assert second.get(f"/v1/notifications/{notification_id}").status_code == 404
        # A phone that stopped push can't fetch either.
        empty(first.delete("/v1/devices/push"))
        assert words_of(first, notification_id).status_code == 404
    finally:
        first.__exit__(None, None, None)


def test_a_phone_that_cannot_fetch_cannot_approve_from_the_lock_screen_either(push_settings, fake, now):
    client = private_phone(push_settings, fetches=False)
    try:
        waiting(client, "prop_a", "Move the files", kind="calendar", can_undo=True)
        sweep(client)
        sent = fake.pushes[0].body
        assert sent["aps"]["category"] == push.CATEGORY_OPEN and "revision" not in sent["june"]
        # And one the fetch failed for (a restart forgot the words): the same alert, with the same open category.
        assert client.app.state.june.notifier.words.get(sent["june"].get("notification_id", "ntf_none")) is None
    finally:
        client.__exit__(None, None, None)


def test_turning_private_on_while_a_push_is_on_its_way_covers_the_phones_after_it(push_settings, fake, now):
    """The setting is read for each phone when its push is sent, not once for all of them."""
    from june_server.push import NotificationPatch

    first = start(push_settings, token=TOKEN)  # private off
    second = TestClient(first.app, client=("127.0.0.1", 50000))
    other = second.post("/v1/pair", json={"code": PAIR_CODE, "device_name": "Second"}).json()["token"]
    second.headers["Authorization"] = f"Bearer {other}"
    empty(second.put("/v1/devices/push", json={"token": OTHER_TOKEN, "environment": "development", "fetches": True}))
    try:
        notifier = june(first).notifier
        real_send = notifier.apns.send
        calls = []

        async def send_then_turn_private_on(*args, **more):
            result = await real_send(*args, **more)
            if not calls:  # the owner switches it on right after the first phone's push went out
                notifier.store.patch(NotificationPatch(private=True))
            calls.append(args[0])
            return result

        notifier.apns.send = send_then_turn_private_on
        waiting(first, "prop_a", "Move the Moonshot files", summary="Four files", kind="calendar", can_undo=True)
        sweep(first)
        by_token = {p.token: p for p in fake.pushes}
        assert by_token[TOKEN].body["aps"]["alert"] == {"title": "Move the Moonshot files", "body": "Four files"}  # private was still off for it
        later = by_token[OTHER_TOKEN]
        assert later.body["aps"]["alert"] == {"title": "June has something for you"}  # and on for the one after
        assert b"Moonshot" not in later.raw and b"Four files" not in later.raw and "revision" not in later.body["june"]
        assert later.body["june"]["notification_id"] and words_of(first, later.body["june"]["notification_id"]).status_code in (200, 404)
    finally:
        first.__exit__(None, None, None)

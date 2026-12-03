"""Outlook with Keys on (issue 391): Keys trades the code, keeps and refreshes the tokens, and forwards Graph reads.
Core never holds a token. Keys runs here on a temporary socket, and Microsoft is ``fake_microsoft``, reached through
``FakeConnection`` in place of Keys' https connections: no network."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import stat
import threading

import pytest

from fake_microsoft import CLIENT_ID, OTHER_USER, TENANT, USER, FakeConnection, FakeMicrosoft, subject
from june_keys.client import KeysClient, KeysError
from june_keys.microsoft import graph_path
from june_server.config import OutlookSettings, PrivacySettings
from june_server.outlook import ID, Outlook, SignedOut
from june_server.outlook.service import SIGN_IN_AGAIN
from test_connectors import decide, waiting_ok
from test_outlook_signin import begin, come_back, source
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)
from test_zones import bw, short, start_keys  # noqa: F401 (fixtures)
from helpers import until


@pytest.fixture
def ms():
    return FakeMicrosoft()


@pytest.fixture
def keys(start_keys, ms):
    running = start_keys()
    running.keys.upstream = lambda host: FakeConnection(ms, host)
    return running


def settings_for(real_settings, keys):
    real_settings.source.write_text(f'[zones]\nkeys_socket = "{keys.keys.cfg.socket}"\n')
    return dataclasses.replace(real_settings, outlook=OutlookSettings(client_id=CLIENT_ID), privacy=PrivacySettings(work_accounts=True))


@pytest.fixture
def home(real_settings, keys):
    client = start(settings_for(real_settings, keys))
    yield client
    client.__exit__(None, None, None)


def keys_file(keys):
    return keys.keys.cfg.secrets / "outlook.json"


def sign_in(client, ms):
    assert come_back(client, ms.sign_in(begin(client))).status_code == 204
    until(lambda: source(client)["status"] == "connecting")
    decide(client, waiting_ok(client))
    until(lambda: source(client)["status"] == "on")


def everything_core_wrote(client) -> str:
    data = client.app.state.june.settings.server.data_dir
    return "".join(p.read_text(errors="replace") for p in data.rglob("*") if p.is_file() and p.stat().st_size < 5_000_000)


# --- signing in through Keys ---------------------------------------------------------------------------------


def test_keys_trades_the_code_and_core_never_holds_a_token(home, keys, ms):
    sign_in(home, ms)
    kept = json.loads(keys_file(keys).read_text())
    assert stat.S_IMODE(keys_file(keys).stat().st_mode) == 0o600
    assert kept["refresh_token"] in ms.issued and (kept["tenant"], kept["user"]) == (TENANT, subject(USER))
    core = json.loads((home.app.state.june.settings.server.data_dir / "secrets" / "outlook.json").read_text())
    assert (core["refresh_token"], core["access_token"]) == ("", "") and (core["tenant"], core["user"]) == (TENANT, subject(USER))
    written = everything_core_wrote(home)
    assert not any(token in written for token in ms.issued)
    assert keys.client.status()[0]["outlook"] is True


def test_a_graph_read_goes_through_keys_with_the_token_put_on_there(home, keys, ms):
    sign_in(home, ms)
    status, headers, body = home.portal.call(home.app.state.june.outlook.get, "/v1.0/me")
    assert status == 200 and json.loads(body)["id"] == "me" and ms.graph == [("GET", "/v1.0/me", True)]
    status, _, body = home.portal.call(home.app.state.june.outlook.get, "/v1.0/me/messages/AAMk-1=/$value", None, 60_000)
    assert status == 200 and len(body) == 60_000
    assert not any(token in everything_core_wrote(home) for token in ms.issued)


def test_keys_checks_the_answer_as_core_does(home, keys, ms):
    ms.grant_scopes += " https://graph.microsoft.com/Mail.Send"
    assert come_back(home, ms.sign_in(begin(home))).status_code == 204
    assert not keys_file(keys).exists() and source(home)["detail"] == "Microsoft gave other permissions than June asked for"
    ms.grant_scopes = ms.grant_scopes.removesuffix(" https://graph.microsoft.com/Mail.Send")
    ms.audience = "99999999-0000-4000-8000-000000000009"
    assert come_back(home, ms.sign_in(begin(home))).status_code == 204
    assert not keys_file(keys).exists() and source(home)["detail"] == "Microsoft's answer wasn't made for June"


def test_keys_keeps_the_pin_another_account_is_refused(home, keys, ms):
    sign_in(home, ms)
    before = keys_file(keys).read_text()
    outlook = home.app.state.june.outlook
    outlook.status, outlook.detail = "error", SIGN_IN_AGAIN
    ms.user = OTHER_USER
    assert come_back(home, ms.sign_in(begin(home))).status_code == 204
    assert keys_file(keys).read_text() == before and "another account" in source(home)["detail"]


def test_disconnect_clears_keys_too(home, keys, ms):
    sign_in(home, ms)
    assert home.delete(f"/v1/sources/{ID}").status_code == 204
    assert not keys_file(keys).exists() and keys.client.status()[0]["outlook"] is False


def test_a_disconnect_while_keys_trades_the_code_keeps_nothing(real_settings, keys, ms, tmp_path):
    outlook = Outlook(settings_for(real_settings, keys), tmp_path, keys=KeysClient(keys.keys.cfg.socket, timeout=20))

    async def go():
        back = ms.sign_in((await outlook.connect("dev-a")).url)
        ms.gate = threading.Event()
        trade = asyncio.create_task(outlook.take_code(back["state"], back["code"], None, "dev-a"))
        await asyncio.to_thread(ms.parked.wait, 10)  # Keys is waiting on Microsoft, holding its lock
        out = asyncio.create_task(outlook.disconnect(False))
        await asyncio.sleep(0.2)
        ms.gate.set()
        await asyncio.gather(trade, out)

    asyncio.run(go())
    assert not keys_file(keys).exists() and outlook.vault.load() is None and outlook.status == "off"


# --- the token in Keys -------------------------------------------------------------------------------------------


def signed_in_keys(keys, ms, epoch: int = 1000, client_id: str = CLIENT_ID) -> None:
    from june_server.outlook.microsoft import Challenge, authorize_url

    challenge = Challenge.new()
    back = ms.sign_in(authorize_url(client_id, None, "s" * 43, challenge))
    keys.client.outlook_trade(client_id, None, back["code"], challenge.verifier, "", None, epoch)
    assert keys.client.outlook_commit(epoch)


def test_keys_refreshes_an_old_token_once_at_the_pinned_tenant_and_keeps_the_rotated_one(keys, ms):
    signed_in_keys(keys, ms)
    old = json.loads(keys_file(keys).read_text())
    keys_file(keys).write_text(json.dumps({**old, "expires_at": 0}))
    keys.client.outlook_check()
    kept = json.loads(keys_file(keys).read_text())
    assert ms.refreshes == 1 and ms.hits[-1][2] == f"/{TENANT}/oauth2/v2.0/token"
    assert kept["refresh_token"] != old["refresh_token"] and old["refresh_token"] not in ms.refresh_tokens
    keys.client.outlook_check()
    assert ms.refreshes == 1  # fresh now


def test_once_microsoft_wants_a_new_sign_in_keys_stops_asking(keys, ms):
    signed_in_keys(keys, ms)
    kept = json.loads(keys_file(keys).read_text())
    keys_file(keys).write_text(json.dumps({**kept, "expires_at": 0}))
    ms.fail_next("invalid_grant", 700082)
    with pytest.raises(KeysError) as said:
        keys.client.outlook_check()
    assert (said.value.status, said.value.kind) == (401, "sign_in")
    asked = len(ms.hits)
    with pytest.raises(KeysError):
        keys.client.outlook_check()
    assert len(ms.hits) == asked


def test_keys_turns_core_away_to_sign_in_again_when_its_token_is_dead(home, keys, ms):
    sign_in(home, ms)
    kept = json.loads(keys_file(keys).read_text())
    keys_file(keys).write_text(json.dumps({**kept, "expires_at": 0}))
    ms.fail_next("invalid_grant", 700082)
    with pytest.raises(SignedOut):
        home.portal.call(home.app.state.june.outlook.get, "/v1.0/me")
    assert source(home)["status"] == "error" and source(home)["detail"] == SIGN_IN_AGAIN


@pytest.mark.parametrize("target", [
    "/v1.0/me/sendMail", "/v1.0/users/someone", "/v1.0/me/messages/../../users", "/v1.0/me/messages/%2e%2e/x",
    "/v1.0/me/mailFolders//x", "/beta/me", "/v1.0/me/../users",
])
def test_keys_forwards_reads_on_the_read_paths_alone(keys, ms, target):
    signed_in_keys(keys, ms)
    with pytest.raises(KeysError) as said:
        keys.client.outlook_get(target)
    assert (said.value.status, said.value.kind) == (403, "refused") and ms.graph == []


def test_keys_answers_graph_reads_and_nothing_that_changes(keys, ms):
    signed_in_keys(keys, ms)
    from june_keys import wire

    connection = wire.UnixConnection(keys.keys.cfg.socket, 10)
    connection.request("POST", "/outlook/graph/v1.0/me/sendMail", body=b"{}", headers={"content-type": "application/json"})
    assert connection.getresponse().status == 404
    connection.close()
    assert ms.graph == []


def test_keys_logs_what_happened_and_nothing_that_names_the_account(keys, ms):
    signed_in_keys(keys, ms)
    keys.client.outlook_get("/v1.0/me/messages/AAMkAGI2THVSAAA=/$value")
    until(lambda: any(entry["op"] == "outlook/graph" for entry in keys.log()))  # written once the answer has gone out
    written = (keys.keys.cfg.folder / "keys.log").read_text()
    for secret in (*ms.issued, TENANT, subject(USER), "AAMkAGI2THVSAAA="):
        assert secret not in written
    ops = [entry["op"] for entry in keys.log()]
    assert "outlook/trade" in ops and "outlook/graph" in ops


def test_a_clear_removes_its_epoch_and_older_never_newer(keys, ms):
    signed_in_keys(keys, ms, epoch=1000)
    assert keys.client.outlook_clear(999) is False and keys_file(keys).exists()  # a disconnect from before this sign-in
    assert keys.client.outlook_clear(1000) is True and not keys_file(keys).exists()
    signed_in_keys(keys, ms, epoch=1001)
    assert keys.client.outlook_clear(5000) is True and not keys_file(keys).exists()


def test_a_trade_is_used_only_once_committed_and_a_discard_never_touches_what_is_used(keys, ms):
    signed_in_keys(keys, ms, epoch=1000)
    in_use = keys_file(keys).read_text()
    from june_server.outlook.microsoft import Challenge, authorize_url

    challenge = Challenge.new()
    back = ms.sign_in(authorize_url(CLIENT_ID, None, "s" * 43, challenge))
    keys.client.outlook_trade(CLIENT_ID, None, back["code"], challenge.verifier, "", None, 1001)  # the same account again
    assert keys_file(keys).read_text() == in_use  # aside, not in use
    assert keys.client.outlook_discard(1001) is True and keys_file(keys).read_text() == in_use
    assert keys.client.outlook_commit(1001) is False  # nothing aside to commit any more


def test_an_older_sign_in_never_replaces_a_newer_ones_tokens(keys, ms):
    signed_in_keys(keys, ms, epoch=2000)
    before = keys_file(keys).read_text()
    with pytest.raises(KeysError) as said:
        signed_in_keys(keys, ms, epoch=1999)
    assert (said.value.kind, said.value.code) == ("refused", "stale") and keys_file(keys).read_text() == before


def test_a_new_registration_signs_the_same_person_in_again(keys, ms):
    """``sub`` differs per client id: Keys doesn't compare accounts across registrations, the pin is Core's."""
    signed_in_keys(keys, ms, epoch=1000)
    other_client = "1e1e1e1e-1111-4222-8333-444455556666"
    import fake_microsoft

    fake_microsoft_client, fake_microsoft.CLIENT_ID = fake_microsoft.CLIENT_ID, other_client
    ms.audience = other_client
    try:
        signed_in_keys(keys, ms, epoch=1001, client_id=other_client)
    finally:
        fake_microsoft.CLIENT_ID = fake_microsoft_client
    assert json.loads(keys_file(keys).read_text())["client_id"] == other_client


def test_a_disconnect_clears_tokens_from_an_earlier_sign_in_too(home, keys, ms):
    signed_in_keys(keys, ms, epoch=5)  # tokens from an earlier sign-in Core no longer knows (Keys was off and on again)
    assert home.delete(f"/v1/sources/{ID}").status_code == 204
    assert not keys_file(keys).exists()


def test_a_disconnect_that_lands_late_leaves_a_later_sign_in_alone(keys, ms):
    disconnect_at = 1000
    signed_in_keys(keys, ms, epoch=2000)  # signed in again after the disconnect, and Keys got that first
    assert keys.client.outlook_clear(disconnect_at) is False and keys_file(keys).exists()


def test_a_late_clean_up_never_deletes_a_newer_sign_ins_tokens(real_settings, keys, ms, tmp_path):
    outlook = Outlook(settings_for(real_settings, keys), tmp_path, keys=KeysClient(keys.keys.cfg.socket, timeout=20))

    async def go():
        first = ms.sign_in((await outlook.connect("dev-a")).url)
        held = ms.gate = threading.Event()
        late = asyncio.create_task(outlook.take_code(first["state"], first["code"], None, "dev-a"))
        await asyncio.to_thread(ms.parked.wait, 10)  # Keys is trading the first code, holding its lock
        out = asyncio.create_task(outlook.disconnect(False))
        await asyncio.sleep(0.1)
        second = ms.sign_in((await outlook.connect("dev-b")).url)  # the owner signs in again from another phone
        replacement = asyncio.create_task(outlook.take_code(second["state"], second["code"], None, "dev-b"))
        await asyncio.sleep(0.1)
        ms.gate = None
        held.set()
        await asyncio.gather(late, out, replacement)

    asyncio.run(go())
    saved = outlook.vault.load()
    assert saved is not None and outlook.status == "connecting"
    held = json.loads(keys_file(keys).read_text())
    assert (held["user"], held["epoch"]) == (saved.user, outlook._epoch)  # the replacement's tokens, still there


def test_an_ok_never_moves_to_another_account_through_keys(real_settings, keys, ms, tmp_path):
    outlook = Outlook(settings_for(real_settings, keys), tmp_path, keys=KeysClient(keys.keys.cfg.socket, timeout=20))

    async def go():
        first = ms.sign_in((await outlook.connect("dev-a")).url)
        held = ms.gate = threading.Event()
        one = asyncio.create_task(outlook.take_code(first["state"], first["code"], None, "dev-a"))
        await asyncio.to_thread(ms.parked.wait, 10)
        ms.user = OTHER_USER
        second = ms.sign_in((await outlook.connect("dev-b")).url)
        later = ms.gate = threading.Event()
        ms.parked.clear()
        two = asyncio.create_task(outlook.take_code(second["state"], second["code"], None, "dev-b"))
        held.set()
        await one
        with pytest.raises(RuntimeError):
            await outlook.approve()  # the first sign-in was replaced: nothing saved to approve
        later.set()
        await two

    asyncio.run(go())
    saved = outlook.vault.load()
    assert (saved.user, saved.approved) == (subject(OTHER_USER), False)
    assert json.loads(keys_file(keys).read_text())["user"] == subject(OTHER_USER)


def test_tokens_made_before_keys_was_on_leave_core(real_settings, keys, ms, tmp_path):
    settings = settings_for(real_settings, keys)
    here = Outlook(settings, tmp_path, transport=ms.transport)
    back = ms.sign_in(asyncio.run(here.connect("dev-a")).url)
    asyncio.run(here.take_code(back["state"], back["code"], None, "dev-a"))
    asyncio.run(here.approve())
    here.set_label("Day job")
    assert here.vault.load().refresh_token
    zoned = Outlook(settings, tmp_path, keys=KeysClient(keys.keys.cfg.socket))
    saved = zoned.vault.load()
    assert (saved.refresh_token, saved.access_token) == ("", "") and not any(token in (tmp_path / "secrets" / "outlook.json").read_text() for token in ms.issued)
    assert (saved.approved, saved.label, zoned.status, zoned.detail) == (True, "Day job", "error", SIGN_IN_AGAIN)


def test_graph_paths():
    assert graph_path("/v1.0/me") == "/v1.0/me"
    assert graph_path("/v1.0/me/mailFolders/inbox/messages?$filter=receivedDateTime%20ge%202026-01-01") is not None
    assert graph_path("/v1.0/me/calendarView?startDateTime=a&endDateTime=b") is not None
    for refused in ("/v1.0/me/drive", "/v1.0/me/sendMail", "/v1.0/meX", "v1.0/me", "/v1.0/me#x", "/v1.0/me/contacts/../../users"):
        assert graph_path(refused) is None


def test_a_move_is_a_post_so_a_get_on_its_path_changes_nothing():
    assert graph_path("/v1.0/me/messages/x/move") is not None  # under messages: Keys and Core only ever send GET

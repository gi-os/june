"""Connectors keep working when their access token runs out: June uses the refresh token (issue 482).

The service is ``fake_oauth_mcp`` (Acme), on this machine. It hands out an access token and a refresh token, and can stop
taking the access tokens while the refresh tokens stay good, as a service whose tokens last an hour does.
"""

from __future__ import annotations

import json
import time

import pytest

from helpers import until
from june_server.mcp_client import McpUnavailable
from june_server.mcp_signin import TokenFile
from fake_oauth_mcp import query_of
from test_connectors import ACME, acme, calls, june, sign_in, source  # noqa: F401 (fixtures)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)


def listed(client) -> None:
    """June looks at what Acme offers, as a chat turn does before a call can be made."""
    state = client.app.state.june
    client.portal.call(state.mcp.definitions)


def read(client) -> str:
    """One read call to Acme, as June makes one."""
    state = client.app.state.june
    text, failed = client.portal.call(state.mcp.call_tool, ACME, "read_inbox", {}, None, "main")
    assert not failed, text
    return text


def token_file(client):
    return client.app.state.june.settings.server.data_dir / "connectors" / f"{ACME}.json"


def test_a_token_the_service_stops_taking_is_refreshed_and_the_call_goes_through(june, acme):
    sign_in(june, acme)
    listed(june)
    read(june)
    acme.expire_access()  # the access token ran out; the refresh token is still good
    assert read(june) == "Nothing new."
    assert acme.grants().count("refresh_token") == 1
    assert source(june)["status"] == "on"  # no "Sign in again"


def test_a_saved_lifetime_counts_from_when_the_token_was_issued(june, acme):
    acme.service.expires_in = 5
    sign_in(june, acme)
    listed(june)
    kept = json.loads(token_file(june).read_text())
    assert kept["tokens"]["expires_in"] == 5 and abs(kept["issued_at"] - time.time()) < 60
    read(june)
    issued = acme.grants().count("refresh_token")
    time.sleep(6)  # the access token has run out by now
    read(june)
    assert acme.grants().count("refresh_token") == issued + 1  # refreshed before the call, not after a 401


def test_after_a_restart_the_refresh_goes_to_the_services_own_token_endpoint(real_settings, acme, fake_model):
    from test_connectors import serving

    settings = serving(real_settings, acme)
    first = start(settings)
    try:
        sign_in(first, acme)
        listed(first)
        assert json.loads(token_file(first).read_text())["metadata"]["token_endpoint"].endswith("/token")
    finally:
        first.__exit__(None, None, None)
    acme.expire_access()
    again = start(settings)  # a new server process: nothing in memory, only the token file
    try:
        until(lambda: source(again)["status"] == "on")
        listed(again)  # the first request after the restart: its token is turned down, so it refreshes
        assert read(again) == "Nothing new."
        assert acme.grants()[-1] == "refresh_token"
    finally:
        again.__exit__(None, None, None)


def test_only_a_refresh_the_service_turns_down_means_sign_in_again(june, acme):
    sign_in(june, acme)
    listed(june)
    read(june)
    acme.sign_out_everyone()  # access and refresh tokens alike
    state = june.app.state.june
    with pytest.raises(McpUnavailable):
        june.portal.call(state.mcp.call_tool, ACME, "read_inbox", {}, None, "main")
    until(lambda: source(june)["status"] == "error" and source(june).get("detail") == "Sign in again")
    assert acme.grants().count("refresh_token") == 1  # it tried once, and only once


def test_a_refresh_asks_for_the_scopes_the_account_wants_now(real_settings, acme, fake_model):
    from test_connectors import serving
    from test_connector_depth import acme_entry
    from june_server.config import ConnectorSettings
    import dataclasses

    settings = dataclasses.replace(
        serving(real_settings, acme), connectors=ConnectorSettings(add=(acme_entry(acme.url, read_scopes="pages.read", write_scopes="pages.write"),)),
    )
    client = start(settings)
    try:
        sign_in(client, acme, allow_changes=False)
        listed(client)
        acme.expire_access()
        read(client)
        refresh = [form for form in acme.token_forms if form.get("grant_type") == "refresh_token"]
        assert refresh and refresh[-1].get("scope") == "pages.read"  # a read only account gets a read only key back
    finally:
        client.__exit__(None, None, None)


def test_tokens_saved_before_issue_times_were_kept_still_load(tmp_path):
    path = tmp_path / "connectors" / f"{ACME}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"url": "https://acme.example/mcp", "tokens": {"access_token": "a", "token_type": "Bearer", "expires_in": 3600}}))
    saved = TokenFile(path, "https://acme.example/mcp")
    assert saved.expiry() is None and saved.get_metadata() is None and saved.signed_in()


@pytest.mark.parametrize("lifetime", [None, "3600", True])
def test_an_expiry_needs_a_number_of_seconds(tmp_path, lifetime):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"tokens": {"access_token": "a", "token_type": "Bearer", "expires_in": lifetime}, "issued_at": 1000.0}))
    assert TokenFile(path).expiry() is None


# --- a key granting more than the account asked for (issue 610) ---


def read_only_acme(real_settings, acme):
    from test_connectors import serving
    from test_connector_depth import acme_entry
    from june_server.config import ConnectorSettings
    import dataclasses

    return dataclasses.replace(
        serving(real_settings, acme), connectors=ConnectorSettings(add=(acme_entry(acme.url, read_scopes="pages.read", write_scopes="pages.write"),)),
    )


def account(client):
    return client.app.state.june.connectors.accounts(ACME)[0]


def test_a_refresh_granting_more_than_a_read_only_account_asked_for_is_a_changed_sign_in(real_settings, acme, fake_model):
    from test_connectors import decide, waiting_ok

    client = start(read_only_acme(real_settings, acme))
    try:
        sign_in(client, acme, allow_changes=False)
        listed(client)
        read(client)
        acme.service.grant_scope["refresh_token"] = "pages.read pages.write"  # the service hands back a key that can write
        acme.expire_access()
        state = client.app.state.june
        with pytest.raises(McpUnavailable):
            client.portal.call(state.mcp.call_tool, ACME, "read_inbox", {}, None, "main")
        assert acme.grants().count("refresh_token") == 1
        kept = json.loads(token_file(client).read_text())
        assert "tokens" not in kept and not kept.get("approved")  # nothing kept, and the OK is gone
        shown = account(client).as_account()
        assert shown.status == "needs_sign_in" and "can do more than you allowed" in source(client)["detail"]
        assert calls(acme).count("read_inbox") == 1  # the call with the wider key never went out
        # Signing in again (the service now answers as asked) waits for the owner's OK once more.
        acme.service.grant_scope.clear()
        answer = client.post(f"/v1/sources/{ACME}/connect", json={"allow_changes": False}).json()
        back = acme.page(answer["url"])
        assert client.get("/connectors/callback", params=query_of(back)).status_code == 200
        until(lambda: source(client)["status"] == "connecting" and source(client).get("detail") == "Waiting for your OK")
        decide(client, waiting_ok(client))
        until(lambda: source(client)["status"] == "on")
        assert read(client) == "Nothing new."
    finally:
        client.__exit__(None, None, None)


def test_a_sign_in_granting_more_than_was_asked_for_is_refused(real_settings, acme, fake_model):
    client = start(read_only_acme(real_settings, acme))
    try:
        acme.service.grant_scope["authorization_code"] = "pages.read pages.write admin"
        answer = client.post(f"/v1/sources/{ACME}/connect", json={"allow_changes": False}).json()
        back = acme.page(answer["url"])
        client.get("/connectors/callback", params=query_of(back))
        until(lambda: source(client)["status"] == "error")
        assert "can do more than you allowed" in source(client)["detail"]
        assert account(client).as_account().status == "needs_sign_in"
        assert not TokenFile(token_file(client)).signed_in()
        assert not [p for p in client.get("/v1/proposals", params={"status": "waiting"}).json() if p["title"].startswith("Connect ")]
    finally:
        client.__exit__(None, None, None)


@pytest.mark.parametrize("granted", [None, "pages.read"])
def test_a_narrower_answer_or_one_naming_no_scope_is_fine(real_settings, acme, fake_model, granted):
    client = start(read_only_acme(real_settings, acme))
    try:
        if granted is not None:
            acme.service.grant_scope["refresh_token"] = granted
        sign_in(client, acme, allow_changes=False)
        listed(client)
        acme.expire_access()
        assert read(client) == "Nothing new."
        assert source(client)["status"] == "on"
    finally:
        client.__exit__(None, None, None)


def test_an_account_that_may_change_things_takes_its_write_scope_back(real_settings, acme, fake_model):
    client = start(read_only_acme(real_settings, acme))
    try:
        sign_in(client, acme, allow_changes=True)
        listed(client)
        acme.service.grant_scope["refresh_token"] = "pages.write pages.read"
        acme.expire_access()
        assert read(client) == "Nothing new."
        assert source(client)["status"] == "on"
    finally:
        client.__exit__(None, None, None)

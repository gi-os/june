"""Outlook: signing in to a work Microsoft 365 account, read only, and keeping its tokens (issue 391).

Microsoft is ``fake_microsoft``: no network. The sign-in page is opened by hand, as the phone would, and what it sends
back goes to ``POST /v1/oauth/callback`` as the app sends it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import stat
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

import contract
from fake_microsoft import CLIENT_ID, OTHER_TENANT, OTHER_USER, TENANT, USER, FakeMicrosoft, subject
from helpers import ok, until
from june_server.config import ConnectorEntry, ConnectorSettings, OutlookSettings, PrivacySettings
from june_server.errors import ApiError
from june_server.models import PrivacyPatch
from june_server.outlook import ID, Outlook, SignedOut, Unavailable
from june_server.outlook.microsoft import SCOPES, ForeignHost, only_hosts
from june_server.outlook.service import SIGN_IN_AGAIN, TOO_LONG, WAITING_FOR_OK, WORK_OFF
from test_connectors import decide, waiting_ok
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)

OPEN_URL = {"next": contract.OneOf("open_url"), "url": contract.text}


def outlook_settings(real_settings, client_id=CLIENT_ID, tenant="", work_accounts=True):
    return dataclasses.replace(
        real_settings, outlook=OutlookSettings(client_id=client_id, tenant=tenant), privacy=PrivacySettings(work_accounts=work_accounts),
    )


@pytest.fixture
def ms():
    return FakeMicrosoft()


@pytest.fixture
def home(real_settings, ms):
    client = start(outlook_settings(real_settings))
    client.app.state.june.outlook.transport = ms.transport
    yield client
    client.__exit__(None, None, None)


def source(client):
    return next((s for s in ok(client.get("/v1/setup/connectors"), [contract.SOURCE]) if s["id"] == ID), None)


def query(url: str) -> dict:
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def begin(client) -> str:
    return ok(client.post(f"/v1/sources/{ID}/connect", json={}), OPEN_URL)["url"]


def come_back(client, back: dict):
    return client.post("/v1/oauth/callback", json=back)


def sign_in(client, ms, approve=True):
    """The whole sign-in: Connect, Microsoft's page, back through the app, and the OK."""
    back = ms.sign_in(begin(client))
    assert come_back(client, back).status_code == 204
    if approve:
        until(lambda: source(client)["status"] == "connecting" and source(client).get("detail") == WAITING_FOR_OK)
        decide(client, waiting_ok(client))
        until(lambda: source(client)["status"] == "on")


def vault_file(client):
    return client.app.state.june.settings.server.data_dir / "secrets" / "outlook.json"


# --- listed only when it is set up -------------------------------------------------------------------------


def test_it_isnt_there_without_a_client_id(real_settings):
    client = start(real_settings)
    try:
        assert source(client) is None
        assert ID not in client.get("/v1/settings/privacy").json()["never_send"]
        assert client.post(f"/v1/sources/{ID}/connect", json={}).status_code != 200
    finally:
        client.__exit__(None, None, None)


def test_it_is_a_read_only_connector_that_is_off(home):
    shown = source(home)
    assert (shown["status"], shown["kind"], shown["mode"], shown["where"]) == ("off", "connector", "read_only", "server")


def setup_source(client):
    """Outlook as the app's Sources screen sees it: in ``GET /setup``."""
    return next((s for s in ok(client.get("/v1/setup"), contract.SETUP)["sources"] if s["id"] == ID), None)


def test_setup_offers_it_to_connect_while_it_is_off_and_after_a_disconnect(home, ms):
    assert setup_source(home)["status"] == "off"
    sign_in(home, ms)
    assert setup_source(home)["status"] == "on"
    home.delete(f"/v1/sources/{ID}")
    assert setup_source(home)["status"] == "off"


def test_it_cant_share_its_id_with_a_connector_from_the_config(real_settings):
    custom = ConnectorSettings(add=(ConnectorEntry(id=ID, name="Mail tools", does="Read mail", url="https://mail.example.test/mcp"),))
    with pytest.raises(ValueError, match="con_outlook"):
        dataclasses.replace(outlook_settings(real_settings), connectors=custom)
    dataclasses.replace(real_settings, connectors=custom)  # without [outlook], the custom one keeps its id


def test_it_can_never_be_allowed_to_change_things(home, ms):
    assert home.post(f"/v1/sources/{ID}/connect", json={"allow_changes": True}).status_code == 409
    assert home.patch(f"/v1/sources/{ID}", json={"mode": "ask"}).status_code == 409
    assert home.post(f"/v1/sources/{ID}/accounts", json={"label": "Other"}).status_code == 409
    sign_in(home, ms)
    assert home.patch(f"/v1/sources/{ID}/accounts/main", json={"mode": "ask"}).status_code == 409
    assert source(home)["mode"] == "read_only"


def test_work_accounts_off_in_the_config_keep_it_off(real_settings):
    client = start(outlook_settings(real_settings, work_accounts=False))
    try:
        assert source(client)["detail"] == WORK_OFF
        assert client.post(f"/v1/sources/{ID}/connect", json={}).status_code == 409
    finally:
        client.__exit__(None, None, None)


# --- the sign-in -------------------------------------------------------------------------------------------


def test_the_sign_in_page_asks_for_reading_and_nothing_else(home):
    url = begin(home)
    parts, asked = urlsplit(url), query(url)
    assert (parts.scheme, parts.hostname, parts.path) == ("https", "login.microsoftonline.com", "/organizations/oauth2/v2.0/authorize")
    assert asked["scope"].split() == ["openid", "offline_access", "User.Read", "Mail.Read", "Calendars.Read", "Contacts.Read"]
    assert not any(word in asked["scope"] for word in ("Write", "Send", "Shared", "All"))
    assert (asked["response_type"], asked["code_challenge_method"], asked["prompt"]) == ("code", "S256", "select_account")
    assert asked["redirect_uri"] == "june://oauth/callback" and asked["client_id"] == CLIENT_ID
    assert len(asked["state"]) >= 40 and "code_verifier" not in asked


def test_a_tenant_in_the_config_is_where_the_first_sign_in_goes(real_settings):
    client = start(outlook_settings(real_settings, tenant=TENANT))
    try:
        assert urlsplit(begin(client)).path == f"/{TENANT}/oauth2/v2.0/authorize"
    finally:
        client.__exit__(None, None, None)


def test_signing_in_keeps_the_account_home_and_waits_for_the_ok(home, ms):
    sign_in(home, ms, approve=False)
    assert source(home)["detail"] == WAITING_FOR_OK
    assert ID in home.get("/v1/settings/privacy").json()["never_send"]  # before anything can be read
    proposal = waiting_ok(home)
    shown = {d["id"]: d["value"] for d in proposal["details"]}
    assert proposal["tier"] == "auth" and (proposal["intent"]["kind"], proposal["intent"]["target"]) == ("mcp.connect", ID)
    assert shown["changes"] == "June can only read here"
    # This release reads nothing yet: the card and the row say so, and don't promise mail, calendar or contacts.
    for words in (proposal["summary"], shown["does"], source(home)["does"]):
        assert "later update" in words and not any(promise in words for promise in ("read your work mail", "calendar and contacts"))
    assert proposal["summary"] == "Outlook is signed in. June could keep your work account signed in. Reading it comes in a later update."
    decide(home, proposal)
    until(lambda: source(home)["status"] == "on")


def test_the_tokens_are_with_the_other_secrets_and_only_the_server_can_read_them(home, ms):
    sign_in(home, ms)
    path = vault_file(home)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    data = home.app.state.june.settings.server.data_dir
    assert not any(ID in p.name for p in (data / "connectors").glob("*")) if (data / "connectors").exists() else True
    kept = json.loads(path.read_text())
    assert kept["refresh_token"] in ms.issued and (kept["tenant"], kept["user"]) == (TENANT, subject(USER))


def test_june_never_has_a_client_secret(home, ms):
    sign_in(home, ms)
    assert ms.hits and all(method == "POST" and host == "login.microsoftonline.com" for method, host, _, _ in ms.hits)
    assert not any("client_secret" in form or "client_assertion" in form for form in ms.forms)
    trade = ms.forms[0]
    assert trade["grant_type"] == "authorization_code" and trade["code_verifier"] and trade["redirect_uri"] == "june://oauth/callback"
    assert ms.hits[0][2] == "/organizations/oauth2/v2.0/token"


def test_a_state_is_used_once(home, ms):
    back = ms.sign_in(begin(home))
    assert come_back(home, back).status_code == 204
    assert come_back(home, back).status_code != 204


def test_a_state_older_than_ten_minutes_is_refused(home, ms, monkeypatch):
    outlook = home.app.state.june.outlook
    back = ms.sign_in(begin(home))
    started = outlook._pending.at
    monkeypatch.setattr(outlook, "_now", lambda: started + 601)
    assert come_back(home, back).status_code == 409
    assert not vault_file(home).exists()



def test_a_sign_in_nobody_finishes_ends_on_its_own(home, ms, monkeypatch):
    """Issue 594: Connect, and nothing ever comes back. After the state's ten minutes Setup says so, with no callback."""
    outlook = home.app.state.june.outlook
    back = ms.sign_in(begin(home))
    started = outlook._pending.at
    monkeypatch.setattr(outlook, "_now", lambda: started + 599)
    assert source(home)["status"] == "connecting"
    monkeypatch.setattr(outlook, "_now", lambda: started + 601)
    assert (source(home)["status"], source(home)["detail"]) == ("error", TOO_LONG)
    assert (outlook.as_account().status, outlook.as_account().detail) == ("error", TOO_LONG)
    assert come_back(home, back).status_code == 409  # a late callback still hears "too old", and saves nothing
    assert not vault_file(home).exists() and source(home)["detail"] == TOO_LONG
    begin(home)  # Connect again starts over
    assert (source(home)["status"], source(home).get("detail")) == ("connecting", None)

def test_microsoft_asking_for_an_admin_leaves_nothing_behind(home, ms):
    ms.consent = "admin_required"
    assert come_back(home, ms.sign_in(begin(home))).status_code == 204
    assert source(home)["status"] == "error" and "admin" in source(home)["detail"]
    assert not vault_file(home).exists() and not ms.hits  # no code, so nothing was asked of Microsoft


def test_other_permissions_than_june_asked_for_are_refused(home, ms):
    ms.grant_scopes += " https://graph.microsoft.com/Mail.Send"
    assert come_back(home, ms.sign_in(begin(home))).status_code == 204
    assert source(home)["status"] == "error" and not vault_file(home).exists()
    assert ID not in [p["intent"]["target"] for p in home.get("/v1/proposals", params={"status": "waiting"}).json()]


def test_after_the_first_sign_in_the_tenant_is_pinned_and_another_account_is_refused(home, ms):
    sign_in(home, ms)
    before = vault_file(home).read_text()
    home.app.state.june.outlook.vault.update(access_token="", expires_at=0.0)  # so Connect has to sign in again
    home.app.state.june.outlook.status, home.app.state.june.outlook.detail = "error", SIGN_IN_AGAIN
    url = begin(home)
    assert urlsplit(url).path == f"/{TENANT}/oauth2/v2.0/authorize"
    ms.user = OTHER_USER  # someone else in the same tenant
    assert come_back(home, ms.sign_in(url)).status_code == 204
    kept = json.loads(vault_file(home).read_text())
    assert (kept["tenant"], kept["user"]) == (TENANT, subject(USER)) and kept["sign_in"] == json.loads(before)["sign_in"]
    assert "another account" in source(home)["detail"]
    ms.user, ms.tenant = USER, OTHER_TENANT  # the same user id in another tenant is someone else too
    assert come_back(home, ms.sign_in(begin(home))).status_code == 204
    assert json.loads(vault_file(home).read_text())["tenant"] == TENANT


def test_a_tenant_in_the_config_refuses_an_account_from_another(real_settings, ms):
    client = start(outlook_settings(real_settings, tenant=OTHER_TENANT))
    client.app.state.june.outlook.transport = ms.transport
    try:
        assert come_back(client, ms.sign_in(begin(client))).status_code == 204
        assert not vault_file(client).exists() and source(client)["status"] == "error"
    finally:
        client.__exit__(None, None, None)


def test_signing_the_same_account_in_again_keeps_the_owners_choice_about_the_cloud(home, ms):
    sign_in(home, ms)
    state = home.app.state.june
    state.privacy.patch(PrivacyPatch(never_send=[c for c in state.privacy.settings.never_send if c != ID]))  # the owner let it out
    state.outlook.status, state.outlook.detail = "error", SIGN_IN_AGAIN
    assert come_back(home, ms.sign_in(begin(home))).status_code == 204
    assert source(home)["status"] == "on"  # the same account: it was approved, and it still is
    assert ID not in state.privacy.settings.never_send


def test_saying_no_to_the_card_signs_out(home, ms):
    sign_in(home, ms, approve=False)
    decide(home, waiting_ok(home), "deny")
    until(lambda: not vault_file(home).exists())
    assert source(home)["status"] == "off"


def test_disconnecting_forgets_the_tokens_and_the_pinned_tenant(home, ms):
    sign_in(home, ms)
    assert home.delete(f"/v1/sources/{ID}").status_code == 204
    assert not vault_file(home).exists() and source(home)["status"] == "off"
    assert urlsplit(begin(home)).path.startswith("/organizations/")


def test_nothing_identifying_reaches_a_log(home, ms, caplog):
    caplog.set_level(logging.DEBUG)
    sign_in(home, ms)
    ms.fail_next("invalid_grant", 700082)
    state = home.app.state.june
    state.outlook.vault.update(expires_at=0.0)
    with pytest.raises(SignedOut):
        home.portal.call(state.outlook.access_token)
    ms.user = OTHER_USER
    state.outlook.status = "error"
    come_back(home, ms.sign_in(begin(home)))
    written = caplog.text + "".join(p.read_text() for p in state.settings.server.data_dir.glob("*.jsonl"))
    for secret in (*ms.issued, TENANT, USER, OTHER_USER, subject(USER), subject(OTHER_USER)):
        assert secret not in written
    assert "AADSTS700082" in caplog.text  # what went wrong is still said


# --- the token, for reading (no route reads yet: the connector itself) ------------------------------------


class Clock:
    def __init__(self) -> None:
        self.mono, self.wall = 1000.0, 2_000_000_000.0

    def now(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall


@pytest.fixture
def account(real_settings, ms, tmp_path):
    """An Outlook signed in and approved, with no app around it."""
    times = Clock()
    settings = outlook_settings(real_settings)
    outlook = Outlook(settings, tmp_path, transport=ms.transport, now=times.now, wall=times.time)
    url = asyncio.run(outlook.connect("dev-a")).url
    back = ms.sign_in(url)
    assert asyncio.run(outlook.take_code(back["state"], back["code"], None, "dev-a"))
    asyncio.run(outlook.approve())
    outlook.times, outlook.restart_settings = times, settings
    return outlook


def test_a_sign_in_belongs_to_the_device_that_started_it(real_settings, ms, tmp_path):
    outlook = Outlook(outlook_settings(real_settings), tmp_path, transport=ms.transport)
    back = ms.sign_in(asyncio.run(outlook.connect("dev-a")).url)
    with pytest.raises(ApiError) as refused:
        asyncio.run(outlook.take_code(back["state"], back["code"], None, "dev-b"))
    assert refused.value.status == 409 and not ms.hits  # nothing was traded
    assert asyncio.run(outlook.take_code(back["state"], back["code"], None, "dev-a"))  # still open for the right device
    assert outlook.vault.load() is not None


def test_a_sign_in_needs_a_paired_device_at_both_ends(real_settings, ms, tmp_path):
    outlook = Outlook(outlook_settings(real_settings), tmp_path, transport=ms.transport)
    with pytest.raises(ApiError) as refused:
        asyncio.run(outlook.connect(None))
    assert refused.value.status == 403 and outlook._pending is None
    back = ms.sign_in(asyncio.run(outlook.connect("dev-a")).url)
    with pytest.raises(ApiError) as refused:
        asyncio.run(outlook.take_code(back["state"], back["code"], None, None))
    assert refused.value.status == 409 and not ms.hits  # nothing was traded
    assert asyncio.run(outlook.take_code(back["state"], back["code"], None, "dev-a"))  # still open for the device that started it


def test_an_unknown_state_is_not_outlooks(real_settings, ms, tmp_path):
    outlook = Outlook(outlook_settings(real_settings), tmp_path, transport=ms.transport)
    asyncio.run(outlook.connect("dev-a"))
    assert asyncio.run(outlook.take_code("someone-elses-state", "code", None, "dev-a")) is False


def test_a_fresh_token_is_used_as_it_is(account, ms):
    first = asyncio.run(account.access_token())
    assert asyncio.run(account.access_token()) == first and ms.refreshes == 0


def test_a_token_near_its_end_is_refreshed_once_at_the_pinned_tenant(account, ms):
    account.times.wall += 3600 - 200  # under five minutes left
    old = account.vault.load().refresh_token

    async def many():
        return await asyncio.gather(*(account.access_token() for _ in range(10)))

    tokens = asyncio.run(many())
    assert len(set(tokens)) == 1 and ms.refreshes == 1
    assert ms.hits[-1][2] == f"/{TENANT}/oauth2/v2.0/token" and ms.forms[-1]["grant_type"] == "refresh_token"
    kept = account.vault.load()
    assert kept.refresh_token != old and kept.refresh_token in ms.refresh_tokens and old not in ms.refresh_tokens


def test_a_refresh_that_doesnt_rotate_keeps_the_refresh_token(account, ms):
    ms.rotate = False
    old = account.vault.load().refresh_token
    account.times.wall += 3600
    asyncio.run(account.access_token())
    assert account.vault.load().refresh_token == old


@pytest.mark.parametrize("error,number", [("invalid_grant", 700082), ("interaction_required", 50076), ("invalid_grant", 53003), ("invalid_grant", 65001)])
def test_when_microsoft_wants_a_new_sign_in_june_stops_and_says_so(account, ms, error, number):
    account.times.wall += 3600
    ms.fail_next(error, number)
    with pytest.raises(SignedOut):
        asyncio.run(account.access_token())
    assert (account.status, account.detail, account.as_account().status) == ("error", SIGN_IN_AGAIN, "needs_sign_in")
    with pytest.raises(SignedOut):
        asyncio.run(account.access_token())  # and doesn't try again by itself
    assert ms.refreshes == 0


def test_microsoft_being_down_is_not_a_sign_out(account, ms):
    account.times.wall += 3600
    ms.fail_next("temporarily_unavailable", 0, status=503)
    with pytest.raises(Unavailable):
        asyncio.run(account.access_token())
    assert account.status == "on"
    asyncio.run(account.access_token())
    assert ms.refreshes == 1


def test_a_refresh_keeps_a_label_changed_while_it_waited(account, ms):
    account.times.wall += 3600

    async def go():
        ms.hold, ms.waiting = asyncio.Event(), asyncio.Event()
        refresh = asyncio.create_task(account.access_token())
        await ms.waiting.wait()
        account.set_label("Day job")
        ms.hold.set()
        return await refresh

    assert asyncio.run(go())
    assert account.vault.load().label == "Day job"


def test_a_disconnect_while_a_refresh_waits_on_microsoft_keeps_nothing(account, ms):
    account.times.wall += 3600

    async def go():
        ms.hold, ms.waiting = asyncio.Event(), asyncio.Event()
        refresh = asyncio.create_task(account.access_token())
        await ms.waiting.wait()
        await account.disconnect(False)
        ms.hold.set()
        with pytest.raises(SignedOut):
            await refresh

    asyncio.run(go())
    assert not account.vault.path.exists() and (account.status, account.approved) == ("off", False)
    restarted = Outlook(account.restart_settings, account.vault.path.parent.parent, transport=ms.transport)
    assert restarted.status == "off"


def test_a_disconnect_while_a_failed_refresh_waits_leaves_it_off(account, ms):
    account.times.wall += 3600
    ms.fail_next("invalid_grant", 700082)

    async def go():
        ms.hold, ms.waiting = asyncio.Event(), asyncio.Event()
        refresh = asyncio.create_task(account.access_token())
        await ms.waiting.wait()
        await account.disconnect(False)
        ms.hold.set()
        with pytest.raises(SignedOut):
            await refresh

    asyncio.run(go())
    assert (account.status, account.detail) == ("off", None) and not account.vault.path.exists()


def test_a_disconnect_while_the_code_is_traded_waits_for_it_and_keeps_nothing(real_settings, ms, tmp_path):
    outlook = Outlook(outlook_settings(real_settings), tmp_path, transport=ms.transport)
    asked = []
    outlook.ask_to_connect = lambda o: asked.append(o.generation)

    async def go():
        back = ms.sign_in((await outlook.connect("dev-a")).url)
        ms.hold, ms.waiting = asyncio.Event(), asyncio.Event()
        trade = asyncio.create_task(outlook.take_code(back["state"], back["code"], None, "dev-a"))
        await ms.waiting.wait()
        out = asyncio.create_task(outlook.disconnect(False))
        await asyncio.sleep(0.05)
        assert not out.done()  # the lifecycle lock: it waits for the sign-in in progress
        ms.hold.set()
        assert await trade
        await out

    asyncio.run(go())
    assert outlook.vault.load() is None and not outlook.vault.path.exists() and outlook.status == "off"
    assert asked and asked[-1] != outlook.generation  # the card asked meanwhile can no longer connect anything


def test_a_refresh_that_comes_back_as_someone_else_is_refused(account, ms):
    account.times.wall += 3600
    for token in list(ms.refresh_tokens):
        ms.refresh_tokens[token] = (TENANT, OTHER_USER)
    with pytest.raises(SignedOut):
        asyncio.run(account.access_token())
    assert account.detail == SIGN_IN_AGAIN


def test_nothing_is_given_out_before_the_ok(real_settings, ms, tmp_path):
    outlook = Outlook(outlook_settings(real_settings), tmp_path, transport=ms.transport)
    back = ms.sign_in(asyncio.run(outlook.connect("dev-a")).url)
    asyncio.run(outlook.take_code(back["state"], back["code"], None, "dev-a"))
    with pytest.raises(SignedOut):
        asyncio.run(outlook.access_token())


def test_requests_go_to_microsofts_sign_in_host_and_nowhere_else():
    hooks = only_hosts(["login.microsoftonline.com"])

    async def ask(url: str) -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(lambda r: httpx2.Response(200)), event_hooks=hooks) as http:
            await http.get(url)

    asyncio.run(ask("https://login.microsoftonline.com/x"))
    for elsewhere in ("https://elsewhere.example.test/x", "http://login.microsoftonline.com/x", "https://login.microsoftonline.com:8443/x"):
        with pytest.raises(ForeignHost):
            asyncio.run(ask(elsewhere))


def test_an_id_token_made_for_another_client_is_refused(real_settings, ms, tmp_path):
    ms.audience = "99999999-0000-4000-8000-000000000009"
    outlook = Outlook(outlook_settings(real_settings), tmp_path, transport=ms.transport)
    back = ms.sign_in(asyncio.run(outlook.connect("dev-a")).url)
    asyncio.run(outlook.take_code(back["state"], back["code"], None, "dev-a"))
    assert outlook.vault.load() is None and outlook.detail == "Microsoft's answer wasn't made for June"


def test_a_refresh_with_an_id_token_for_another_client_is_refused(account, ms):
    account.times.wall += 3600
    ms.audience = "99999999-0000-4000-8000-000000000009"
    with pytest.raises(SignedOut):
        asyncio.run(account.access_token())
    assert account.detail == SIGN_IN_AGAIN


# --- Graph, from Core (Keys off) ---------------------------------------------------------------------------


def test_a_graph_read_carries_the_token_and_goes_to_graph_alone(account, ms):
    status, headers, body = asyncio.run(account.get("/v1.0/me"))
    assert status == 200 and json.loads(body)["id"] == "me" and headers["content-type"].startswith("application/json")
    assert ms.graph == [("GET", "/v1.0/me", True)]


def test_a_long_answer_is_cut(account, ms):
    status, _, body = asyncio.run(account.get("/v1.0/me/messages/AAMk-1=/$value", most=60_000))
    assert status == 200 and len(body) == 60_000


@pytest.mark.parametrize("target", [
    "/v1.0/me/sendMail", "/v1.0/users/someone", "/v1.0/me/messages/../../users", "/v1.0/me/messages/%2e%2e/x",
    "https://elsewhere.example.test/v1.0/me", "//elsewhere.example.test/v1.0/me", "/v1.0/me/mailFolders//x", "/beta/me",
])
def test_only_reads_on_the_read_paths_are_made(account, ms, target):
    with pytest.raises(ValueError):
        asyncio.run(account.get(target))
    assert ms.graph == []


def test_an_address_httpx_wont_build_is_refused_not_a_crash(account, ms, monkeypatch):
    from june_server.outlook import service

    monkeypatch.setattr(service, "graph_path", lambda target: target)  # as if a bad target got past the check
    with pytest.raises(ValueError):
        asyncio.run(account.get("/v1.0/me?x=\n"))
    assert ms.graph == []


def test_a_token_graph_turns_down_is_refreshed_once(account, ms):
    ms.reject_next_token = True
    status, _, _ = asyncio.run(account.get("/v1.0/me"))
    assert status == 200 and ms.refreshes == 1 and [good for _, _, good in ms.graph] == [True, True]


def test_nothing_is_read_before_the_ok_or_after_a_disconnect(real_settings, ms, tmp_path, account):
    outlook = Outlook(outlook_settings(real_settings), tmp_path / "other", transport=ms.transport)
    with pytest.raises(SignedOut):
        asyncio.run(outlook.get("/v1.0/me"))
    asyncio.run(account.disconnect(False))
    with pytest.raises(SignedOut):
        asyncio.run(account.get("/v1.0/me"))
    assert ms.graph == []


def test_turning_keys_off_after_a_sign_in_through_keys_asks_to_sign_in_again(real_settings, ms, tmp_path, account):
    account.vault.update(refresh_token="", access_token="", expires_at=0.0)  # as a record made while Keys held the tokens
    again = Outlook(outlook_settings(real_settings), tmp_path, transport=ms.transport)
    assert (again.status, again.detail, again.approved) == ("error", SIGN_IN_AGAIN, True)


def test_the_user_is_pinned_by_sub_since_june_doesnt_ask_for_profile(account, ms):
    assert "profile" not in SCOPES and "profile" not in ms.authorized[-1]["scope"].split()  # so Microsoft sends no oid
    assert account.vault.load().user == subject(USER)


def test_the_scopes_are_reading_only():
    assert SCOPES == ("openid", "offline_access", "User.Read", "Mail.Read", "Calendars.Read", "Contacts.Read")

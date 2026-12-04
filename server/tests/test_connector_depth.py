"""Connectors: several accounts, read only with an "Allow changes" switch, and sign-in with a metadata document (contract 0.11)."""

from __future__ import annotations

import dataclasses
import json

import pytest

import contract
from fake_oauth_mcp import query_of
from helpers import fails, ok, until
from june_server.config import ConnectorSettings, GpuSettings
from test_chat import send
from test_connectors import ACME, OPEN_URL, acme, acme_entry, calls, decide, offered, sign_in, source, tool, waiting_ok  # noqa: F401
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings, start  # noqa: F401 (fixtures)
from test_skills import call

CHANGES = ("create_page", "delete_page", "update_status_report")  # what changes things, or can't say it doesn't
READS = ("read_inbox", "search_pages", "get_page", "get_note", "get_balance", "whoami")


def settings_with(real_settings, acme, fake_model, **entry):
    connectors = ConnectorSettings(add=(acme_entry(acme.url, **entry),))
    return dataclasses.replace(real_settings, connectors=connectors, gpu=GpuSettings(base_url=fake_model.url, main_model="test-model", fast_model="test-fast"))


@pytest.fixture
def home(real_settings, acme, fake_model):
    client = start(settings_with(real_settings, acme, fake_model))
    yield client
    client.__exit__(None, None, None)


def given(client, fake_model) -> list[str]:
    """The Acme tools a chat turn offers the model."""
    fake_model.replies.append("hi")
    send(client, text="hey", agent="local")
    return sorted(name.removeprefix("mcp__con_acme__") for name in offered(fake_model.calls[-1]) if name.startswith("mcp__con_acme__"))


def add_account(client, acme, label="Work", allow_changes=False, approve=True):
    """A second sign-in: the account's own page, back to June, and the OK."""
    answer = ok(client.post(f"/v1/sources/{ACME}/accounts", json={"label": label, "allow_changes": allow_changes}), {"account": contract.CONNECTOR_ACCOUNT, "next": contract.OneOf("open_url"), "url": contract.text})
    back = acme.page(answer["url"])
    assert client.get("/connectors/callback", params=query_of(back)).status_code == 200
    account_id = answer["account"]["id"]
    until(lambda: any(a["id"] == account_id and a["status"] == "connecting" and a.get("detail") == "Waiting for your OK" for a in source(client).get("accounts", [])))
    if approve:
        proposal = until(lambda: next((p for p in client.get("/v1/proposals", params={"status": "waiting"}).json() if p["title"].startswith("Connect ")), None))
        decide(client, proposal)
        until(lambda: any(a["id"] == account_id and a["status"] == "on" for a in source(client).get("accounts", [])))
    return answer


# --- read only, and the switch ---------------------------------------------------------------------------


def test_a_new_account_is_read_only_and_june_is_not_offered_what_changes_things(home, acme, fake_model):
    sign_in(home, acme, allow_changes=False)
    assert source(home)["mode"] == "read_only"
    assert given(home, fake_model) == sorted(READS)  # a tool counts as reading when the service marks it so and its name changes nothing


def test_allow_changes_makes_the_account_ask_and_offers_every_tool(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    assert source(home)["mode"] == "ask"
    assert given(home, fake_model) == sorted([*READS, *CHANGES])


def test_a_connect_with_no_body_is_read_only(home, acme, fake_model):
    answer = ok(home.post(f"/v1/sources/{ACME}/connect"), OPEN_URL)
    acme.page(answer["url"])  # the service answers; the account's mode was decided at Connect
    assert home.app.state.june.connectors.items[ACME].mode == "read_only"


def test_the_ok_card_says_which(home, acme):
    sign_in(home, acme, approve=False, allow_changes=False)
    proposal = waiting_ok(home)
    shown = {d["id"]: d["value"] for d in proposal["details"]}
    assert shown["changes"].startswith("June can only read") and "read-only key" in shown["changes"]  # this service names no read scopes
    decide(home, proposal)


def test_a_service_with_read_scopes_gets_them_asked_for_alone_unless_changes_are_allowed(real_settings, acme, fake_model):
    client = start(settings_with(real_settings, acme, fake_model, read_scopes="pages.read", write_scopes="pages.write"))
    try:
        sign_in(client, acme, allow_changes=False)
        assert acme.requests[-1].get("scope") == "pages.read"
        account = client.app.state.june.connectors.items[ACME].as_account()
        assert account.token_can_write is None  # its key can only read
        client.delete(f"/v1/sources/{ACME}")
        sign_in(client, acme, allow_changes=True)
        assert acme.requests[-1].get("scope") == "pages.read pages.write"
    finally:
        client.__exit__(None, None, None)


def test_a_read_only_call_is_refused_even_if_it_is_asked_for_by_name(home, acme, fake_model):
    sign_in(home, acme, allow_changes=False)
    state = home.app.state.june
    given(home, fake_model)  # the tools were listed
    with pytest.raises(Exception, match="may not use"):
        home.portal.call(state.mcp.call_tool, ACME, "create_page", {"title": "x"}, None, "main")
    assert "create_page" not in calls(acme)


# --- the mode can be changed ------------------------------------------------------------------------------


def test_toward_read_only_applies_at_once_and_toward_ask_is_a_proposal(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    changed = ok(home.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "read_only"}), {"account": contract.CONNECTOR_ACCOUNT})
    assert changed["account"]["mode"] == "read_only" and "proposal" not in changed
    assert given(home, fake_model) == sorted(READS)  # the change tools are gone at once
    loosened = home.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
    proposal = loosened["proposal"]
    assert loosened["account"]["mode"] == "read_only" and proposal["tier"] == "auth"
    assert (proposal["intent"]["kind"], proposal["intent"]["target"]) == ("policy.change", ACME)
    assert given(home, fake_model) == sorted(READS)  # nothing changed yet
    decide(home, proposal)
    until(lambda: home.app.state.june.connectors.items[ACME].mode == "ask")
    assert given(home, fake_model) == sorted([*READS, *CHANGES])


def test_the_connectors_own_mode_and_the_stricter_one_wins(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    changed = ok(home.patch(f"/v1/sources/{ACME}", json={"mode": "read_only"}), {"source": contract.SOURCE})
    assert changed["source"]["mode"] == "read_only" and "proposal" not in changed
    assert given(home, fake_model) == sorted(READS)  # the account says ask; the connector says read only
    loose = home.patch(f"/v1/sources/{ACME}", json={"mode": "ask"}).json()
    assert loose["proposal"]["intent"]["kind"] == "policy.change"


def test_a_service_with_write_scopes_makes_a_read_only_account_sign_in_again_to_allow_changes(real_settings, acme, fake_model):
    client = start(settings_with(real_settings, acme, fake_model, read_scopes="pages.read", write_scopes="pages.write"))
    try:
        sign_in(client, acme, allow_changes=False)
        answer = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        assert answer["next"] == "open_url" and answer["url"].startswith(f"{acme.base}/authorize")  # the rest of the scopes
        acme.page(answer["url"])
    finally:
        client.__exit__(None, None, None)


# --- several accounts ----------------------------------------------------------------------------------------


def test_a_second_account_has_its_own_sign_in_label_and_mode(home, acme):
    sign_in(home, acme, allow_changes=True)
    added = add_account(home, acme, "Work", allow_changes=False)
    shown = source(home)
    assert [(a["label"], a["mode"], a["status"]) for a in shown["accounts"]] == [("Main", "ask", "on"), ("Work", "read_only", "on")]
    assert added["account"]["label"] == "Work" and added["account"]["mode"] == "read_only"
    assert len(acme.registered) == 2 and len({r["state"] for r in acme.requests}) == 2  # two sign-ins, each with its own registration
    assert fails(home.post(f"/v1/sources/{ACME}/accounts", json={"label": "work"}), 409, "conflict")  # a label is for one account


def test_each_tool_is_offered_once_with_the_account_to_use_it_on(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    add_account(home, acme, "Work", allow_changes=False)
    fake_model.replies.append("hi")
    send(home, text="hey", agent="local")
    defined = {t["function"]["name"]: t["function"]["parameters"] for t in fake_model.calls[-1]["tools"] if t["function"]["name"].startswith("mcp__con_acme__")}
    assert len(defined) == len(READS) + len(CHANGES)  # each once, not once for each account
    assert defined[tool("get_page")]["properties"]["account"]["enum"] == ["Main", "Work"] and "account" in defined[tool("get_page")]["required"]
    assert defined[tool("create_page")]["properties"]["account"]["enum"] == ["Main"]  # the read only one has no tool that changes things


def test_a_call_names_its_account_and_the_gate_target_has_it(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    added = add_account(home, acme, "Work", allow_changes=True)
    work = added["account"]["id"]
    fake_model.replies += [call(tool("create_page"), title="Trip", account="Work"), "asked"]
    events = send(home, text="add a trip page", agent="local")
    card = events[-1][1]["proposals"][0]
    assert card["intent"]["target"] == f"{ACME}/create_page@{work}"
    decide(home, card)
    until(lambda: acme.calls and acme.calls[-1] == ("create_page", {"title": "Trip", "text": ""}))  # "account" is not sent to the service


def test_a_call_without_a_valid_account_asks_which(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    add_account(home, acme, "Work", allow_changes=True)
    fake_model.replies += [call(tool("create_page"), title="Trip"), call(tool("create_page"), title="Trip", account="Other"), "ok"]
    send(home, text="add a trip page", agent="local")
    told = [m["content"] for m in fake_model.calls[-1]["messages"] if m["role"] == "tool"]
    assert told and all("Say which account to use it on: Main, Work" in t for t in told)
    assert [name for name in calls(acme) if name == "create_page"] == []


def test_the_first_accounts_target_says_main(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    fake_model.replies += [call(tool("create_page"), title="Trip"), "asked"]
    card = send(home, text="add a trip page", agent="local")[-1][1]["proposals"][0]
    assert card["intent"]["target"] == f"{ACME}/create_page@main"


def test_removing_an_account_signs_it_out_and_ends_its_grants_only(home, acme):
    sign_in(home, acme, allow_changes=True)
    work = add_account(home, acme, "Work", allow_changes=True)["account"]["id"]
    state = home.app.state.june
    import datetime as dt

    later = dt.datetime.now().astimezone() + dt.timedelta(hours=2)
    mine = state.grants.add(made_by="terminal", kind="mcp.call", target=f"{ACME}/create_page@{work}", mode="until", until=later)
    main = state.grants.add(made_by="terminal", kind="mcp.call", target=f"{ACME}/create_page@main", mode="until", until=later)
    assert home.delete(f"/v1/sources/{ACME}/accounts/{work}").status_code == 204
    until(lambda: not state.grants.get(mine.id).active)
    assert state.grants.get(main.id).active and "accounts" not in source(home)
    assert not (state.settings.server.data_dir / "connectors" / f"{ACME}@{work}.json").exists()  # its sign-in is forgotten
    fails(home.delete(f"/v1/sources/{ACME}/accounts/{work}"), 404, "not_found")


def test_accounts_and_modes_are_kept_across_a_restart(real_settings, acme, fake_model):
    settings = settings_with(real_settings, acme, fake_model)
    first = start(settings)
    try:
        sign_in(first, acme, allow_changes=True)
        work = add_account(first, acme, "Work", allow_changes=False)["account"]["id"]
    finally:
        first.__exit__(None, None, None)
    second = start(settings)
    try:
        assert [(a["id"], a["label"], a["mode"], a["status"]) for a in source(second)["accounts"]] == [("main", "Main", "ask", "on"), (work, "Work", "read_only", "on")]
    finally:
        second.__exit__(None, None, None)


# --- sign-in with a metadata document ---------------------------------------------------------------------------


@pytest.fixture
def shared_document_served_as_json(monkeypatch):
    """The project's shared document as it is meant to be: at an address that serves it with a JSON content type."""
    from june_server import connectors

    monkeypatch.setattr(connectors, "SHARED_CLIENT_SERVED_AS_JSON", True)


def test_a_service_that_takes_metadata_documents_gets_the_projects_and_signs_in_by_the_app_link(home, acme, shared_document_served_as_json):
    from june_server.connectors import SHARED_CLIENT_ID, SHARED_REDIRECT

    acme.service.documents, acme.service.document_redirects = True, [SHARED_REDIRECT]
    answer = ok(home.post(f"/v1/sources/{ACME}/connect", json={"allow_changes": True}), OPEN_URL)
    assert acme.registered == []  # June named herself by an address instead of registering
    back = acme.page(answer["url"])
    assert back.startswith(f"{SHARED_REDIRECT}?") and acme.service.document_clients == [SHARED_CLIENT_ID]
    query = query_of(back)
    assert home.post("/v1/oauth/callback", json={"state": query["state"], "code": query["code"]}).status_code == 204
    until(lambda: source(home)["status"] == "connecting" and source(home).get("detail") == "Waiting for your OK")
    decide(home, waiting_ok(home))
    until(lambda: source(home)["status"] == "on")


def test_an_own_document_comes_back_to_the_server(real_settings, acme, fake_model):
    mine = "https://example.org/june/client.json"
    settings = dataclasses.replace(
        settings_with(real_settings, acme, fake_model),
        connectors=ConnectorSettings(add=(acme_entry(acme.url),), client_metadata_url=mine),
    )
    client = start(settings)
    try:
        acme.service.documents, acme.service.document_redirects = True, ["http://testserver/connectors/callback"]
        sign_in(client, acme)
        assert acme.service.document_clients == [mine] and acme.registered == []
    finally:
        client.__exit__(None, None, None)


def test_a_service_that_does_not_take_documents_keeps_the_registration(home, acme):
    sign_in(home, acme)
    assert len(acme.registered) == 1 and acme.registered[0]["redirect_uris"] == ["http://testserver/connectors/callback"]
    assert acme.service.document_clients == []


def test_documents_can_be_turned_off(real_settings, acme, fake_model):
    settings = dataclasses.replace(
        settings_with(real_settings, acme, fake_model), connectors=ConnectorSettings(add=(acme_entry(acme.url),), metadata_documents=False),
    )
    client = start(settings)
    try:
        acme.service.documents = True  # it would take one
        sign_in(client, acme)
        assert len(acme.registered) == 1 and acme.service.document_clients == []
    finally:
        client.__exit__(None, None, None)


def test_the_callback_for_the_app_link_knows_its_states(home, acme, shared_document_served_as_json):
    from june_server.connectors import SHARED_REDIRECT

    acme.service.documents, acme.service.document_redirects = True, [SHARED_REDIRECT]
    fails(home.post("/v1/oauth/callback", json={"state": "nope", "code": "x"}), 404, "not_found")  # a state June never made
    answer = ok(home.post(f"/v1/sources/{ACME}/connect", json={}), OPEN_URL)
    query = query_of(acme.page(answer["url"]))
    assert home.post("/v1/oauth/callback", json={"state": query["state"], "code": query["code"]}).status_code == 204
    fails(home.post("/v1/oauth/callback", json={"state": query["state"], "code": query["code"]}), 409, "conflict")  # used once


def test_an_old_state_is_a_conflict_and_an_error_from_the_service_cancels(home, acme, monkeypatch, shared_document_served_as_json):
    import time

    from june_server import connectors as module
    from june_server.connectors import SHARED_REDIRECT

    acme.service.documents, acme.service.document_redirects = True, [SHARED_REDIRECT]
    answer = ok(home.post(f"/v1/sources/{ACME}/connect", json={}), OPEN_URL)
    query = query_of(acme.page(answer["url"]))
    real = time.monotonic
    monkeypatch.setattr(module.time, "monotonic", lambda: real() + 700)
    fails(home.post("/v1/oauth/callback", json={"state": query["state"], "code": query["code"]}), 409, "conflict")  # over ten minutes
    monkeypatch.undo()
    answer = ok(home.post(f"/v1/sources/{ACME}/connect", json={}), OPEN_URL)
    query = query_of(acme.page(answer["url"]))
    assert home.post("/v1/oauth/callback", json={"state": query["state"], "error": "access_denied"}).status_code == 204
    assert source(home)["status"] == "error"


def test_the_projects_shared_document_names_itself_and_the_app_link():
    from pathlib import Path

    from june_server.connectors import SHARED_CLIENT_ID, SHARED_REDIRECT

    document = json.loads((Path(__file__).resolve().parents[2] / "docs" / "oauth" / "client.json").read_text())
    assert document["client_id"] == SHARED_CLIENT_ID and document["redirect_uris"] == [SHARED_REDIRECT]
    assert document["token_endpoint_auth_method"] == "none" and "authorization_code" in document["grant_types"]


# --- Devin's review ------------------------------------------------------------------------------------


def test_undoing_one_connection_signs_out_that_account_only(home, acme):
    sign_in(home, acme, allow_changes=True)
    work = add_account(home, acme, "Work", allow_changes=True)["account"]["id"]
    entries = [i for i in home.get("/v1/activity").json()["items"] if i["title"].startswith("Connected")]
    assert entries and all(i["undo"]["label"] == "Disconnect" for i in entries)
    newest = entries[0]  # the work connection
    assert home.post(f"/v1/activity/{newest['id']}/undo", json={}).status_code == 200
    shown = source(home)
    assert shown["status"] == "on" and "accounts" not in shown and work not in json.dumps(shown)  # main is untouched, Work is gone
    assert home.app.state.june.connectors.items[ACME].status == "on"


def test_cancelling_a_sign_in_for_more_scopes_leaves_the_account_reading(real_settings, acme, fake_model):
    client = start(settings_with(real_settings, acme, fake_model, read_scopes="pages.read", write_scopes="pages.write"))
    try:
        sign_in(client, acme, allow_changes=False)
        answer = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        state = query_of(acme.page(answer["url"]))["state"]
        assert client.get("/connectors/callback", params={"error": "access_denied", "state": state}).status_code == 400  # they pressed Cancel
        main = client.app.state.june.connectors.items[ACME]
        assert main.status == "on" and main.tokens.signed_in() and main.approved  # what it had still works
        assert source(client)["status"] == "on"
        assert client.app.state.june.connectors.active(ACME) == [main]
        # And the next try opens the page again.
        again = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        assert again["next"] == "open_url"
    finally:
        client.__exit__(None, None, None)


def test_finishing_a_sign_in_for_more_scopes_is_a_new_sign_in_that_asks_again(real_settings, acme, fake_model):
    import datetime as dt

    client = start(settings_with(real_settings, acme, fake_model, read_scopes="pages.read", write_scopes="pages.write"))
    try:
        sign_in(client, acme, allow_changes=False)
        state = client.app.state.june
        grant = state.grants.add(made_by="terminal", kind="mcp.call", target=f"{ACME}/get_page@main", mode="until", until=dt.datetime.now().astimezone() + dt.timedelta(hours=2))
        proposal = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        before = state.connectors.items[ACME].sign_in_id()
        query = query_of(acme.page(proposal["url"]))
        assert client.get("/connectors/callback", params=query).status_code == 200
        main = state.connectors.items[ACME]
        until(lambda: main.allow_changes and main.status == "connecting")
        # The service may have answered as someone else: it is a new sign-in, which the owner approves again, and the old
        # one's grants and approvals end.
        assert acme.requests[-1]["scope"] == "pages.read pages.write" and not main.approved and main.sign_in_id() != before
        assert not state.grants.get(grant.id).active
        decide(client, waiting_ok(client))
        until(lambda: main.status == "on")
        decide(client, proposal["proposal"])  # the approval to allow changes was for the account as it was: it no longer applies
        until(lambda: client.get(f"/v1/proposals/{proposal['proposal']['id']}").json()["status"] in ("done", "failed"))
        assert main.mode == "read_only"
        again = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        assert again.get("next") is None  # its key can write now: no more sign-in, only the approval
        decide(client, again["proposal"])
        until(lambda: main.mode == "ask")
    finally:
        client.__exit__(None, None, None)


def test_after_a_cancelled_upgrade_the_grants_stay_and_the_same_mode_request_opens_the_page_again(real_settings, acme, fake_model):
    import datetime as dt

    client = start(settings_with(real_settings, acme, fake_model, read_scopes="pages.read", write_scopes="pages.write"))
    try:
        sign_in(client, acme, allow_changes=False)
        state = client.app.state.june
        grant = state.grants.add(made_by="terminal", kind="mcp.call", target=f"{ACME}/get_page@main", mode="until", until=dt.datetime.now().astimezone() + dt.timedelta(hours=2))
        first = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        decide(client, first["proposal"])  # the owner says yes to changes, then cancels the page
        until(lambda: state.connectors.items[ACME].mode == "ask")
        assert client.get("/connectors/callback", params={"error": "access_denied", "state": query_of(acme.page(first["url"]))["state"]}).status_code == 400
        main = state.connectors.items[ACME]
        assert main.status == "on" and state.grants.get(grant.id).active  # nothing about the sign-in changed
        again = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        assert again["next"] == "open_url"  # it is in ask but its key can't write: the page opens again
    finally:
        client.__exit__(None, None, None)


def test_a_call_naming_an_account_that_may_not_use_the_tool_is_refused_not_moved(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    add_account(home, acme, "Work", allow_changes=False)  # read only
    fake_model.replies += [call(tool("create_page"), title="Trip", account="Work"), "ok"]
    events = send(home, text="add a trip page", agent="local")
    told = [m["content"] for m in fake_model.calls[-1]["messages"] if m["role"] == "tool"]
    assert told and "Say which account to use it on: Main" in told[-1]
    assert not any(name == "proposal" for name, _ in events)  # no card was made, for Main or anyone


def test_a_services_own_account_argument_is_kept_and_the_selector_does_not_take_its_name(home, acme, fake_model):
    sign_in(home, acme, allow_changes=True)
    fake_model.replies += [call(tool("get_balance"), account="12345"), "ok"]
    send(home, text="balance", agent="local")
    until(lambda: ("get_balance", {"account": "12345"}) in acme.calls)  # one sign-in: nothing added, nothing removed
    add_account(home, acme, "Work", allow_changes=True)
    fake_model.replies += [call(tool("get_balance"), account="12345", june_account="Work"), "ok"]
    events = send(home, text="balance of 12345 on Work", agent="local")
    decide(home, dict(events)["proposal"])  # after the first answer the conversation counts as tainted: even a read asks
    defined = next(t["function"]["parameters"] for t in fake_model.calls[-2]["tools"] if t["function"]["name"] == tool("get_balance"))
    assert set(defined["properties"]) == {"account", "june_account"} and defined["properties"]["june_account"]["enum"] == ["Main", "Work"]
    until(lambda: acme.calls.count(("get_balance", {"account": "12345"})) == 2)  # the service still got its own argument, not the selector


def test_a_lone_second_account_still_shows_in_setup_after_the_first_is_removed(home, acme):
    sign_in(home, acme, allow_changes=True)
    work = add_account(home, acme, "Work", allow_changes=False)["account"]["id"]
    assert home.delete(f"/v1/sources/{ACME}/accounts/main").status_code == 204
    shown = source(home)
    assert [(a["id"], a["label"], a["status"]) for a in shown["accounts"]] == [(work, "Work", "on")]  # its id is how it is changed


def test_a_refresh_asks_for_the_scopes_wanted_now_after_an_account_is_made_read_only(real_settings, acme, fake_model):
    import asyncio

    from mcp.shared.auth import OAuthToken

    client = start(settings_with(real_settings, acme, fake_model, read_scopes="pages.read", write_scopes="pages.write"))
    try:
        sign_in(client, acme, allow_changes=True)
        main = client.app.state.june.connectors.items[ACME]

        async def refresh_form() -> dict:
            provider = main._oauth()
            info = await main.tokens.get_client_info()
            provider.context.client_info = info
            provider.context.current_tokens = OAuthToken(access_token="old", token_type="Bearer", refresh_token="rt-old")
            from urllib.parse import parse_qs

            request = await provider._refresh_token()
            return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}

        assert asyncio.run(refresh_form())["scope"] == "pages.read pages.write"
        assert client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "read_only"}).status_code == 200
        form = asyncio.run(refresh_form())
        assert form["scope"] == "pages.read" and form["grant_type"] == "refresh_token"  # a read only key comes back
    finally:
        client.__exit__(None, None, None)


def test_a_tenant_issuers_openid_metadata_is_found_at_its_own_path(monkeypatch):
    import asyncio

    from june_server import connectors as module

    seen = []
    answers = {
        "https://svc.example/.well-known/oauth-protected-resource/mcp": {"authorization_servers": ["https://login.example/tenant"]},
        "https://login.example/tenant/.well-known/openid-configuration": {"client_id_metadata_document_supported": True},
    }

    class Response:
        def __init__(self, data):
            self.status_code, self._data = (200 if data is not None else 404), data

        def json(self):
            return self._data

    class Http:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, address):
            seen.append(address)
            return Response(answers.get(address))

    monkeypatch.setattr(module.httpx2, "AsyncClient", Http)
    assert asyncio.run(module.takes_documents("https://svc.example/mcp")) is True
    assert "https://login.example/tenant/.well-known/openid-configuration" in seen


def test_each_account_is_judged_on_the_tools_the_service_lists_to_it():
    import asyncio
    from types import SimpleNamespace as NS

    from june_server.config import McpSettings
    from june_server.mcp_client import McpHub

    def tool(name, read_only):
        return NS(name=name, input_schema={}, description="", annotations=NS(read_only_hint=read_only, destructive_hint=None))

    class Link_:
        def __init__(self, tools): self.settings, self._tools = NS(name="con_x"), tools
        async def tools(self): return self._tools

    def account(account_id, label, tools):
        return NS(account_id=account_id, shown_label=label, link=lambda: Link_(tools), mode="ask")

    # The service lists "get_page" as a plain read to Work, and (say, for another plan) as one that changes things to Main.
    main = account("main", "Main", [tool("get_page", False)])
    work = account("a1", "Work", [tool("get_page", True)])
    work.mode = main.mode = "read_only"
    extra = NS(
        links=lambda: {"con_x": Link_([])}, active=lambda server: [main, work], owns=lambda server: True, title=lambda server: "X",
        allows=lambda acct, t: getattr(t.annotations, "read_only_hint", None) is True, reads=lambda server, t: False,
    )
    hub = McpHub(NS(mcp=McpSettings(), connectors=None), extra)
    hub._links = {}
    hub._all = lambda: {"con_x": Link_([])}
    defined = asyncio.run(hub.definitions())
    assert len(defined) == 1
    name = defined[0]["function"]["name"]
    assert hub.accounts_for(name) == {"Work": "a1"}  # Main's own list says it changes things: it may not, whatever Work's says


def test_a_pending_approval_to_allow_changes_does_not_apply_to_an_account_that_replaced_it(home, acme):
    sign_in(home, acme, allow_changes=True)
    work = add_account(home, acme, "Work", allow_changes=False)["account"]["id"]
    proposal = home.patch(f"/v1/sources/{ACME}/accounts/{work}", json={"mode": "ask"}).json()["proposal"]
    assert home.delete(f"/v1/sources/{ACME}/accounts/{work}").status_code == 204
    again = add_account(home, acme, "Work", allow_changes=False)["account"]["id"]  # another account under the same label
    decide(home, proposal)
    until(lambda: home.get(f"/v1/proposals/{proposal['id']}").json()["status"] in ("done", "failed"))
    assert home.get(f"/v1/proposals/{proposal['id']}").json()["status"] == "failed"
    assert home.app.state.june.connectors.account(ACME, again).mode == "read_only"


def test_an_account_the_service_describes_with_other_arguments_is_left_out_of_that_tool():
    import asyncio
    from types import SimpleNamespace as NS

    from june_server.config import McpSettings
    from june_server.mcp_client import McpHub

    def tool(schema):
        return NS(name="get_page", input_schema=schema, description="", annotations=NS(read_only_hint=True, destructive_hint=None))

    class Link_:
        def __init__(self, tools): self.settings, self._tools = NS(name="con_x"), tools
        async def tools(self): return self._tools

    def account(account_id, label, schema):
        return NS(account_id=account_id, shown_label=label, link=lambda: Link_([tool(schema)]), mode="ask")

    main = account("main", "Main", {"type": "object", "properties": {"id": {"type": "string"}}})
    work = account("a1", "Work", {"type": "object", "properties": {"id": {"type": "string"}, "workspace": {"type": "string"}}, "required": ["workspace"]})
    extra = NS(links=lambda: {"con_x": Link_([])}, active=lambda server: [main, work], owns=lambda server: True, title=lambda server: "X",
               allows=lambda acct, t: True, reads=lambda server, t: False)
    hub = McpHub(NS(mcp=McpSettings(), connectors=None), extra)
    hub._links = {}
    hub._all = lambda: {"con_x": Link_([])}
    defined = asyncio.run(hub.definitions())
    (one,) = defined
    assert hub.accounts_for(one["function"]["name"]) == {"Main": "main"}  # offered with Main's arguments; Work's differ, so Work isn't offered this tool
    assert "workspace" not in one["function"]["parameters"]["properties"]  # the schema is Main's, the account it is offered for


def test_signing_in_again_to_a_second_account_has_its_own_undo(home, acme):
    sign_in(home, acme, allow_changes=True)
    work = add_account(home, acme, "Work", allow_changes=True)["account"]["id"]
    state = home.app.state.june
    entry, sign_in_id = state.connectors.items[ACME].settings, state.connectors.sign_in_id(ACME, work)
    seen = []
    state.record_change = lambda *a, **k: seen.append(k)  # what is told to What June Did
    state.connectors.on_reconnected(entry, sign_in_id, work)
    assert seen and seen[0]["undo"].args == {"id": ACME, "account": work, "sign_in": sign_in_id}


def test_declining_the_connection_after_a_scope_upgrade_puts_the_read_only_sign_in_back(real_settings, acme, fake_model):
    client = start(settings_with(real_settings, acme, fake_model, read_scopes="pages.read", write_scopes="pages.write"))
    try:
        sign_in(client, acme, allow_changes=False)
        state = client.app.state.june
        main = state.connectors.items[ACME]
        before = main.sign_in_id()
        proposal = client.patch(f"/v1/sources/{ACME}/accounts/main", json={"mode": "ask"}).json()
        assert client.get("/connectors/callback", params=query_of(acme.page(proposal["url"]))).status_code == 200
        until(lambda: main.status == "connecting")
        decide(client, waiting_ok(client), "deny")  # no to the new sign-in
        until(lambda: main.status == "on")
        assert main.sign_in_id() == before and main.approved and not main.allow_changes and main.mode == "read_only"  # as it was
        assert state.connectors.active(ACME) == [main]
        assert not main._previous_path().exists()  # nothing left over
        kept = state.settings.server.data_dir / "connectors" / f"{ACME}.accounts.json"
        until(lambda: json.loads(kept.read_text())["accounts"][0]["allow_changes"] is False)  # kept that way, so a restart still sees a read-only key
    finally:
        client.__exit__(None, None, None)


def _two_accounts_hub(first, second):
    from types import SimpleNamespace as NS

    from june_server.config import McpSettings
    from june_server.mcp_client import McpHub

    class Link_:
        def __init__(self, tools): self.settings, self._tools = NS(name="con_x"), tools
        async def tools(self): return self._tools

    def account(account_id, label, tool):
        return NS(account_id=account_id, shown_label=label, link=lambda: Link_([tool]), mode="ask")

    main, work = account("main", "Main", first), account("a1", "Work", second)
    extra = NS(links=lambda: {"con_x": Link_([])}, active=lambda server: [main, work], owns=lambda server: True, title=lambda server: "X",
               allows=lambda acct, t: True, reads=lambda server, t: getattr(t.annotations, "read_only_hint", None) is True)
    hub = McpHub(NS(mcp=McpSettings(), connectors=None), extra)
    hub._links = {}
    hub._all = lambda: {"con_x": Link_([])}
    return hub


def _tool(required, read_only):
    from types import SimpleNamespace as NS

    return NS(name="get_page", input_schema={"type": "object", "properties": {"id": {}, "workspace": {}}, "required": required}, description="",
              annotations=NS(read_only_hint=read_only, destructive_hint=None))


def test_schemas_that_differ_only_in_the_order_of_required_are_the_same_tool():
    import asyncio

    hub = _two_accounts_hub(_tool(["id", "workspace"], True), _tool(["workspace", "id"], True))
    (one,) = asyncio.run(hub.definitions())
    assert hub.accounts_for(one["function"]["name"]) == {"Main": "main", "Work": "a1"}


def test_a_tool_runs_without_asking_only_if_every_account_that_may_use_it_has_it_as_a_read():
    import asyncio

    hub = _two_accounts_hub(_tool(["id"], True), _tool(["id"], False))  # the same arguments, but Work's is a change
    (one,) = asyncio.run(hub.definitions())
    assert hub.needs_ok(one["function"]["name"])  # asks: a call on Work would change something
    hub = _two_accounts_hub(_tool(["id"], True), _tool(["id"], True))
    (one,) = asyncio.run(hub.definitions())
    assert not hub.needs_ok(one["function"]["name"])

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
READS = ("read_inbox", "search_pages", "get_page", "get_note", "whoami")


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
    with pytest.raises(Exception, match="read only"):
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
    mine = state.grants.add(kind="mcp.call", target=f"{ACME}/create_page@{work}", mode="until", until=later)
    main = state.grants.add(kind="mcp.call", target=f"{ACME}/create_page@main", mode="until", until=later)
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


def test_a_service_that_takes_metadata_documents_gets_the_projects_and_signs_in_by_the_app_link(home, acme):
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


def test_the_callback_for_the_app_link_knows_its_states(home, acme):
    from june_server.connectors import SHARED_REDIRECT

    acme.service.documents, acme.service.document_redirects = True, [SHARED_REDIRECT]
    fails(home.post("/v1/oauth/callback", json={"state": "nope", "code": "x"}), 404, "not_found")  # a state June never made
    answer = ok(home.post(f"/v1/sources/{ACME}/connect", json={}), OPEN_URL)
    query = query_of(acme.page(answer["url"]))
    assert home.post("/v1/oauth/callback", json={"state": query["state"], "code": query["code"]}).status_code == 204
    fails(home.post("/v1/oauth/callback", json={"state": query["state"], "code": query["code"]}), 409, "conflict")  # used once


def test_an_old_state_is_a_conflict_and_an_error_from_the_service_cancels(home, acme, monkeypatch):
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

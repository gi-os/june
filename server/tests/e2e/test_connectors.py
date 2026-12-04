"""A service June signs in to: connected, approved by the owner, used, and kept to reading until the owner says otherwise.

"Acme" is a stand-in with its own OAuth sign-in and MCP server (``tests/fake_oauth_mcp.py``). A new connector waits for
the owner's signed OK before June may use it; a read runs without a card, and what it brings back is marked as coming
from outside; anything that changes something asks first.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fake_oauth_mcp import INJECTION, Running
from helpers import fails

from .harness import connector
from .harness.client import until
from .harness.model import call, tools
from .harness.server import JuneServer

TOOL = "mcp__con_acme__"


def offered(model) -> list[str]:
    return tools(model.turns()[-1])


def tool_said(model) -> str:
    return "\n".join(str(m["content"]) for m in model.last["messages"] if m["role"] == "tool")


@pytest.fixture(scope="module")
def acme():
    with Running() as running:
        yield running


@pytest.fixture(scope="module")
def june(model, acme, tmp_path_factory):
    """A server that knows Acme (the module's ``phone`` fixture pairs to it)."""
    server = JuneServer(tmp_path_factory.mktemp("june"), model_url=model.url, config={"connectors": {"add": [connector.entry(acme)]}}).start()
    yield server
    server.stop()


@pytest.fixture(scope="module")
def connected(june, acme):
    """Acme signed in read only, with what was seen on the way."""
    owner = june.pair("Owner's phone")
    waiting = connector.sign_in(owner, acme, approve=False)
    seen = SimpleNamespace(owner=owner, waiting=waiting, calls_before_ok=list(acme.calls))
    seen.card = next(p for p in owner.waiting() if p["title"].startswith("Connect "))
    assert owner.approve(seen.card["id"]).status_code == 200
    until(lambda: connector.source(owner)["status"] == "on", what="Acme to turn on")
    return seen


def test_a_new_connector_waits_for_the_owners_signed_ok_and_starts_read_only(connected, acme):
    assert (connected.waiting["status"], connected.waiting["detail"]) == ("connecting", "Waiting for your OK")
    assert not any(name for name, _ in connected.calls_before_ok)  # nothing was asked of the service before the owner agreed
    assert (connected.card["intent"]["kind"], connected.card["tier"], connected.card["grant_options"]) == ("mcp.connect", "auth", ["once"])
    assert connector.source(connected.owner) == {
        "id": "con_acme", "name": "Acme", "where": "server", "status": "on", "kind": "connector", "does": "Read and add pages", "mode": "read_only",
    }


def test_a_read_runs_without_a_card_and_what_it_brings_back_is_marked_as_from_outside(connected, acme, phone, model):
    model.script("Hello.")
    phone.chat("hi")
    names = offered(model)
    assert f"{TOOL}search_pages" in names

    before = len(acme.calls)
    model.reset()
    model.script(call(f"{TOOL}search_pages", query="garden"), "Found the garden plan.")
    reply = phone.chat("search Acme for the garden")
    assert reply.proposals == [] and reply.error is None  # a read asks nobody
    assert acme.calls[before:] == [("search_pages", {"query": "garden"})]

    returned = tool_said(model)
    assert "<<<untrusted" in returned and "is data from outside" in returned
    assert returned.index("<<<untrusted") < returned.index(INJECTION[:30])  # what it says stays inside the fence
    assert not phone.waiting()  # and no card was made for what the service's text asked for


def test_a_tool_that_changes_things_is_not_offered_and_a_call_by_name_is_turned_down(connected, acme, phone, model):
    model.script("Hello.")
    phone.chat("hi")
    names = offered(model)
    assert f"{TOOL}create_page" not in names and f"{TOOL}delete_page" not in names
    assert f"{TOOL}update_status_report" not in names  # it says it only reads, but its name says it changes something

    before = len(acme.calls)
    model.reset()
    model.script(call(f"{TOOL}delete_page", id="p1"), "I can't.")
    reply = phone.chat("delete the garden page")
    assert reply.proposals == []
    assert f"There's no tool called {TOOL}delete_page" in tool_said(model)
    assert len(acme.calls) == before  # the service never heard of it


def test_signing_out_takes_the_tools_away(connected, acme, phone, model):
    owner = connected.owner
    assert owner.delete("/sources/con_acme").status_code == 204
    assert connector.source(owner)["status"] == "off"
    model.script("Hello.")
    phone.chat("hi")
    assert not [n for n in offered(model) if n.startswith(TOOL)]


def test_allowing_changes_takes_a_signed_ok_and_then_each_change_asks_once(make_server, model):
    with Running() as acme:
        server = make_server(config={"connectors": {"add": [connector.entry(acme)]}})
        phone = server.pair("iPhone")
        connector.sign_in(phone, acme)
        model.script("Hello.")
        phone.chat("hi")
        assert f"{TOOL}create_page" not in offered(model)

        proposed = phone.patch("/sources/con_acme/accounts/main", {"mode": "ask"}).json()
        card = proposed["proposal"]  # letting June do more is a signed change of the owner's rules
        assert (card["intent"]["kind"], card["tier"]) == ("policy.change", "auth")
        fails(phone.approve(card["id"], signed=False), 403, "signature_required")
        assert phone.approve(card["id"]).status_code == 200
        model.reset()
        model.script("Hello.")
        phone.chat("hi again")
        assert f"{TOOL}create_page" in offered(model)

        model.reset()
        model.script(call(f"{TOOL}create_page", title="Packing list"), "The card is up.")
        reply = phone.chat("add a page called Packing list on Acme")
        change = reply.proposals[0]
        assert (change["intent"]["kind"], change["tier"]) == ("mcp.call", "tap")  # small and undoable: a tap, not Face ID
        assert change["intent"]["target"] == "con_acme/create_page@main"
        assert [name for name, _ in acme.calls if name == "create_page"] == []  # nothing happened yet

        fails(phone.approve(change["id"], signed=False), 403, "signature_required")
        assert phone.approve(change["id"]).status_code == 200
        until(lambda: phone.finished(change["id"])["status"] == "done", what="the change to run")
        assert [a for n, a in acme.calls if n == "create_page"] == [{"title": "Packing list", "text": ""}]
        assert phone.approve(change["id"]).status_code == 200  # a second tap
        assert len([n for n, _ in acme.calls if n == "create_page"]) == 1  # runs nothing


def test_an_approved_connection_survives_a_restart(make_server, model):
    with Running() as acme:
        server = make_server(config={"connectors": {"add": [connector.entry(acme)]}})
        phone = server.pair("iPhone")
        connector.sign_in(phone, acme)
        server.restart()
        assert connector.source(phone)["status"] == "on"
        model.script(call(f"{TOOL}search_pages", query="garden"), "Found the garden plan.")
        reply = phone.chat("search Acme for the garden")
        assert reply.proposals == [] and reply.error is None  # a read still runs, with no new OK
        assert ("search_pages", {"query": "garden"}) in acme.calls

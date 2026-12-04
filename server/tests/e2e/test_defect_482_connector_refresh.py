"""Issue 482: a connector's refresh token is never used.

A service that hands out an access token and a refresh token should keep working when the access token stops being
accepted, without the owner: June uses the saved refresh token, and Setup says "Sign in again" only when the refresh
itself is turned down. Before the fix the call failed, the service's token endpoint never saw a `refresh_token` grant, and
Setup showed the connector as `error`.

(The call is the first thing June reads in a fresh conversation: after an earlier read in the same conversation a second
one asks for a card first, which is the rule about outside text and not what this is about.)
Fixed in #586; this test failed on the code before it.
"""

from __future__ import annotations

from fake_oauth_mcp import Running

from .harness import connector
from .harness.model import call

TOOL = "mcp__con_acme__"


def test_a_connector_whose_access_token_stopped_working_is_refreshed_not_signed_in_again(make_server, model):
    with Running() as acme:
        server = make_server(config={"connectors": {"add": [connector.entry(acme)]}})
        phone = server.pair("iPhone")
        connector.sign_in(phone, acme)

        acme.service.access.clear()  # the service stops accepting the access token, as one that has run out
        assert acme.service.refresh, "the service gave no refresh token to keep"
        asked_before = len(acme.service.token_forms)

        model.script(call(f"{TOOL}search_pages", query="garden"), "Found the garden plan.")
        reply = phone.chat("search Acme for the garden")
        assert reply.proposals == [], "a read of a read-only service should not need a card"
        grants = [form.get("grant_type") for form in acme.service.token_forms[asked_before:]]
        assert "refresh_token" in grants, f"the service was asked for: {grants}"
        assert [n for n, _ in acme.calls].count("search_pages") == 1  # and the call went through
        assert connector.source(phone)["status"] == "on"  # Setup does not say "Sign in again"

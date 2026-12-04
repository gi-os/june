"""Each kind of token reaches the routes it may and no others: app, read and mcp (contract 0.10)."""

from __future__ import annotations

import contract
from helpers import fails, ok

MCP_INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def mcp(device):
    return device.request("POST", "/mcp", root=True, json=MCP_INITIALIZE, headers=MCP_HEADERS)


def test_a_read_token_reads_and_nothing_else(june, phone):
    reader = june.pair("Dashboard", scope="read")
    assert reader.paired["can_approve"] is False and reader.paired["scope"] == "read"
    ok(reader.get("/status"), contract.STATUS)
    assert reader.get("/proposals").status_code == 200  # reading is what it is for
    fails(reader.post("/chat/messages", {"text": "hello"}), 403, "wrong_scope")
    fails(reader.post("/proposals/prop_nothing", {"decision": "approve", "revision": 1}), 403, "wrong_scope")
    fails(reader.patch("/settings/autonomy", {"groups": [{"id": "commands", "choice": "deny"}]}), 403, "wrong_scope")
    assert mcp(reader).status_code == 401  # and it is not let into the tool door
    assert reader.delete("/pair").status_code == 204  # it may forget itself
    fails(reader.get("/status"), 401, "unauthorized")


def test_a_tool_token_reaches_the_tool_door_and_not_the_phones_routes(june, phone):
    claude = june.pair("Claude Code", scope="mcp")
    assert claude.paired["scope"] == "mcp"
    fails(claude.get("/proposals"), 403, "wrong_scope")
    fails(claude.get("/today"), 403, "wrong_scope")
    fails(claude.post("/chat/messages", {"text": "hello"}), 403, "wrong_scope")
    opened = mcp(claude)
    assert opened.status_code == 200 and opened.json()["result"]["serverInfo"]["name"]  # /mcp answers a token made for it
    assert claude.delete("/pair").status_code == 204


def test_a_phone_token_is_not_a_tool_token(june, phone):
    ok(phone.get("/status"), contract.STATUS)
    assert phone.get("/proposals").status_code == 200
    assert mcp(phone).status_code == 401  # a phone that signs is not let into /mcp (docs/mcp.md)

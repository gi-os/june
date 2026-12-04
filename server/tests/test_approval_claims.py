"""What the claims table says about who may approve (APPR-9 and APPR-10, #451)."""

from helpers import fails
from phone import Phone
from test_signed_approvals import pair, server, switch_on  # noqa: F401 (fixture)


def test_an_mcp_token_can_neither_approve_nor_deny_nor_read_a_proposal(server):
    phone = pair(server, "iPhone", Phone())
    claude_code = pair(server, "Claude Code", scope="mcp")  # what docs/mcp.md has Claude Code pair with
    switch_on(server, claude_code)  # (paired after a phone that signs, it waits and opens nothing until the owner approves it)
    seen = phone.proposal("prop_table")
    for decision in ("approve", "deny"):
        fails(claude_code.post("/v1/proposals/prop_table", {"decision": decision, "revision": seen["revision"]}), 403, "wrong_scope")
    fails(claude_code.get("/v1/proposals/prop_table"), 403, "wrong_scope")
    fails(claude_code.post("/v1/tasks/task_0001/approvals/apr_1", {"decision": "approve"}), 403, "wrong_scope")  # the older Desk route too
    assert phone.proposal("prop_table")["status"] == "waiting"  # nothing it sent changed anything

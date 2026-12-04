"""``GET /gate`` and ``GET /gate/audit`` (contract 0.10, The gate): what the gate already knows, as the contract writes it.

The read side only: pause and resume are not served here."""

from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest

from helpers import fails
from phone import Phone
from june_server.gate_view import AuditPage, audit_entry, audit_page
from june_server.sentinel import Sentinel
from test_gate_log_whole_lines import Disk
from test_signed_approvals import finished, pair, server  # noqa: F401 (fixture)

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")
AUDIT_KEYS = {
    "seq", "at", "event", "kind", "target", "verdict", "rule", "result", "proposal_id", "grant_id", "device_id", "signed_with",
    "amount", "trigger", "source", "note_id", "by", "late", "hash",
}


def gate(device) -> dict:
    done = device.get("/v1/gate")
    assert done.status_code == 200, done.text
    return done.json()


def lines(server) -> list[dict]:
    return [json.loads(line) for line in server.app.state.sentinel.audit_path.read_text().splitlines()]


# --- GET /gate -------------------------------------------------------------------------------------------------


def test_the_gate_answers_in_the_contracts_shape(server):
    phone = pair(server, "iPhone", Phone())
    body = gate(phone)
    assert set(body) == {"paused", "spent_today", "caps", "signed_only", "log"}  # the fields marked ? are left out
    assert body["paused"] is False and body["signed_only"] is True and body["caps"] == {}
    assert body["spent_today"] == {"amount": "0", "currency": "USD"}
    assert set(body["log"]) == {"entries", "head"} and isinstance(body["log"]["entries"], int)
    assert re.fullmatch(r"[0-9a-f]{64}", body["log"]["head"])


def test_a_pause_from_the_command_line_shows_who_when_and_why(server):
    phone = pair(server, "iPhone", Phone())
    sentinel = server.app.state.sentinel
    sentinel.pause("checking a bill", by="terminal")
    body = gate(phone)
    assert body["paused"] is True and body["why"] == "checking a bill" and body["by"] == "server" and ISO.match(body["since"])
    assert "problem" not in body
    sentinel.resume(by="terminal")
    assert set(gate(phone)) == {"paused", "spent_today", "caps", "signed_only", "log"}  # nothing of the pause is left


@pytest.mark.parametrize("name", ["June", "server", "  JUNE ", "Server", "terminal", "Sentinel"])
def test_a_device_called_june_or_server_does_not_pass_for_the_gate_or_the_terminal(server, name):
    """Who paused is a kind of actor the gate wrote down, not a name anyone can type: a phone called "June" is shown as a phone."""
    phone = pair(server, "iPhone", Phone())
    data = server.app.state.settings.server.data_dir
    (data / "paused.json").write_text(json.dumps({"since": "2026-12-01T09:00:00+01:00", "by": name, "kind": "device", "reason": "away"}))
    shown = gate(phone)["by"]
    assert shown == f"{name.strip()} (device)" and shown not in ("June", "server")
    (data / "paused.json").write_text(json.dumps({"since": "2026-12-01T09:00:00+01:00", "by": "terminal", "kind": "terminal", "reason": "away"}))
    assert gate(phone)["by"] == "server"
    (data / "paused.json").write_text(json.dumps({"since": "2026-12-01T09:00:00+01:00", "by": "sentinel", "kind": "gate", "reason": "away"}))
    assert gate(phone)["by"] == "June"


def test_a_gate_that_stopped_herself_is_by_june_with_the_problem_and_never_a_path(server):
    phone = pair(server, "iPhone", Phone())
    data = server.app.state.settings.server.data_dir
    policy = data / "sentinel.json"
    policy.write_text(json.dumps({"verdicts": {"mail.send": "Allow"}}))  # "Allow" is not a verdict
    body = gate(phone)
    assert body["paused"] is True and body["by"] == "June" and body["why"] == "The policy file is not valid" and "since" not in body
    assert body["problem"] == "sentinel.json can't be read: verdicts: 'mail.send' must be allow, ask or deny"
    policy.write_text("{}")
    assert "problem" not in gate(phone) and gate(phone)["paused"] is False  # fixed: it goes
    policy.write_text('{"profile": "default"}')  # (a new change, so she reads it again) ...
    policy.chmod(0o000)  # ... and then can't open it: the words are about the file, not where it is
    try:
        said = gate(phone)["problem"]
    finally:
        policy.chmod(0o600)
    assert said.startswith("sentinel.json can't be read: ") and str(data) not in said and "Permission denied" in said


def test_caps_that_are_set_and_caps_that_are_not(server):
    phone = pair(server, "iPhone", Phone())
    autonomy = server.app.state.sentinel.autonomy
    assert gate(phone)["caps"] == {}
    autonomy.set(money={"per_day": Decimal("100"), "per_purchase": Decimal("25.50"), "just_do_it": Decimal("10")})
    assert gate(phone)["caps"] == {
        "per_day": {"amount": "100", "currency": "USD"}, "per_purchase": {"amount": "25.5", "currency": "USD"},
        "just_do_it": {"amount": "10", "currency": "USD"},
    }
    autonomy.set(money={"per_day": None, "just_do_it": None})
    assert gate(phone)["caps"] == {"per_purchase": {"amount": "25.5", "currency": "USD"}}


def test_spent_today_follows_what_was_approved(server):
    phone = pair(server, "iPhone", Phone())
    assert phone.approve("prop_latte").status_code == 200
    finished(phone, "prop_latte")
    assert gate(phone)["spent_today"] == {"amount": "6.75", "currency": "USD"}


def test_unsigned_approvers_are_counted_and_left_out_when_there_are_none(server):
    old = pair(server, "Old phone")  # no keys, and signed only is off: it approves with its token alone
    body = gate(old)
    assert body["unsigned_approvers"] == 1 and body["signed_only"] is False


def test_unsigned_approvers_is_left_out_when_every_approver_signs(server):
    phone = pair(server, "iPhone", Phone())
    assert "unsigned_approvers" not in gate(phone)


def test_the_logs_entries_and_head_are_the_last_line_of_the_file(server):
    phone = pair(server, "iPhone", Phone())
    server.app.state.sentinel.admin("autonomy", "commands", "stricter: Never", by="iPhone")
    last = lines(server)[-1]
    assert gate(phone)["log"] == {"entries": last["seq"], "head": last["hash"]}


@pytest.mark.parametrize("path", ["/v1/gate", "/v1/gate/audit"])
def test_who_may_read_the_gate(server, path):
    phone, reader = pair(server, "iPhone", Phone()), pair(server, "Dashboard", scope="read")
    tools = pair(server, "Claude", scope="mcp")
    assert phone.get(path).status_code == 200 and reader.get(path).status_code == 200
    fails(tools.get(path), 403, "wrong_scope")  # an mcp token reaches /mcp and nothing under /v1
    fails(server.get(path), 401, "unauthorized")


# --- GET /gate/audit -------------------------------------------------------------------------------------------


def test_the_log_page_has_the_contracts_fields_newest_first_and_no_start_lines(server):
    phone = pair(server, "iPhone", Phone())
    sentinel = server.app.state.sentinel
    sentinel.check_now("command.run", "touch x", "to make a file")
    sentinel.begin("file.write", "only-in-a-start-line", ref=1, approval="prop_start")  # an internal line: never shown
    sentinel.begin("command.run", "touch x", ref=2, approval="prop_1")
    sentinel.record("command.run", "touch x", "ok", ref=2, approval="prop_1", spent="3.50")
    sentinel.approval("command.run", "touch x", "approved", proposal="prop_1", device="dev_ab", by="iPhone", signed_with="auth")
    sentinel.admin("device_added", "dev_cd", "iPad, app", "pairing")
    sentinel.refused("net.fetch", "127.0.0.1:80", "Not a public address", rule="address", detail="June's browser")
    page = phone.get("/v1/gate/audit").json()
    items = page["items"]
    assert "more" not in page and all(set(item) <= AUDIT_KEYS and ISO.match(item["at"]) for item in items)
    assert [item["seq"] for item in items] == sorted((item["seq"] for item in items), reverse=True)  # newest first
    assert [(item["event"], item["kind"]) for item in items[:5]] == [
        ("check", "net.fetch"), ("admin", "device_added"), ("approval", "command.run"), ("result", "command.run"), ("check", "command.run"),
    ]
    refused, added, approval, result, check = items[:5]
    assert (refused["verdict"], refused["rule"], refused["target"]) == ("deny", "address", "127.0.0.1:80") and "reason" not in refused
    assert (added["target"], added["by"]) == ("dev_cd", "pairing")
    assert (approval["proposal_id"], approval["device_id"], approval["signed_with"], approval["by"], approval["result"]) == (
        "prop_1", "dev_ab", "auth", "iPhone", "approved",
    )
    assert (result["result"], result["proposal_id"], result["amount"]) == ("ok", "prop_1", {"amount": "3.5", "currency": "USD"})
    assert "signed_with" not in result and "device_id" not in result  # nothing borrowed from another line
    assert check["verdict"] in ("ask", "allow", "deny") and check["rule"] and "detail" not in check
    assert not any(item["target"] == "only-in-a-start-line" for item in items if item.get("target"))  # a start line is no event
    by_seq = {line["seq"]: line["hash"] for line in lines(server)}
    assert all(item["hash"] == by_seq[item["seq"]] for item in items)  # the hash the chain holds, so the app can compare


def test_a_line_written_after_it_happened_says_late_and_no_other_does(server):
    phone = pair(server, "iPhone", Phone())
    sentinel = server.app.state.sentinel
    disk = Disk()
    sentinel._write_bytes = disk
    sentinel.check_now("command.run", "touch x", "to make a file")
    disk.room = 0  # a full disk: a line that says what already happened is kept, and written when there is room
    sentinel.admin("device_removed", "dev_1", "Removed Old phone", by="Phone terminal")
    sentinel.record("command.run", "touch x", "ok")
    disk.room = None
    sentinel.approval("command.run", "touch x", "approved", proposal="prop_1", device="dev_ab", by="iPhone", signed_with="auth")
    items = phone.get("/v1/gate/audit").json()["items"]
    mine = [item for item in reversed(items) if item["kind"] in ("command.run", "device_removed")]
    assert [(item["event"], item["kind"], item.get("late")) for item in mine] == [
        ("check", "command.run", None), ("admin", "device_removed", True), ("result", "command.run", True), ("approval", "command.run", None),
    ]
    assert not any(item.get("late") is False for item in items)  # true, or left out: never false


@pytest.mark.parametrize("value, shown", [(True, True), (False, None), ("true", None), (1, None), (None, None)])
def test_late_is_shown_only_when_the_line_says_exactly_true(value, shown):
    raw = {"ev": "admin", "ts": "2026-12-04T10:00:00+00:00", "seq": 1, "hash": "0" * 64, "kind": "device_removed", "late": value}
    assert audit_entry(raw, "USD").late is shown


def test_the_log_page_pages_back_with_before_and_says_when_there_is_more(server):
    phone = pair(server, "iPhone", Phone())
    sentinel = server.app.state.sentinel
    for number in range(120):
        sentinel.admin("autonomy", "commands", f"change {number}", by="iPhone")
    shown = [line["seq"] for line in lines(server) if line["ev"] != "start"]
    first = phone.get("/v1/gate/audit", params={"limit": 50}).json()
    assert len(first["items"]) == 50 and first["more"] is True
    second = phone.get("/v1/gate/audit", params={"limit": 50, "before": first["items"][-1]["seq"]}).json()
    assert len(second["items"]) == 50 and second["more"] is True and second["items"][0]["seq"] < first["items"][-1]["seq"]
    rest = phone.get("/v1/gate/audit", params={"limit": 200, "before": second["items"][-1]["seq"]}).json()
    assert "more" not in rest
    assert [item["seq"] for item in (*first["items"], *second["items"], *rest["items"])] == sorted(shown, reverse=True)


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "limit=lots", "before=0", "before=soon"])
def test_a_page_that_asks_for_nonsense_is_a_422(server, query):
    phone = pair(server, "iPhone", Phone())
    fails(phone.get(f"/v1/gate/audit?{query}"), 422, "invalid_request")


def test_a_log_that_cannot_be_read_is_a_503_in_words(server):
    phone = pair(server, "iPhone", Phone())
    path = server.app.state.sentinel.audit_path
    path.chmod(0o000)
    try:
        body = fails(phone.get("/v1/gate/audit"), 503, "unavailable")
    finally:
        path.chmod(0o600)
    assert body["error"]["message"] == "June can't read her log right now." and str(path.parent) not in body["error"]["message"]


def test_no_log_yet_is_an_empty_page(tmp_path):
    page = audit_page(Sentinel(tmp_path), None, 50, "USD")
    assert page == AuditPage(items=[], more=None) and list(Sentinel(tmp_path).read_back()) == []


def test_reading_back_crosses_blocks_without_skipping_or_repeating_a_line(tmp_path):
    sentinel = Sentinel(tmp_path)
    for number in range(400):  # over 200 KB, more than three blocks of 64 KB
        sentinel.admin("autonomy", "x" * 280, f"change {number} " + "y" * 250, by="iPhone")
    found = [entry["seq"] for entry in sentinel.read_back()]
    assert found == list(range(400, 0, -1))
    assert [entry["seq"] for entry in sentinel.read_back(before=51)] == list(range(50, 0, -1))
    assert [entry["seq"] for entry in sentinel.read_back(before=1)] == []


def test_a_name_reaches_the_log_page_as_the_devices_show_it(server):
    """A device's name is whatever it sent: the page shows it plain, on one line and cut, as the devices do."""
    phone = pair(server, "iPhone", Phone())
    server.app.state.sentinel.admin("grant_end", "grant_1", "ended", by="Evil\x1b[31m   name\n" + "x" * 200)
    shown = next(item for item in phone.get("/v1/gate/audit").json()["items"] if item["kind"] == "grant_end")["by"]
    assert "\x1b" not in shown and "\n" not in shown and "  " not in shown and shown.startswith("Evil [31m name") and len(shown) <= 60

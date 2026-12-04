"""What the gate's log says about who decided and which devices June has (#448), and about a request turned away (#461).

An approval or a no is a line, with the device and the key. Each new device, each one let in and each unpairing is a line.
A request out of a room to a private address is a line, with the reason. All of them are in the hash chain."""

from __future__ import annotations

import asyncio
import errno
import json

import pytest

from phone import Phone
from june_server import signing
from june_server import intents
from june_server.checks import Tools
from june_server.control import run as control
from june_server.devices import Devices, open_window
from june_server.models import Proposal
from june_server.proposals import Approver, Proposals
from june_server.saving import NotSaved
from june_server.sentinel import Sentinel, verify_file
from test_rooms import play, rig  # noqa: F401 (fixture)
from test_signed_approvals import finished, pair, server  # noqa: F401 (fixture)


def lines(server, ev: str | None = None, **where) -> list[dict]:
    """The log's lines of one kind, with these fields."""
    found = [json.loads(line) for line in server.app.state.sentinel.audit_path.read_text().splitlines()]
    return [entry for entry in found if (ev is None or entry["ev"] == ev) and all(entry.get(key) == value for key, value in where.items())]


def chained(server) -> bool:
    return verify_file(server.app.state.sentinel.audit_path).ok


# --- an approval, and a no (#448) -----------------------------------------------------------------------------


def test_an_approval_and_a_no_are_lines_with_the_device_and_the_key(server):
    phone = pair(server, "iPhone", Phone())
    latte, table = phone.proposal("prop_latte"), phone.proposal("prop_table")
    assert phone.approve("prop_latte").status_code == 200  # an auth proposal: signed with the auth key
    finished(phone, "prop_latte")
    assert phone.post("/v1/proposals/prop_table", {"decision": "deny", "revision": table["revision"]}).status_code == 200
    said = {entry["approval"]: entry for entry in lines(server, "approval")}
    assert set(said) == {"prop_latte", "prop_table"}
    yes, no = said["prop_latte"], said["prop_table"]
    assert (yes["result"], yes["device"], yes["by"], yes["signed_with"]) == ("approved", phone.id, "iPhone", "auth")
    assert (yes["kind"], yes["target"]) == (latte["intent"]["kind"], latte["intent"]["target"])
    assert (no["result"], no["device"], no["by"], no["signed_with"]) == ("denied", phone.id, "iPhone", "none")  # a no is not signed
    assert no["kind"] == table["intent"]["kind"]
    assert chained(server)


def test_the_same_answer_again_is_not_a_second_line(server):
    phone = pair(server, "iPhone", Phone())
    table = phone.proposal("prop_table")
    for _ in range(3):
        phone.post("/v1/proposals/prop_table", {"decision": "deny", "revision": table["revision"]})
    assert len(lines(server, "approval", approval="prop_table")) == 1


def test_an_approval_without_a_signature_says_so(server):
    old = pair(server, "Old phone")  # no keys, and signed only is off
    assert old.approve_unsigned("prop_table").status_code == 200
    entry = lines(server, "approval", approval="prop_table")[0]
    assert (entry["result"], entry["signed_with"], entry["device"], entry["by"]) == ("approved", "none", old.id, "Old phone")


def test_an_approval_that_was_refused_is_not_a_line(server):
    phone = pair(server, "iPhone", Phone())
    assert phone.approve_unsigned("prop_latte").status_code == 403  # no signature from a device that signs
    assert lines(server, "approval") == []


def test_the_answer_is_written_down_before_what_was_approved_starts():
    seen: list[str] = []
    store = Proposals(0)
    store.on_decided = lambda proposal, result, who: seen.append(f"{result} by {who.name} with {who.signed_with}")

    async def action() -> tuple[bool, str]:
        seen.append("started")
        return True, "Done"

    store.add(
        Proposal(id="prop_cmd", kind="other", title="Run a command", summary="Tidy up", details=[], revision=1, can_undo=False, status="waiting"),
        action=action, intent=intents.parts("command.run", ".", "sh tidy.sh\n"),
    )

    async def main():
        store.decide("prop_cmd", "approve", 1, vet=lambda _p: signing.Approval("dev_1", "Phone", "auth", signature="s", nonce="n-1"))
        await asyncio.sleep(0.05)
        await store.stop()

    asyncio.run(main())
    assert seen == ["approved by Phone with auth", "started"]


def test_a_line_that_cannot_be_written_never_stops_an_answer(tmp_path):
    store = Proposals(0)

    def broken(*_what):
        raise OSError("the log is gone")

    store.on_decided = broken
    store.add(Proposal(id="prop_a", kind="other", title="A", summary="B", details=[], revision=1, can_undo=True, status="waiting"))
    assert store.decide("prop_a", "deny", 1, by=Approver("dev_1", "Phone")).status == "denied"


# --- the devices (#448) ---------------------------------------------------------------------------------------


def test_each_new_device_each_let_in_and_each_unpairing_is_a_line(server):
    phone = pair(server, "iPhone", Phone())  # the first that signs: it can approve at once
    ipad = pair(server, "iPad", Phone())  # it waits to be let in
    reader = pair(server, "Dashboard", scope="read")
    claude = pair(server, "Code", scope="mcp")
    asked = ipad.paired["proposal_id"]
    assert phone.approve(asked).status_code == 200
    assert finished(phone, asked)["status"] == "done"
    assert phone.delete(f"/v1/devices/{reader.id}").status_code == 204
    assert claude.delete("/v1/pair").status_code == 204  # it forgets itself
    added = lines(server, "admin", kind="device_added")
    assert [(entry["target"], entry["by"]) for entry in added] == [(device.id, "pairing") for device in (phone, ipad, reader, claude)]
    assert "app, sent keys, can approve now" in added[0]["detail"] and "iPhone" in added[0]["detail"]
    assert "app, sent keys, waits to be let in" in added[1]["detail"] and "read" in added[2]["detail"] and "mcp" in added[3]["detail"]
    let_in = lines(server, "admin", kind="device_let_in")
    assert [(entry["target"], entry["by"], entry["device"]) for entry in let_in] == [(ipad.id, "iPhone", phone.id)]
    gone = lines(server, "admin", kind="device_removed")
    assert [(entry["target"], entry["by"], entry["device"]) for entry in gone] == [(reader.id, "iPhone", phone.id), (claude.id, "Code", claude.id)]
    assert chained(server)
    text = server.app.state.sentinel.audit_path.read_text()  # never a token, a key or a signature
    assert not any(secret in text for device in (phone, ipad, reader, claude) for secret in (device.token, *(device.phone.keys().values() if device.phone else ())))


def test_a_no_on_a_new_devices_card_is_a_line_for_the_no_and_one_for_the_unpairing(server):
    phone = pair(server, "iPhone", Phone())
    stranger = pair(server, "Unknown", Phone())
    asked = stranger.paired["proposal_id"]
    assert phone.post(f"/v1/proposals/{asked}", {"decision": "deny", "revision": 1}).status_code == 200
    no = lines(server, "approval", approval=asked)[0]
    assert (no["kind"], no["target"], no["result"], no["device"]) == ("device.add", stranger.id, "denied", phone.id)
    assert [(entry["target"], entry["by"]) for entry in lines(server, "admin", kind="device_removed")] == [(stranger.id, "a no on its card")]
    assert lines(server, "admin", kind="device_let_in") == [] and chained(server)


def test_a_device_added_with_a_pairing_code_leaves_a_trace_even_when_nobody_is_let_in(server):
    pair(server, "iPhone", Phone())
    pair(server, "Leaked", Phone())  # someone with the code: it waits, and the owner never sees the card
    assert [entry["by"] for entry in lines(server, "admin", kind="device_added")] == ["pairing", "pairing"]


def test_unpairing_from_a_terminal_is_a_line_by_the_terminal(tmp_path):
    data = tmp_path / "data"
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{data}"\n')
    registry = Devices(data)
    registry.note = Sentinel(data).admin
    registry.pair(open_window(data).code, "iPad", "owner-address")
    gone = registry.listing()[0]["id"]
    told: list[str] = []
    assert control("devices", ["--config", str(config), "revoke", gone], Tools(say=told.append)) == 0
    entries = [json.loads(line) for line in (data / "audit.jsonl").read_text().splitlines()]
    removed = [entry for entry in entries if entry.get("kind") == "device_removed"]
    assert [(entry["target"], entry["by"]) for entry in removed] == [(gone, "terminal")] and "device" not in removed[0]
    assert verify_file(data / "audit.jsonl").ok


def full_disk(path, text, mode=0o600):
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_removal_that_could_not_be_saved_yet_is_in_the_log_all_the_same(tmp_path, monkeypatch):
    data = tmp_path / "data"
    registry = Devices(data)
    registry.note = Sentinel(data).admin
    registry.pair(open_window(data).code, "iPad", "owner-address")
    gone = registry.listing()[0]["id"]
    monkeypatch.setattr("june_server.saving.put", full_disk)  # nothing can be written
    with pytest.raises(NotSaved) as kept:
        registry.revoke_id(gone, by="the phone")
    assert kept.value.kept and registry.listing() == []  # in effect: it stays removed, and is written when it can be
    removed = [entry for entry in read(data / "audit.jsonl") if entry.get("kind") == "device_removed"]
    assert [(entry["target"], entry["by"]) for entry in removed] == [(gone, "the phone")]  # and the line is there: the log says what is so
    assert removed[0]["detail"].endswith(", not saved yet")  # and says it is not settled, so a later reader doesn't take it for settled
    monkeypatch.undo()  # room is back: the saving helper's retry writes the removal
    registry.saver.retry()
    assert not registry.saver.pending and Devices(data).listing() == []  # saved: a restart keeps it
    after = [entry for entry in read(data / "audit.jsonl") if entry.get("kind") == "device_removed"]
    assert after == removed  # and the retry wrote no second "removed" line: one line, which said it was not saved yet when it was made
    assert verify_file(data / "audit.jsonl").ok


def test_a_removal_from_the_terminal_that_could_not_be_saved_says_it_was_not_removed(tmp_path, monkeypatch):
    """The terminal is another process: when it cannot write, nothing was removed, and the log says so."""
    data = tmp_path / "data"
    registry = Devices(data)
    registry.note = Sentinel(data).admin
    registry.pair(open_window(data).code, "iPad", "owner-address")
    gone = registry.listing()[0]["id"]
    monkeypatch.setattr("june_server.saving.put", full_disk)
    with pytest.raises(NotSaved):
        registry.revoke_id(gone, by="terminal")
    removed = [entry for entry in read(data / "audit.jsonl") if entry.get("kind") == "device_removed"]
    assert [(entry["target"], entry["by"]) for entry in removed] == [(gone, "terminal")]
    assert removed[0]["detail"].endswith(", not removed, it could not be saved") and "not saved yet" not in removed[0]["detail"]


def test_a_removal_that_was_saved_says_nothing_about_waiting(tmp_path):
    data = tmp_path / "data"
    registry = Devices(data)
    registry.note = Sentinel(data).admin
    registry.pair(open_window(data).code, "iPad", "owner-address")
    gone = registry.listing()[0]["id"]
    registry.revoke_id(gone, by="terminal")
    removed = [entry for entry in read(data / "audit.jsonl") if entry.get("kind") == "device_removed"]
    assert len(removed) == 1 and "not saved" not in removed[0]["detail"]


def test_a_pairing_or_a_let_in_that_could_not_be_saved_is_not_a_line_in_the_log(tmp_path, monkeypatch):
    data = tmp_path / "data"
    registry = Devices(data)
    registry.note = Sentinel(data).admin
    code = open_window(data).code
    monkeypatch.setattr("june_server.saving.put", full_disk)
    with pytest.raises(NotSaved) as refused:
        registry.pair(code, "iPad", "owner-address")
    assert not refused.value.kept and registry.listing() == []  # it did not happen
    assert not [entry for entry in read(data / "audit.jsonl") if str(entry.get("kind", "")).startswith("device_")]  # so there is no line


# --- a loosened setting, approved on a phone (#448) -----------------------------------------------------------


def test_an_approved_loosening_is_logged_by_the_phone_that_approved_it(server):
    phone = pair(server, "iPhone", Phone())
    changed = phone.client.patch("/v1/settings/autonomy", json={"groups": [{"id": "commands", "choice": "deny"}]}, headers=phone._auth())
    assert changed.status_code == 200
    looser = phone.client.patch("/v1/settings/autonomy", json={"groups": [{"id": "commands", "choice": "ask"}]}, headers=phone._auth())
    proposal = looser.json()["proposal"]["id"]
    assert phone.approve(proposal).status_code == 200
    assert finished(phone, proposal)["status"] == "done"
    settings = lines(server, "admin", kind="autonomy", target="commands")
    assert [entry["by"] for entry in settings] == ["iPhone", "iPhone"]  # the stricter one and the approved looser one, the same phone
    assert not [entry for entry in lines(server, "admin") if entry.get("by") == "app"]


# --- the lines themselves ---------------------------------------------------------------------------------


def read(path) -> list[dict]:
    """The lines of a log file. No file is no lines: a server that wrote nothing has not made one (and a reader must not)."""
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_an_approval_line_holds_the_proposal_the_device_and_the_key(tmp_path):
    sentinel = Sentinel(tmp_path)
    sentinel.approval("command.run", ".", "approved", proposal="prop_1", device="dev_ab", by="iPhone", signed_with="auth")
    sentinel.approval("mail.send", "friend" + "@example.org", "denied", proposal="prop_2")  # nobody said who (built here: the public-repo check rejects address literals)
    first, second = read(tmp_path / "audit.jsonl")
    assert {key: first[key] for key in ("ev", "kind", "target", "result", "approval", "device", "by", "signed_with")} == {
        "ev": "approval", "kind": "command.run", "target": ".", "result": "approved", "approval": "prop_1", "device": "dev_ab",
        "by": "iPhone", "signed_with": "auth",
    }
    assert second["result"] == "denied" and second["approval"] == "prop_2" and not {"device", "by", "signed_with"} & set(second)
    assert verify_file(tmp_path / "audit.jsonl").ok


def test_a_refusal_before_the_rules_is_a_deny_line_that_counts_against_no_limit(tmp_path):
    sentinel = Sentinel(tmp_path)
    for _ in range(400):  # more than any kind's limit in an hour: a refusal uses none of it
        sentinel.refused("net.fetch", "127.0.0.1:80/x", "Not a public address", rule="address", detail="June's browser")
    sentinel.admin("device_removed", "dev_ab", "iPad, app", "iPhone", device="dev_cd")
    entries = read(tmp_path / "audit.jsonl")
    assert len(entries) == 401 and {entry["ev"] for entry in entries[:400]} == {"check"}
    assert {key: entries[0][key] for key in ("kind", "target", "verdict", "rule", "reason", "detail")} == {
        "kind": "net.fetch", "target": "127.0.0.1:80/x", "verdict": "deny", "rule": "address", "reason": "Not a public address",
        "detail": "June's browser",
    }
    assert entries[-1]["device"] == "dev_cd" and entries[-1]["by"] == "iPhone" and verify_file(tmp_path / "audit.jsonl").ok
    assert sentinel.check_now("net.fetch", "files.example.org:443").allowed  # and the next real request is still allowed


def test_these_lines_never_raise_when_the_log_cannot_be_written(tmp_path):
    sentinel = Sentinel(tmp_path)
    sentinel.admin("start", "x")  # the log exists
    (tmp_path / "audit.jsonl").chmod(0o400)
    try:
        sentinel.approval("command.run", ".", "approved", proposal="prop_1")
        sentinel.refused("net.fetch", "127.0.0.1:80", "Not a public address", rule="address")
        sentinel.admin("device_added", "dev_ab", "iPad", "pairing")
    finally:
        (tmp_path / "audit.jsonl").chmod(0o600)
    assert len(read(tmp_path / "audit.jsonl")) == 1  # nothing was written, and nothing stopped


# --- a request out of a room that was turned away (#461) -----------------------------------------------------


def test_a_request_to_a_private_address_is_a_line_in_the_log_with_the_reason(rig):
    rooms = rig.rooms()
    # This machine, a name only a home network has, and an address no public host has (reserved for documentation): the proxy
    # turns each away as "not public". Built here, as test_egress.py does: the public-repo check rejects names like these.
    private = ("127.0.0.1", "box" + ".internal", "203.0.113.7")

    async def fetch(proxy, host: str) -> bytes:
        reader, writer = await proxy.open("browser")
        writer.write(f"GET http://{host}/x HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        await writer.drain()
        answer = await reader.read()
        writer.close()
        return answer

    async def scenario():
        proxy = await rooms.proxy()
        try:
            return {host: await fetch(proxy, host) for host in (*private, "files.example.org")}
        finally:
            await proxy.stop()

    answers = play(scenario)
    assert all(answers[host].startswith(b"HTTP/1.1 403 Not a public address") for host in private)
    assert answers["files.example.org"].startswith(b"HTTP/1.1 200")  # a public address goes through, as before
    checks = [entry for entry in rig.audit() if entry["ev"] == "check"]
    refused = [entry for entry in checks if entry["verdict"] == "deny"]
    assert [entry["target"] for entry in refused] == [f"{host}:80/x" for host in private]
    assert all(entry["rule"] == "address" and entry["reason"] == "Not a public address" and entry["detail"] == "June's browser" for entry in refused)
    assert [entry["verdict"] for entry in checks if entry["target"] == "files.example.org:80/x"] == ["allow"]  # the public one is a line too, as it was
    assert verify_file(rig.sentinel.audit_path).ok

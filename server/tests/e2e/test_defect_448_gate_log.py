"""Issue 448: the gate's log has no line for an approval or for a new device.

The contract says the log has an `approval` line for each approve and deny (which device, which key) and an `admin` line for
each new device, each device let in and each unpairing, all in the hash chain. Today an approval is only a field on the later
`start` and `result` lines, and a device added with a leaked pairing code leaves no trace in the tamper-evident log.
"""

from __future__ import annotations

import json

from .harness.flows import command_card, known_defect


def lines(server) -> list[dict]:
    return [json.loads(line) for line in (server.data / "audit.jsonl").read_text().splitlines() if line.strip()]


@known_defect(448, "no approval line for an approval or a denial, no admin line for a new device")
def test_the_gates_log_has_a_line_for_each_approval_each_denial_and_each_new_device(make_server, model):
    server = make_server()
    first = server.pair("iPhone")
    approved = command_card(first, model, "touch approved.txt")
    assert first.approve(approved["id"]).status_code == 200
    assert first.finished(approved["id"])["status"] == "done"
    denied = command_card(first, model, "touch denied.txt")
    assert first.deny(denied["id"]).status_code == 200
    second = server.pair("iPad")  # let in by the first phone: a device.add card, approved
    assert second.id

    log = lines(server)
    decided = {entry.get("approval") or entry.get("proposal_id"): entry for entry in log if entry.get("ev") == "approval"}
    assert approved["id"] in decided and denied["id"] in decided, [e.get("ev") for e in log]
    assert first.id in json.dumps(decided[approved["id"]])  # on which device
    admin = [json.dumps(entry) for entry in log if entry.get("ev") == "admin"]
    assert any(second.id in line for line in admin), "the new device is not in the log"
    assert server.sentinel("verify").returncode == 0  # and the chain still holds

"""A data folder made by v0.6.0 starts under this code with nothing lost.

The folder is made by the old release itself: its code is taken out of the tag with ``git archive`` and run on the same
Python and dependencies (0.7.0 changes no dependency), a phone pairs with it and lives a little, and then this checkout
opens the same folder. Skipped where the tag is not in the checkout (``git fetch --tags``).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from helpers import ok
import contract

from .harness.flows import command_card, workspace
from .harness.model import call

REPO = Path(__file__).resolve().parents[3]
TAG = "v0.6.0"


@pytest.fixture(scope="module")
def old_code(tmp_path_factory) -> Path:
    found = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--verify", "--quiet", f"refs/tags/{TAG}^{{commit}}"], capture_output=True)
    if found.returncode != 0:
        pytest.skip(f"the tag {TAG} is not in this checkout (git fetch --tags)")
    folder = tmp_path_factory.mktemp("old-code")
    tree = subprocess.run(["git", "-C", str(REPO), "archive", TAG, "server/src"], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(folder)], input=tree, check=True)
    return folder / "server" / "src"


def groups(device) -> dict:
    return {g["id"]: g["choice"] for g in device.get("/settings/autonomy").json()["groups"]}


def test_a_folder_made_by_0_6_0_opens_under_this_code_and_nothing_is_lost(old_code, make_server, model):
    server = make_server(code=old_code)  # the old release, started on an empty folder
    phone = server.pair("iPhone")  # it signs: its two keys were given at pairing
    assert ok(phone.get("/status"), contract.STATUS)["version"] == "0.6.0"

    model.script(call("remember", about="Ana", kind="person", fact="Ana likes the lake cabin.", said="remember Ana likes the lake cabin"), "Noted.")
    phone.chat("remember that Ana likes the lake cabin")
    assert server.sentinel("deny", "calendar.write").returncode == 0  # the owner's own rule, in the policy file of that time
    policy_then = (server.data / "sentinel.json").read_text()
    never_send_then = phone.get("/settings/privacy").json()["never_send"]
    messages, pages, devices = phone.messages(), phone.get("/wiki/pages").json(), phone.get("/devices").json()
    assert len(messages) == 2 and [p["title"] for p in pages] == ["Ana"]

    server.stop()
    server.code = None  # the same folder and the same port, now under this checkout
    server.start()

    status = ok(phone.get("/status"), contract.STATUS)  # the same token still works
    assert status["version"] != "0.6.0" and status["contract"] == "0.12"
    assert phone.messages() == messages  # the conversation
    assert phone.get("/wiki/pages").json() == pages  # the memory
    assert phone.get("/devices").json() == devices and devices[0]["signs"] is True  # the phone, with its keys
    # A saved list keeps every entry, and meetings join it (#763), with one card on Today that says so. The server keeps
    # the list in the fixed order, as every start and every change does, so the entries are compared, not their order.
    assert sorted(phone.get("/settings/privacy").json()["never_send"]) == sorted([*never_send_then, "meetings"])
    assert [c["title"] for c in phone.get("/today").json()["cards"] if c["tag"] == "Privacy"] == ["Meetings now stay home"]

    assert groups(phone)["calendar"] == "deny"  # the old rule is now the owner's setting for Calendar
    assert (server.data / "autonomy.json").exists()
    assert (server.data / "sentinel.json.before-autonomy").read_text() == policy_then  # and the old file is kept, whole

    card = command_card(phone, model, "touch after-the-upgrade.txt")  # an approval signed with the keys made under 0.6.0
    assert phone.approve(card["id"]).status_code == 200
    assert phone.finished(card["id"])["status"] == "done" and (workspace(server) / "after-the-upgrade.txt").exists()
    verified = server.sentinel("verify")
    assert verified.returncode == 0 and "ok" in verified.stdout  # the log's chain runs unbroken from one release into the next

"""Autonomy (contract 0.10): the groups, GET and PATCH /settings/autonomy, and how the gate follows them.

Stricter changes apply at once; looser ones wait for a ``policy.change`` the phone signs. June can't raise or approve
one herself. The gate's decision for a kind follows its group, under the floors and the taint rule, and the Sentinel's
policy file can only make a group stricter.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from conftest import PAIR_CODE
from helpers import fails
from phone import Phone
from june_server import brain, clock, gate
from june_server.app import create_app
from june_server.autonomy import BY_ID, GROUPS, Autonomy, AutonomyPatch, AutonomyService, GroupChoice, group_of
from june_server.config import ActionSettings
from june_server.sentinel import KINDS, ORDER, Sentinel
from test_browser import browsing, call as tool_call, tool  # noqa: F401 (fixture)
from test_agent_tools import home, use  # noqa: F401 (fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings  # noqa: F401 (fixtures)
from test_signed_approvals import Device, finished, pair

URL = "/v1/settings/autonomy"

# The contract's table (0.10), less what needs a server this one isn't yet. ``jobs`` starts at Just do it here (see the
# pull request): today ``schedule_task`` runs at once.
TABLE = {
    "memory": ("Remember things", ["memory.write", "skill.write"], "allow", None),
    "files": ("Change her own files", ["file.write"], "allow", None),
    "browsing": ("Browse and click", ["net.fetch", "browser.navigate", "browser.click", "research.run"], "allow", None),
    "reminders": ("Reminders", ["reminder.write", "reminders.add", "reminders.done"], "allow", None),
    "mail_filing": ("File and label mail", ["mail.file"], "ask", None),
    "drafts": ("Save drafts to your mail", ["mail.draft"], "allow", None),
    "calendar": ("Calendar", ["calendar.write"], "ask", None),
    "apps": ("Make and change her apps", ["app.write"], "ask", "ask"),  # the contract says no floor; main gave app.write one (making an app asks, always), and a group is never looser than its kinds
    "jobs": ("Plan work for later", ["job.create"], "allow", None),
    "connectors": ("Use connected services", ["mcp.call"], "ask", None),
    "forms": ("Type and submit on sites", ["browser.type", "browser.submit", "browser.download"], "ask", None),
    "commands": ("Run commands", ["command.run"], "ask", "ask"),
    "sending": ("Send as you", ["mail.send", "message.send"], "ask", "ask"),
    "money": ("Spend money", ["purchase", "payment", "browser.checkout"], "ask", "ask"),
    "signins": ("Sign in to sites", ["browser.signin", "secret.read"], "ask", "ask"),
    "trust": ("New connectors, skills and apps", ["mcp.connect", "skill.install", "app.install"], "ask", "ask"),  # the contract names the group "and apps"; app.install is the kind that installs one (it came with 0.11 after the table)
}


@pytest.fixture
def server(settings):
    """A server whose first phone signs: signed only is on from its first pairing."""
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as client:
        yield client


@pytest.fixture
def phone(server) -> Device:
    return pair(server, "iPhone", Phone())


def done(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def patch(device: Device, body: dict):
    return device.client.patch(URL, json=body, headers=device._auth())


def sentinel(server) -> Sentinel:
    return server.app.state.sentinel


def group(device: Device, group_id: str) -> dict:
    return next(item for item in device.get(URL).json()["groups"] if item["id"] == group_id)


def verdict(server, kind: str, **more) -> tuple[str, str]:
    found = sentinel(server).check_now(kind, "x", **more)
    return found.verdict, found.rule


# --- the groups ---------------------------------------------------------------------------------------------


def test_the_groups_are_the_contracts_table():
    assert [item.id for item in GROUPS] == list(TABLE)
    for item in GROUPS:
        label, kinds, start, floor = TABLE[item.id]
        assert (item.label, list(item.kinds), item.start) == (label, kinds, start), item.id
        assert (item.floor if item.floor != "allow" else None) == floor, item.id
    assert {item.id for item in GROUPS if item.stays_home} == {"reminders", "mail_filing", "drafts"}


# Kinds that act and belong to no group, each on purpose. A new kind that acts must be put in a group or named here, so
# a new way for June to act is never silently outside Autonomy.
UNGROUPED = {
    "command.workspace": "a safe line that changes her own workspace (local git); the file's, with command.safe, and stopped by Never for Run commands",
    "job.cancel": "taking back something she scheduled",
    "draft.write": "a draft only the owner can send, kept on her own Today screen",
    "model.background": "a model call June starts herself; limited and paused, never asked about",
    "browser.search": "words in a site's search box; follows Browse and click through its own taint rule",
    "browser.upload": "never: denied",
    "mcp.trusted": "a tool the config trusts; stopped by Never for Use connected services",
    "app.remove": "removing one of her apps: always asks (a floor), and the contract's Make and change her apps group is app.write only",
    "app.suggest": "an app June offers on her own: shown, not kept until the owner approves it; limited and paused",
    "app.change": "an installed app's own tool: asks as its manifest says (contract 0.11), not a setting of June's",
    "app.spend": "an app tool that spends: always asks (a floor), and the money caps apply",
    "job.change": "pause, resume or move a job; jobs.py asks anyway when the job acts",
    "app.link": "an app's notes lead June to a tool: always asks (a floor)",
    "mcp.signin": "starting a connector's sign-in and checking it still lets June in: the service's own address only; limited, paused, and a rule can turn it off for one service",
    "pinned.write": "the owner's profile and instructions: always asks, and belongs to no group (the contract)",
    "push.send": "a notification to the owner's own phone (rate limited): nothing leaves their devices, and putting it in a group would ask about every one",
    "config.write": "never: denied", "sentinel.write": "never: denied", "policy.change": "never: denied", "device.add": "never: denied",
}


def test_every_kind_that_acts_is_in_a_group_or_named_as_left_out():
    acting = {name for name, kind in KINDS.items() if not kind.reads}
    grouped = {kind for item in GROUPS for kind in item.kinds}
    assert acting - grouped == set(UNGROUPED), f"put these in a group in autonomy.py, or name them in UNGROUPED: {sorted(acting - grouped - set(UNGROUPED))}"


def test_every_group_starts_where_its_kinds_do_today():
    for item in GROUPS:
        for kind in item.kinds:
            assert kind in KINDS, kind
            assert KINDS[kind].default == item.start, f"{kind} would change when the settings are first read"
    kinds = [kind for item in GROUPS for kind in item.kinds]
    assert len(kinds) == len(set(kinds))  # a kind is in one group only
    assert group_of("file.write") is BY_ID["files"] and group_of("command.safe") is None


def test_get_lists_the_groups_with_their_labels_floors_and_kinds(phone):
    seen = done(phone.get(URL))
    assert [item["id"] for item in seen["groups"]] == list(TABLE)
    commands = group(phone, "commands")
    assert commands == {"id": "commands", "label": "Run commands", "detail": commands["detail"], "choice": "ask", "floor": "ask", "kinds": ["command.run"]}
    reminders = group(phone, "reminders")
    assert reminders["choice"] == "allow" and reminders["stays_home"] is True and "floor" not in reminders
    assert seen["money"] == {"saved_card": False} and seen["send_mail"] is False and seen["signed_only"] is True


# --- stricter at once, looser by approval ----------------------------------------------------------------------


def test_a_stricter_choice_applies_at_once_and_the_gate_follows(server, phone):
    assert verdict(server, "file.write") == ("allow", "default")
    answer = done(patch(phone, {"groups": [{"id": "files", "choice": "ask"}]}))
    assert "proposal" not in answer
    assert next(item for item in answer["autonomy"]["groups"] if item["id"] == "files")["choice"] == "ask"
    assert verdict(server, "file.write") == ("ask", "setting")
    assert done(patch(phone, {"groups": [{"id": "files", "choice": "deny"}]}))["autonomy"]
    assert verdict(server, "file.write") == ("deny", "setting")


def test_a_looser_choice_is_a_signed_policy_change_that_applies_only_when_approved(server, phone):
    patch(phone, {"groups": [{"id": "connectors", "choice": "deny"}]})
    asked = done(patch(phone, {"groups": [{"id": "connectors", "choice": "ask"}]}))
    proposal = asked["proposal"]
    assert proposal["status"] == "waiting" and proposal["tier"] == "auth"
    assert proposal["intent"]["kind"] == "policy.change" and proposal["intent"]["target"] == "autonomy"
    assert group(phone, "connectors")["choice"] == "deny"  # nothing changed yet
    assert verdict(server, "mcp.call")[0] == "deny"
    fails(phone.approve_unsigned(proposal["id"]), 403, "signature_required")
    assert verdict(server, "mcp.call")[0] == "deny"
    assert done(phone.approve(proposal["id"]))["status"] in ("approved", "done")
    assert finished(phone, proposal["id"])["status"] == "done"
    assert group(phone, "connectors")["choice"] == "ask"
    assert verdict(server, "mcp.call")[0] == "ask"


def test_a_no_leaves_the_setting_as_it_was(server, phone):
    patch(phone, {"groups": [{"id": "forms", "choice": "deny"}]})
    proposal = patch(phone, {"groups": [{"id": "forms", "choice": "ask"}]}).json()["proposal"]
    body = {"decision": "deny", "revision": proposal["revision"]}
    assert phone.post(f"/v1/proposals/{proposal['id']}", body).json()["status"] == "denied"
    assert group(phone, "forms")["choice"] == "deny"


def test_a_mixed_change_applies_the_stricter_part_and_waits_on_the_rest(server, phone):
    patch(phone, {"groups": [{"id": "forms", "choice": "deny"}]})
    answer = done(patch(phone, {"groups": [{"id": "files", "choice": "ask"}, {"id": "forms", "choice": "ask"}]}))
    groups = {item["id"]: item["choice"] for item in answer["autonomy"]["groups"]}
    assert groups["files"] == "ask" and groups["forms"] == "deny"
    details = {item["label"]: item["value"] for item in answer["proposal"]["details"]}
    assert list(details) == ["Type and submit on sites"] and details["Type and submit on sites"] == "Never to Ask me"
    phone.approve(answer["proposal"]["id"])
    finished(phone, answer["proposal"]["id"])
    assert group(phone, "forms")["choice"] == "ask" and group(phone, "files")["choice"] == "ask"


def test_one_change_waits_at_a_time_and_a_later_choice_replaces_an_earlier_wait(server, phone):
    patch(phone, {"groups": [{"id": "forms", "choice": "deny"}, {"id": "connectors", "choice": "deny"}]})
    first = patch(phone, {"groups": [{"id": "forms", "choice": "ask"}]}).json()["proposal"]
    second = patch(phone, {"groups": [{"id": "connectors", "choice": "ask"}]}).json()["proposal"]
    assert second["id"] != first["id"]
    assert phone.proposal(first["id"])["status"] == "expired"  # approving the old one can no longer loosen anything
    assert {item["label"] for item in second["details"]} == {"Type and submit on sites", "Use connected services"}  # and nothing waiting was lost
    again = patch(phone, {"groups": [{"id": "connectors", "choice": "ask"}]}).json()["proposal"]
    assert again["id"] == second["id"]  # the same wait is the same proposal
    # Changing your mind about one ends its wait: it is Never, and stays so whatever the older card says.
    changed = patch(phone, {"groups": [{"id": "forms", "choice": "deny"}]}).json()["proposal"]
    assert {item["label"] for item in changed["details"]} == {"Use connected services"}
    assert phone.proposal(second["id"])["status"] == "expired"


def test_a_choice_past_a_groups_floor_is_422(server, phone):
    for floor_group in ("commands", "sending", "money", "signins", "trust"):
        fails(patch(phone, {"groups": [{"id": floor_group, "choice": "allow"}]}), 422, "invalid_request")
        assert group(phone, floor_group)["choice"] == "ask"
    patch(phone, {"groups": [{"id": "money", "choice": "deny"}]})  # stricter than the floor is fine
    assert group(phone, "money")["choice"] == "deny"
    for body in (
        {"groups": [{"id": "nothing", "choice": "ask"}]},
        {"groups": [{"id": "files", "choice": "maybe"}]},
        {"groups": [{"id": "files", "choice": "ask"}, {"id": "files", "choice": "deny"}]},
    ):
        fails(patch(phone, body), 422, "invalid_request")
    assert group(phone, "files")["choice"] == "allow"  # a refused body changes nothing, even the valid part


def test_a_refused_body_changes_none_of_it(server, phone):
    fails(patch(phone, {"groups": [{"id": "files", "choice": "ask"}, {"id": "commands", "choice": "allow"}]}), 422, "invalid_request")
    assert group(phone, "files")["choice"] == "allow"


# --- June can't ---------------------------------------------------------------------------------------------


def test_june_has_no_way_to_change_these_settings(server, phone):
    june = server.app.state.june
    # No tool the model can call reaches them: every tool's kinds are kinds the groups hold or reading, never a change of rules.
    assert not {"policy.change", "device.add", "config.write", "sentinel.write"} & {kind for kinds in gate.TOOL_KINDS.values() for kind in kinds}
    assert not [tool["function"]["name"] for tool in brain.TOOLS if "autonomy" in tool["function"]["name"] or "setting" in tool["function"]["name"]]
    # And the gate refuses them as kinds, whatever the file or the settings say.
    for kind in ("policy.change", "device.add"):
        assert verdict(server, kind)[0] == "deny"
        sentinel(server).set_verdict(kind, "allow")  # not even the owner's file can make it one June does
        assert verdict(server, kind) == ("deny", "floor")
    # A tool she makes up isn't a tool.
    said = server.portal.call(june._use_tool, {"id": "t1", "function": {"name": "set_autonomy", "arguments": json.dumps({"files": "deny"})}}, "x", None, {})
    assert said[0] == "There's no tool called set_autonomy."


def test_only_a_phone_that_signs_can_loosen_and_a_read_or_mcp_token_cannot_even_ask(server, phone):
    patch(phone, {"groups": [{"id": "forms", "choice": "deny"}]})
    proposal = patch(phone, {"groups": [{"id": "forms", "choice": "ask"}]}).json()["proposal"]
    for scope in ("mcp", "read"):
        other = pair(server, f"{scope} client", scope=scope)
        server.app.state.devices.approve_here(other.id)  # (a new device waits and opens nothing until the owner approves it)
        fails(patch(other, {"groups": [{"id": "forms", "choice": "ask"}]}), 403, "wrong_scope")
        fails(patch(other, {"groups": [{"id": "files", "choice": "deny"}]}), 403, "wrong_scope")
        fails(other.post(f"/v1/proposals/{proposal['id']}", {"decision": "approve", "revision": 1}), 403, "wrong_scope")
    assert group(phone, "forms")["choice"] == "deny" and group(phone, "files")["choice"] == "allow"
    assert phone.proposal(proposal["id"])["status"] == "waiting"


# --- the policy file and the settings ---------------------------------------------------------------------


def test_the_policy_file_can_only_make_a_group_stricter(tmp_path):
    settings = Sentinel(tmp_path)
    settings.autonomy = Autonomy(tmp_path / "autonomy.json")
    settings.autonomy.set({"files": "ask"})
    settings.set_verdict("file.write", "allow")  # looser than the settings: ignored
    assert settings.check_now("file.write", "x").verdict == "ask"
    settings.autonomy.set({"files": "allow"})
    settings.set_verdict("file.write", "ask")  # stricter: holds
    assert settings.check_now("file.write", "x").verdict == "ask"
    settings.add_rule("mcp.call", "docs/*", "allow")  # a rule that loosens a group that is Ask me is ignored
    assert settings.check_now("mcp.call", "docs/a").verdict == "ask"
    settings.add_rule("mcp.call", "bank/*", "deny")  # one that tightens holds
    assert settings.check_now("mcp.call", "bank/a").verdict == "deny"
    # A kind in no group is the file's, as before.
    settings.set_verdict("browser.search", "deny")
    assert settings.check_now("browser.search", "x").verdict == "deny"


def test_what_the_page_shows_is_what_holds_even_with_the_file_stricter(server, phone):
    sentinel(server).set_verdict("file.write", "ask")  # hand-edited, after the settings were made
    assert group(phone, "files")["choice"] == "ask"
    assert verdict(server, "file.write")[0] == "ask"
    # Loosening it is the owner's signed word, and then the file's entry goes so nothing stays behind.
    proposal = patch(phone, {"groups": [{"id": "files", "choice": "allow"}]}).json()["proposal"]
    phone.approve(proposal["id"])
    finished(phone, proposal["id"])
    assert group(phone, "files")["choice"] == "allow" and verdict(server, "file.write")[0] == "allow"
    assert "file.write" not in json.loads((server.app.state.settings.server.data_dir / "sentinel.json").read_text()).get("verdicts", {})


def test_a_policy_file_that_already_exists_is_carried_over_once(tmp_path):
    (tmp_path / "sentinel.json").write_text(json.dumps({
        "profile": "strict",
        "verdicts": {"command.run": "deny", "browser.type": "allow", "browser.search": "deny", "memory.write": "ask"},
        "rules": [{"kind": "mcp.call", "target": "docs/*", "verdict": "allow"}],
        "limits": {"file.write": {"max": 5, "per": 60}},
        "daily_spending_cap": "80", "per_purchase_cap": "30", "just_do_it_cap": "25",
    }))
    first = Sentinel(tmp_path)
    before = {kind: first.peek(kind, "x") for kind in ("command.run", "browser.type", "memory.write", "skill.write", "file.write", "browser.click", "browser.search")}
    first.autonomy = Autonomy.open(tmp_path, first)
    after = {kind: first.peek(kind, "x") for kind in before}
    # Nothing got looser. A group takes the strictest of its kinds, so a kind may only get stricter: browser.type was
    # Just do it, but its group (Forms) also holds submit and download, which ask.
    assert all(ORDER[after[kind]] >= ORDER[before[kind]] for kind in before), (before, after)
    assert after["command.run"] == "deny" and before["browser.type"] == "allow" and after["browser.type"] == "ask"
    left = json.loads((tmp_path / "sentinel.json").read_text())
    assert "verdicts" in left and left["verdicts"] == {"browser.search": "deny"}  # a kind in no group stays the file's
    assert "profile" not in left and "daily_spending_cap" not in left and "just_do_it_cap" not in left
    assert left["rules"] and left["limits"]  # rules and limits stay in the file
    assert json.loads((tmp_path / "sentinel.json.before-autonomy").read_text())["verdicts"]["command.run"] == "deny"
    assert [str(first.caps_if()[name]) for name in ("per_day", "per_purchase", "just_do_it")] == ["80", "30", "25"]
    assert any(entry.get("kind") == "autonomy" for entry in first.tail(50))
    # A second start finds the settings and moves nothing.
    again = Sentinel(tmp_path)
    again.autonomy = Autonomy.open(tmp_path, again)
    assert {kind: again.peek(kind, "x") for kind in before} == after
    assert not (tmp_path / "sentinel.json.before-autonomy").read_text() == (tmp_path / "sentinel.json").read_text()


def test_the_doctor_lists_what_the_file_says_that_the_settings_override(tmp_path):
    store = Autonomy(tmp_path / "autonomy.json")
    store.set({"files": "ask", "memory": "allow"})
    file = Sentinel(tmp_path)
    file.set_verdict("file.write", "allow")
    file.set_verdict("memory.write", "deny")
    file.add_rule("mcp.call", "docs/*", "allow")
    notes = store.notes(file)
    assert any("file.write" in note and "Settings win" in note for note in notes)
    assert any("memory.write" in note and "stricter one holds" in note for note in notes)
    assert any("docs/*" in note and "ignored" in note for note in notes)


def doctor_lines(tmp_path):
    from types import SimpleNamespace

    from june_server.config import ServerSettings, Settings
    from june_server.doctor import Doctor

    return Doctor.autonomy(SimpleNamespace(settings=Settings(server=ServerSettings(data_dir=tmp_path))))


def test_the_doctor_says_what_going_back_to_0_6_0_would_lose_on_a_server_that_kept_the_old_file(tmp_path):
    (tmp_path / "sentinel.json").write_text(json.dumps({"profile": "strict", "daily_spending_cap": "80"}))
    Autonomy.open(tmp_path, Sentinel(tmp_path))  # the first start moves the policy settings and keeps a copy
    assert (tmp_path / "sentinel.json.before-autonomy").is_file()
    rollback = [line for line in doctor_lines(tmp_path) if line.what == "Rollback"]
    assert len(rollback) == 1 and rollback[0].state == "ok"
    for words in ("0.6.0", "autonomy.json", "sentinel.json.before-autonomy", "not carried back", "deploy.md"):
        assert words in rollback[0].text, words


def test_the_doctor_has_no_rollback_line_on_a_server_that_never_moved_anything(tmp_path):
    (tmp_path / "sentinel.json").write_text(json.dumps({"rules": [{"kind": "mcp.call", "target": "docs/*", "verdict": "allow"}]}))
    assert not [line for line in doctor_lines(tmp_path) if line.what == "Rollback"]
    assert not [line for line in doctor_lines(tmp_path / "nothing-here") if line.what == "Rollback"]


def test_the_rollback_line_stays_when_the_policy_file_is_gone(tmp_path):
    (tmp_path / "sentinel.json.before-autonomy").write_text("{}")
    assert [line.what for line in doctor_lines(tmp_path)] == ["Rollback"]


# --- the taint rule ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["browser.type", "browser.submit", "browser.download", "mcp.call", "file.write", "memory.write", "skill.write", "calendar.write"])
def test_just_do_it_still_asks_after_outside_text_for_what_could_carry_something_out(tmp_path, kind):
    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    door.autonomy.set({group_of(kind).id: "allow"})
    assert door.check_now(kind, "x").verdict == "allow"
    again = door.check_now(kind, "x", tainted=True)
    assert (again.verdict, again.rule) == ("ask", "taint")


def test_a_group_that_is_never_stays_never_after_outside_text_and_before(tmp_path):
    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    door.autonomy.set({"connectors": "deny"})
    assert door.check_now("mcp.call", "x").verdict == door.check_now("mcp.call", "x", tainted=True).verdict == "deny"
    assert door.check_now("mcp.trusted", "x").verdict == "deny"  # and a tool the config trusts is a connector too
    door.autonomy.set({"connectors": "ask"})
    assert door.check_now("mcp.trusted", "x").verdict == "allow"  # Ask me for the group doesn't change what the config trusted


def test_the_floors_hold_whatever_the_settings_file_says(tmp_path):
    (tmp_path / "autonomy.json").write_text(json.dumps({"groups": {"money": "allow", "sending": "allow", "commands": "allow"}}))
    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    door.autonomy.set(send_mail=True)  # sending is its own switch: with it on, the floor is Ask me
    assert [door.check_now(kind, "x").verdict for kind in ("purchase", "mail.send", "command.run")] == ["ask", "ask", "ask"]
    assert door.autonomy.choice("money") == "ask"


def test_a_settings_file_that_cannot_be_read_does_not_let_more_through(tmp_path):
    (tmp_path / "autonomy.json").write_text("{ not json")
    store = Autonomy(tmp_path / "autonomy.json")
    assert store.problem and store.choice("files") == "ask" and store.choice("money") == "ask"
    with pytest.raises(Exception):
        store.set({"files": "allow"})  # and nothing is written over it


# --- money --------------------------------------------------------------------------------------------------


def test_the_config_caps_are_the_start_and_settings_move_them(settings):
    settings = dataclasses.replace(settings, actions=ActionSettings(daily_spending_cap="100", per_purchase_cap="40"))
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as server:
        phone = pair(server, "iPhone", Phone())
        money = done(phone.get(URL))["money"]
        assert money["per_day"] == {"amount": "100", "currency": "USD"} and money["per_purchase"] == {"amount": "40", "currency": "USD"}
        lower = done(patch(phone, {"money": {"per_day": {"amount": "60", "currency": "USD"}}}))
        assert lower["autonomy"]["money"]["per_day"]["amount"] == "60" and "proposal" not in lower
        assert sentinel(server).summary()["daily_spending_cap"] == "60"
        higher = done(patch(phone, {"money": {"per_purchase": {"amount": "90.50", "currency": "USD"}}}))
        assert higher["autonomy"]["money"]["per_purchase"]["amount"] == "40"  # not yet
        phone.approve(higher["proposal"]["id"])
        finished(phone, higher["proposal"]["id"])
        assert phone.get(URL).json()["money"]["per_purchase"]["amount"] == "90.5"
        # Clearing the setting goes back to the config's cap, which is looser than 60: it waits too.
        cleared = done(patch(phone, {"money": {"per_day": None}}))
        assert cleared["autonomy"]["money"]["per_day"]["amount"] == "60" and cleared["proposal"]["status"] == "waiting"
        fails(patch(phone, {"money": {"per_day": {"amount": "50", "currency": "EUR"}}}), 422, "invalid_request")
        fails(patch(phone, {"money": {"per_day": {"amount": "-5", "currency": "USD"}}}), 422, "invalid_request")
        fails(patch(phone, {"money": {"per_day": {"amount": "lots", "currency": "USD"}}}), 422, "invalid_request")


def test_the_caps_stop_an_approval_that_would_go_past_them_over_http(server, phone):
    seen = phone.proposal("prop_latte")
    assert seen["cost"]["amount"] == "6.75"
    patch(phone, {"money": {"per_purchase": {"amount": "5", "currency": "USD"}}})
    stopped = fails(phone.approve("prop_latte"), 403, "over_limit")
    assert "5" in stopped["error"]["message"]
    assert phone.proposal("prop_latte")["status"] == "waiting"  # refused, not decided
    patch(phone, {"money": {"per_purchase": {"amount": "5", "currency": "USD"}, "per_day": {"amount": "6", "currency": "USD"}}})
    fails(phone.approve("prop_latte"), 403, "over_limit")


def test_a_cap_in_the_policy_file_still_stops_an_approval_and_only_ever_lowers(server, phone):
    (server.app.state.settings.server.data_dir / "sentinel.json").write_text(json.dumps({"per_purchase_cap": "5"}))
    fails(phone.approve("prop_latte"), 403, "over_limit")
    assert phone.get(URL).json()["money"]["per_purchase"]["amount"] == "5"
    higher = patch(phone, {"money": {"per_purchase": {"amount": "100", "currency": "USD"}}}).json()
    assert higher["autonomy"]["money"]["per_purchase"]["amount"] == "5"  # the file's lower cap still holds


def test_a_money_grant_is_refused_without_a_just_do_it_limit_and_fits_under_one(server, phone):
    until = (clock.now() + dt.timedelta(days=2)).replace(microsecond=0).isoformat()
    fails(phone.approve("prop_latte", grant="until", grant_until=until, grant_cap="20.00"), 422, "invalid_request")
    assert not server.app.state.june.grants.active()
    answer = done(patch(phone, {"money": {"just_do_it": {"amount": "30", "currency": "USD"}}}))
    assert answer["proposal"]["status"] == "waiting"  # a limit that lets grants spend is looser
    phone.approve(answer["proposal"]["id"])
    finished(phone, answer["proposal"]["id"])
    assert phone.get(URL).json()["money"]["just_do_it"]["amount"] == "30"
    done(phone.approve("prop_latte", grant="until", grant_until=until, grant_cap="20.00"))
    assert [grant.kind for grant in server.app.state.june.grants.active()] == ["purchase"]
    # Lowering it, or clearing it, applies at once.
    lowered = done(patch(phone, {"money": {"just_do_it": {"amount": "10", "currency": "USD"}}}))
    assert lowered["autonomy"]["money"]["just_do_it"]["amount"] == "10" and "proposal" not in lowered
    cleared = done(patch(phone, {"money": {"just_do_it": None}}))
    assert "just_do_it" not in cleared["autonomy"]["money"] and "proposal" not in cleared


def test_spending_is_never_just_do_it_as_a_group(server, phone):
    fails(patch(phone, {"groups": [{"id": "money", "choice": "allow"}]}), 422, "invalid_request")
    for kind in ("purchase", "payment", "browser.checkout"):
        assert sentinel(server).check_now(kind, "x").verdict == "ask"


def test_the_saved_card_is_not_something_to_turn_on_yet(phone):
    fails(patch(phone, {"money": {"saved_card": True}}), 422, "invalid_request")
    assert done(patch(phone, {"money": {"saved_card": False}}))["autonomy"]["money"]["saved_card"] is False


# --- signed only --------------------------------------------------------------------------------------------


def test_signed_only_needs_a_device_that_signs_to_turn_on_and_a_policy_change_to_turn_off(settings, tmp_path):
    # A setup whose only phone has no keys can't turn it on: it would lock itself out.
    keyless = dataclasses.replace(settings, server=dataclasses.replace(settings.server, data_dir=tmp_path / "keyless"))
    with TestClient(create_app(keyless), client=("127.0.0.1", 50000)) as server:
        old = pair(server, "Old phone")
        fails(patch(old, {"signed_only": True}), 409, "conflict")
        assert old.get(URL).json()["signed_only"] is False
    # On the server whose phone signs it is already on; turning it off is a signed proposal.
    signing = dataclasses.replace(settings, server=dataclasses.replace(settings.server, data_dir=tmp_path / "signing"))
    with TestClient(create_app(signing), client=("127.0.0.1", 50000)) as server:
        phone = pair(server, "iPhone", Phone())
        assert phone.get(URL).json()["signed_only"] is True
        answer = done(patch(phone, {"signed_only": False}))
        assert answer["autonomy"]["signed_only"] is True and answer["proposal"]["tier"] == "auth"
        phone.approve(answer["proposal"]["id"])
        finished(phone, answer["proposal"]["id"])
        assert phone.get(URL).json()["signed_only"] is False
        # And back on, at once: it only makes approvals stricter.
        on = done(patch(phone, {"signed_only": True}))
        assert on["autonomy"]["signed_only"] is True and "proposal" not in on


def test_a_tool_the_model_calls_follows_its_groups_choice(home):
    """End to end, through the server's own tool loop: Reminders and Plan work for later are separate groups."""
    state = home.app.state.june
    autonomy = state.gate.sentinel.autonomy
    assert gate.agent_kind("remind_me", {"text": "x"})[0] == "reminder.write" and gate.agent_kind("schedule_task", {"title": "x"})[0] == "job.create"
    assert use(home, state, "remind_me", text="Call Dana", when="in 2 hours").startswith("Set for")
    autonomy.set({"reminders": "deny"})
    assert use(home, state, "remind_me", text="Call Sam", when="in 3 hours").startswith("That didn't happen")
    autonomy.set({"reminders": "ask"})
    assert "needs their OK first" in use(home, state, "remind_me", text="Call Pat", when="in 4 hours")
    assert use(home, state, "schedule_task", title="Check the disk", instructions="Look at free space.", when="in 1 hour").startswith("Scheduled")
    autonomy.set({"jobs": "deny"})
    assert use(home, state, "schedule_task", title="Check again", instructions="Look at free space.", when="in 2 hours").startswith("That didn't happen")
    assert len(state.schedule.items) == 2  # the first reminder and the first task; nothing was made after the choices changed


def test_money_amounts_use_plain_decimal_strings():
    from june_server.autonomy import plain

    assert [plain(Decimal(text)) for text in ("100", "100.00", "6.75", "0", "1E+2", "0.50")] == ["100", "100", "6.75", "0", "100", "0.5"]


def test_the_command_line_says_when_the_settings_override_a_verdict(tmp_path, capsys):
    from june_server import sentinel as terminal

    (tmp_path / "autonomy.json").write_text(json.dumps({"groups": {"files": "ask"}}))
    config = tmp_path / "june.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path}"\n')
    assert terminal.main(["--config", str(config), "allow", "file.write"]) == 0
    printed = capsys.readouterr().out
    assert "Change her own files is Ask me in Settings" in printed and "changes nothing" in printed
    assert terminal.main(["--config", str(config), "allow", "browser.search"]) == 0
    assert "Note:" not in capsys.readouterr().out  # a kind in no group is the file's


# --- what the pull request's review found ------------------------------------------------------------------


def test_a_room_request_follows_browse_and_click_and_asks_nobody_after_outside_text(tmp_path):
    import asyncio

    from june_server.rooms import Activity, GatePolicy

    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    policy = GatePolicy(gate.Gate(door))

    def ask(who="browser"):
        return asyncio.run(policy("cdn.example", 443, "CONNECT", None, who=who))[0].value

    door.autonomy.set({"browsing": "ask"})
    assert ask() == "allow"  # the step that opened the page was asked about; the proxy has nobody to ask for each request it makes
    door.autonomy.set({"browsing": "deny"})
    assert ask() == "deny"
    door.autonomy.set({"browsing": "ask"})
    policy.begin(Activity("browser", "a page", {"tainted": "page"}, set(), escalates=True))
    assert ask() == "deny"  # a new host after outside text is still refused


def test_forms_set_to_just_do_it_type_without_a_card_until_the_turn_has_read_a_page(browsing):
    client, june, fake = browsing
    june.gate.sentinel.autonomy.set({"forms": "allow"})
    result, line, _, proposal = tool(client, june, "browser_type", ref="e4", text="hello")
    assert proposal is None and fake.typed == [("e4", "hello", False)]  # Just do it: no card
    june.gate.sentinel.autonomy.set({"forms": "ask"})
    _, _, _, proposal = tool(client, june, "browser_type", ref="e4", text="hello again")
    assert proposal is not None and fake.typed == [("e4", "hello", False)]  # Ask me: a card, as before


def test_the_server_makes_its_one_autonomy_service_when_it_starts_and_no_request_makes_one(server, phone, monkeypatch):
    """Two first requests at the same moment must not each make a service: each would hold a waiting request of its own, and a
    later stricter choice would end only one of them."""
    made: list[object] = []
    real = AutonomyService.__init__

    def counting(self, *args, **more):
        made.append(self)
        real(self, *args, **more)

    monkeypatch.setattr(AutonomyService, "__init__", counting)
    assert phone.get(URL).status_code == 200
    done(patch(phone, {"groups": [{"id": "files", "choice": "ask"}]}))
    assert patch(phone, {"groups": [{"id": "files", "choice": "allow"}]}).json()["proposal"]["title"]
    assert made == []
    assert isinstance(server.app.state.autonomy_service, AutonomyService)


def test_an_approval_that_is_applying_cannot_overwrite_a_choice_made_since(server, phone):
    patch(phone, {"groups": [{"id": "forms", "choice": "deny"}]})
    proposal = patch(phone, {"groups": [{"id": "forms", "choice": "ask"}]}).json()["proposal"]
    service = server.app.state.autonomy_service
    live = service._pending[1]
    server.app.state.june.proposals.get(proposal["id"]).status = "approved"  # approved a moment ago, not applied yet
    patch(phone, {"groups": [{"id": "forms", "choice": "deny"}]})  # a stricter choice arrives in between
    assert "group:forms" not in live  # the approval on its way no longer holds it
    assert service._approved(proposal["id"], live)[0] is True
    assert group(phone, "forms")["choice"] == "deny"


def test_clearing_a_limit_the_policy_file_supplies_applies_at_once(server, phone):
    (server.app.state.settings.server.data_dir / "sentinel.json").write_text(json.dumps({"just_do_it_cap": "25"}))
    assert phone.get(URL).json()["money"]["just_do_it"]["amount"] == "25"
    cleared = done(patch(phone, {"money": {"just_do_it": None}}))
    assert "just_do_it" not in cleared["autonomy"]["money"] and "proposal" not in cleared
    assert "just_do_it_cap" not in json.loads((server.app.state.settings.server.data_dir / "sentinel.json").read_text())


def test_asking_for_what_shows_makes_the_whole_group_so_when_the_file_tightens_one_kind(server, phone):
    patch(phone, {"groups": [{"id": "forms", "choice": "deny"}]})
    proposal = patch(phone, {"groups": [{"id": "forms", "choice": "allow"}]}).json()["proposal"]
    phone.approve(proposal["id"])
    finished(phone, proposal["id"])
    (server.app.state.settings.server.data_dir / "sentinel.json").write_text(json.dumps({"verdicts": {"browser.type": "ask"}}))
    assert group(phone, "forms")["choice"] == "ask"  # one kind is stricter, so that is what shows
    assert verdict(server, "browser.submit")[0] == "allow"  # while the others are still Just do it
    answer = done(patch(phone, {"groups": [{"id": "forms", "choice": "ask"}]}))
    assert "proposal" not in answer
    assert [verdict(server, kind)[0] for kind in ("browser.type", "browser.submit", "browser.download")] == ["ask", "ask", "ask"]


def test_what_a_policy_file_said_about_job_create_still_holds_for_reminders(tmp_path):
    only_file = Sentinel(tmp_path)
    only_file.autonomy = Autonomy(tmp_path / "autonomy.json")
    only_file.set_verdict("job.create", "deny")  # written by hand after the settings: reminders used to be job.create
    assert only_file.check_now("reminder.write", "x").verdict == "deny"
    folder = tmp_path / "old"
    folder.mkdir()
    (folder / "sentinel.json").write_text(json.dumps({"verdicts": {"job.create": "deny"}}))
    older = Sentinel(folder)
    older.autonomy = Autonomy.open(folder, older)  # carried over: both groups take it, and the file lets go of it
    assert older.autonomy.choice("reminders") == older.autonomy.choice("jobs") == "deny"
    assert older.check_now("reminder.write", "x").verdict == "deny"


def test_an_amount_with_a_huge_exponent_or_too_many_places_is_refused_before_anything_is_written_out(phone):
    for amount in ("1e999999999", "1E+400", "100.1234567", "99999999999999"):
        fails(patch(phone, {"money": {"per_day": {"amount": amount, "currency": "USD"}}}), 422, "invalid_request")
    set_one = done(patch(phone, {"money": {"per_day": {"amount": "1000000.25", "currency": "USD"}}}))  # a cap where there was none: stricter
    assert set_one["autonomy"]["money"]["per_day"]["amount"] == "1000000.25" and "proposal" not in set_one


def test_a_long_cap_from_an_old_policy_file_survives_the_carry_over_and_a_restart(tmp_path):
    (tmp_path / "sentinel.json").write_text(json.dumps({"daily_spending_cap": "80.1234567891", "verdicts": {"file.write": "ask"}}))
    first = Sentinel(tmp_path)
    first.autonomy = Autonomy.open(tmp_path, first)
    again = Sentinel(tmp_path)
    again.autonomy = Autonomy.open(tmp_path, again)  # read back from autonomy.json
    assert not again.autonomy.problem and str(again.caps_if()["per_day"]) == "80.1234567891"
    assert again.autonomy.choice("files") == "ask"  # and nothing else was dropped with it


def test_an_explicit_rule_that_asks_is_not_taken_for_the_groups_ask_me(tmp_path):
    import asyncio

    from june_server.rooms import Activity, GatePolicy

    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    door.autonomy.set({"browsing": "ask"})
    door.add_rule("net.fetch", "*bank.example*", "ask")
    policy = GatePolicy(gate.Gate(door))

    def ask(host):
        return asyncio.run(policy(host, 443, "CONNECT", None, who="browser"))[0].value

    assert ask("cdn.example") == "allow"  # the group's Ask me: the page was asked about
    assert ask("login.bank.example") == "deny"  # a rule of the owner's about this address asks, and nobody can answer here


def test_never_for_new_connectors_skills_and_apps_refuses_an_app_install_and_ask_still_asks(tmp_path):
    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    assert door.check_now("app.install", "notes").verdict == "ask"
    door.autonomy.set({"trust": "deny"})
    stopped = door.check_now("app.install", "notes")
    assert (stopped.verdict, stopped.rule) == ("deny", "setting")


def test_never_for_run_commands_stops_the_read_only_ones_too(tmp_path):
    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    assert door.check_now("command.safe", "ls").verdict == "allow"  # the default: a read-only line runs
    door.autonomy.set({"commands": "deny"})
    for kind in ("command.safe", "command.workspace", "command.run"):
        stopped = door.check_now(kind, "ls")
        assert (stopped.verdict, stopped.rule) == ("deny", "setting"), kind
    door.autonomy.set({"commands": "ask"})
    assert door.check_now("command.safe", "ls").verdict == "allow"  # Ask me asks for what writes, as before
    assert door.check_now("command.run", "touch a").verdict == "ask"


def test_never_for_run_commands_stops_a_local_git_line_and_each_caller_of_a_command(tmp_path):
    """The reviewer's two extra cases for Never: a read-only local git line and one that changes the workspace, asked by
    the owner's own chat, by a job on its schedule, by an app, and after outside text."""
    door = Sentinel(tmp_path)
    door.autonomy = Autonomy(tmp_path / "autonomy.json")
    door.autonomy.set({"commands": "deny"})
    for kind, line in (("command.safe", "git status"), ("command.workspace", "git commit -m tidy")):
        for caller in ({}, {"trigger": "schedule", "source": "job_a"}, {"trigger": "app", "source": "app_a"}, {"tainted": True}):
            stopped = door.check_now(kind, line, **caller)
            assert (stopped.verdict, stopped.rule) == ("deny", "setting"), (kind, caller)
    door.autonomy.set({"commands": "ask"})
    assert door.check_now("command.safe", "git status").verdict == "allow"  # not Never: a read of the workspace runs, as before

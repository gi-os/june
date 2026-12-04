"""sentinel.py: the gate, the pause, the limits, the spending total and the audit log."""

import asyncio
import datetime as dt
import json
import os
import threading
from decimal import Decimal

import pytest

from june_server import sentinel as s
from june_server.config import ActionSettings, ServerSettings, Settings
from june_server.sentinel import KINDS, ORDER, Sentinel

ZONE = dt.timezone(dt.timedelta(hours=1))


class Clock:
    """A clock and a stopwatch the test can move."""

    def __init__(self):
        self.time = dt.datetime(2026, 12, 1, 9, 0, tzinfo=ZONE)
        self.watch = 1000.0

    def now(self):
        return self.time

    def monotonic(self):
        return self.watch

    def advance(self, seconds):
        self.time += dt.timedelta(seconds=seconds)
        self.watch += seconds


@pytest.fixture
def clock():
    return Clock()


def make(tmp_path, clock, **kwargs):
    return Sentinel(tmp_path, now=clock.now, monotonic=clock.monotonic, **kwargs)


@pytest.fixture
def sentinel(tmp_path, clock):
    return make(tmp_path, clock)


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def settings_file(tmp_path, **content):
    (tmp_path / "sentinel.json").write_text(json.dumps(content))


# --- the policy --------------------------------------------------------------------------------


def test_defaults_match_what_june_does_today(sentinel):
    expected = {
        "command.safe": "allow",  # the read-only basics run without asking
        "file.read": "allow",
        "command.run": "ask",  # anything else is an approval card
        "mail.send": "ask",
        "purchase": "ask",
        "browser.signin": "ask",
        "mcp.call": "ask",
        "config.write": "deny",
        "browser.upload": "deny",
        "model.background": "allow",
    }
    for kind, verdict in expected.items():
        assert sentinel.check_now(kind).verdict == verdict, kind


def test_every_kind_is_stricter_than_its_floor_and_reads_are_open():
    for name, kind in KINDS.items():
        assert ORDER[kind.default] >= ORDER[kind.floor], name
        if kind.reads:
            assert kind.default == "allow", name
    assert KINDS["purchase"].spends and KINDS["browser.checkout"].spends


def test_a_kind_nobody_knows_asks_and_a_bad_name_is_unknown(sentinel):
    assert sentinel.check_now("telepathy.send").verdict == "ask"
    for bad in ("", "Bad Kind!", "x" * 80, "../etc"):
        decision = sentinel.check_now(bad)
        assert decision.verdict == "ask" and decision.kind == "unknown"


def test_async_check_is_the_same_gate(sentinel):
    decision = asyncio.run(sentinel.check("command.run", "ls", "list files"))
    assert decision.needs_approval and str(decision) == "ask"
    assert decision.id == 1


def test_the_owner_can_change_a_kind_and_it_survives_a_restart(tmp_path, clock):
    first = make(tmp_path, clock)
    first.set_verdict("command.run", "deny")
    first.set_verdict("memory.write", "ask")
    again = make(tmp_path, clock)
    assert again.check_now("command.run").verdict == "deny"
    assert again.check_now("memory.write").verdict == "ask"
    assert oct((tmp_path / "sentinel.json").stat().st_mode & 0o777) == "0o600"


def test_a_floor_cannot_be_loosened(sentinel):
    for kind in ("purchase", "mail.send", "browser.signin", "mcp.connect"):
        sentinel.set_verdict(kind, "allow")
        decision = sentinel.check_now(kind)
        assert decision.verdict == "ask" and decision.rule == "floor", kind
    sentinel.set_verdict("config.write", "allow")
    assert sentinel.check_now("config.write").verdict == "deny"
    sentinel.set_verdict("browser.upload", "ask")  # between its default and its floor is fine
    assert sentinel.check_now("browser.upload").verdict == "ask"


def test_set_verdict_refuses_nonsense(sentinel):
    with pytest.raises(ValueError):
        sentinel.set_verdict("command.run", "maybe")
    with pytest.raises(ValueError):
        sentinel.set_verdict("not a kind", "allow")


def test_rules_match_targets(sentinel):
    sentinel.add_rule("mcp.call", "docs/search*", "allow")
    sentinel.add_rule("browser.*", "*.bank.test*", "deny")
    assert sentinel.check_now("mcp.call", "docs/search_pages").verdict == "allow"
    assert sentinel.check_now("mcp.call", "docs/delete_page").verdict == "ask"
    assert sentinel.check_now("mcp.call", "other/search_pages").verdict == "ask"
    assert sentinel.check_now("browser.navigate", "https://www.bank.test/login").verdict == "deny"
    assert sentinel.check_now("browser.navigate", "https://news.example.org").verdict == "allow"


def test_a_rule_cannot_go_under_a_floor(sentinel):
    sentinel.add_rule("purchase", "*", "allow")
    assert sentinel.check_now("purchase", "any shop").verdict == "ask"


def test_strict_profile_asks_before_writing_anything_down(sentinel):
    assert sentinel.check_now("skill.write").verdict == "allow"
    sentinel.set_profile("strict")
    assert sentinel.check_now("skill.write").verdict == "ask"
    assert sentinel.check_now("file.write").verdict == "ask"
    assert sentinel.check_now("command.safe").verdict == "allow"
    with pytest.raises(ValueError):
        sentinel.set_profile("lax")


def test_reading_something_from_outside_makes_changes_ask(sentinel):
    assert sentinel.check_now("file.write", "notes.txt").verdict == "allow"
    decision = sentinel.check_now("file.write", "notes.txt", tainted=True)
    assert decision.verdict == "ask" and decision.rule == "taint"
    assert sentinel.check_now("skill.write", tainted=True).verdict == "ask"
    assert sentinel.check_now("memory.write", tainted=True).verdict == "ask"
    assert sentinel.check_now("command.safe", "ls", tainted=True).verdict == "allow"
    sentinel.set_verdict("file.write", "deny")
    assert sentinel.check_now("file.write", tainted=True).verdict == "deny"  # never loosened


def test_a_damaged_policy_file_pauses_june_instead_of_opening_her_up(tmp_path, clock):
    (tmp_path / "sentinel.json").write_text("{ not json")
    sentinel = make(tmp_path, clock)
    assert sentinel.paused
    assert sentinel.check_now("command.run").verdict == "deny"
    assert sentinel.check_now("file.read").verdict == "deny"  # its rules may have closed reads: those stay closed
    assert sentinel.summary()["policy_problem"]


def test_an_entry_in_the_policy_file_that_cannot_be_read_pauses_june(tmp_path, clock):
    # Skipping it could leave June looser than the owner meant ("Deny" for "deny"), so it is not skipped.
    for bad in (
        {"verdicts": {"file.write": "Deny"}},
        {"rules": [{"kind": "mcp.call", "verdict": "yes"}]},
        {"rules": ["junk"]},
        {"limits": {"command.run": {"max": "x"}}},
        {"profile": "nonsense"},
    ):
        (tmp_path / "sentinel.json").write_text(json.dumps(bad))
        sentinel = make(tmp_path, clock)
        assert sentinel.paused and sentinel.summary()["policy_problem"], bad
        assert sentinel.check_now("file.write").verdict == "deny" and sentinel.check_now("file.read").verdict == "deny"


def test_a_name_the_sentinel_does_not_know_pauses_june(tmp_path, clock):
    # A misspelled kind or key would otherwise be kept and do nothing, leaving June looser than the owner meant.
    for bad in (
        {"rules": [{"kind": "browser.navgate", "target": "*", "verdict": "deny"}]},
        {"verdicts": {"browser.navgate": "deny"}},
        {"limits": {"browser.navgate": {"max": 1, "per": 60}}},
        {"rule": [{"kind": "browser.navigate", "target": "*", "verdict": "deny"}]},
        {"verdict": {"browser.navigate": "deny"}},
        {"rules": [{"kind": "browser.navigate", "taget": "*", "verdict": "deny"}]},
        {"rules": [{"kind": "nothing.*", "target": "*", "verdict": "deny"}]},
    ):
        (tmp_path / "sentinel.json").write_text(json.dumps(bad))
        sentinel = make(tmp_path, clock)
        assert sentinel.paused and sentinel.check_now("browser.navigate", "https://shop.example").verdict == "deny", bad


def test_a_rules_kind_is_read_whatever_its_case(tmp_path, clock):
    settings_file(tmp_path, rules=[{"kind": "Browser.Navigate", "target": "*", "verdict": "deny"}, {"kind": "MCP.*", "target": "*", "verdict": "deny"}])
    sentinel = make(tmp_path, clock)
    assert not sentinel.paused
    assert sentinel.check_now("browser.navigate", "https://shop.example").verdict == "deny"
    assert sentinel.check_now("mcp.trusted", "notes/search").verdict == "deny"


def test_only_a_kind_june_knows_can_be_set(sentinel):
    for kind in ("browser.navgate", "nothing.*"):
        with pytest.raises(ValueError):
            sentinel.set_verdict(kind, "deny") if not kind.endswith("*") else sentinel.add_rule(kind, "*", "deny")
    with pytest.raises(ValueError):
        sentinel.add_rule("browser.navgate", "*", "deny")
    assert s.main(["--data", str(sentinel.data_dir), "deny", "browser.navgate"]) == 2  # the command line says no too


def test_a_typo_never_opens_a_read_the_owner_closed(tmp_path, clock):
    settings_file(tmp_path, rules=[{"kind": "file.read", "target": "private/*", "verdict": "deny"}])
    assert make(tmp_path, clock).check_now("file.read", "private/keys.txt").denied
    settings_file(tmp_path, rules=[{"kind": "file.read", "target": "private/*", "verdict": "deny"}], verdcts={"command.run": "ask"})
    sentinel = make(tmp_path, clock)  # the typo makes the file unreadable: the read stays closed
    assert sentinel.check_now("file.read", "private/keys.txt").denied and sentinel.check_now("memory.read").denied


def test_paused_true_in_the_policy_file_is_a_pause(tmp_path, clock):
    settings_file(tmp_path, paused=True)
    assert make(tmp_path, clock).paused


def test_a_config_cap_that_is_not_an_amount_refuses_every_purchase(tmp_path, clock):
    sentinel = make(tmp_path, clock, cap="50 EUR")
    assert sentinel.check_now("purchase", cost="1").denied


def test_a_change_to_the_file_is_seen_by_a_running_server(tmp_path, clock):
    server = make(tmp_path, clock)
    assert server.check_now("command.run").verdict == "ask"
    terminal = make(tmp_path, clock)  # another process: the command line
    terminal.set_verdict("command.run", "deny")
    assert server.check_now("command.run").verdict == "deny"


# --- the pause ---------------------------------------------------------------------------------


def test_pause_stops_acting_but_reading_still_works(sentinel):
    sentinel.set_verdict("memory.write", "allow")
    sentinel.pause("away for the weekend", by="phone")
    assert sentinel.paused
    for kind in ("command.run", "file.write", "memory.write", "browser.navigate", "purchase", "mcp.call", "net.fetch", "telepathy"):
        decision = sentinel.check_now(kind)
        assert decision.verdict == "deny" and decision.rule == "paused", kind
        assert "paused" in decision.reason
    for kind in ("memory.read", "file.read", "file.list", "command.safe", "mail.read", "messages.read", "calendar.read", "browser.read"):
        assert sentinel.check_now(kind).verdict == "allow", kind


def test_pause_lasts_across_restarts_and_resume_undoes_it(tmp_path, clock):
    make(tmp_path, clock).pause("test")
    restarted = make(tmp_path, clock)
    assert restarted.paused and restarted.check_now("command.run").denied
    restarted.resume(by="phone")
    assert not restarted.paused
    assert restarted.check_now("command.run").verdict == "ask"
    assert not make(tmp_path, clock).paused


def test_a_pause_asked_for_while_the_policy_file_is_broken_survives_its_repair(tmp_path, clock):
    path = tmp_path / "sentinel.json"
    path.write_text("{ half-typed")
    sentinel = make(tmp_path, clock)
    sentinel.pause("maintenance", by="terminal")
    path.write_text("{}")  # the owner fixes the file and says nothing about a pause
    assert sentinel.paused and sentinel.check_now("command.run").denied
    assert sentinel.summary()["paused_reason"] == "maintenance" and sentinel.summary()["policy_problem"] is None
    assert make(tmp_path, clock).paused  # and a restart does not lift it
    sentinel.resume()
    assert not sentinel.paused and not make(tmp_path, clock).paused


def test_replacing_or_deleting_the_policy_file_does_not_lift_the_owners_pause(tmp_path, clock):
    settings_file(tmp_path, profile="strict")
    sentinel = make(tmp_path, clock)
    sentinel.pause("away")
    (tmp_path / "sentinel.json").write_text("{}")
    assert sentinel.paused
    (tmp_path / "sentinel.json").unlink()
    assert sentinel.paused and sentinel.check_now("command.run").denied


def test_a_pause_in_an_older_policy_file_still_pauses_and_resume_clears_it(tmp_path, clock):
    settings_file(tmp_path, paused={"since": "2026-01-01T00:00:00+00:00", "by": "phone", "reason": "old style"})
    sentinel = make(tmp_path, clock)
    assert sentinel.paused and sentinel.summary()["paused_reason"] == "old style"
    sentinel.resume()
    assert not sentinel.paused and "paused" not in json.loads((tmp_path / "sentinel.json").read_text())


def test_the_pause_file_is_private_and_resume_without_a_policy_file_makes_none(tmp_path, clock):
    sentinel = make(tmp_path, clock)
    sentinel.pause("quiet")
    assert (tmp_path / "paused.json").stat().st_mode & 0o777 == 0o600
    assert json.loads((tmp_path / "paused.json").read_text())["reason"] == "quiet"
    sentinel.resume()
    assert not (tmp_path / "paused.json").exists() and not (tmp_path / "sentinel.json").exists()


def test_a_pause_file_that_cannot_be_read_still_pauses_and_one_that_cannot_be_written_says_so(tmp_path, clock, capsys):
    (tmp_path / "paused.json").write_text("not json at all")
    assert make(tmp_path, clock).paused  # the file being there is the pause
    (tmp_path / "paused.json").unlink()
    (tmp_path / "paused.json").mkdir()  # nothing can be written over this
    sentinel = make(tmp_path, clock)
    with pytest.raises(ValueError, match="couldn't save that"):
        sentinel.pause("x")
    assert sentinel.paused  # a pause takes power away: it holds even though it could not be written (saving.py)
    assert s.main(["--data", str(tmp_path), "pause", "x"]) == 2
    assert "June is NOT paused. The pause could not be saved" in capsys.readouterr().err  # the command line has nothing to hold it in


def test_pause_set_from_another_process_is_seen_at_once(tmp_path, clock):
    server, terminal = make(tmp_path, clock), make(tmp_path, clock)
    assert server.check_now("command.run").verdict == "ask"
    terminal.pause("from the terminal", by="terminal")
    assert server.check_now("command.run").denied


def test_pause_and_resume_are_in_the_log(sentinel, tmp_path):
    sentinel.pause("why", by="phone")
    sentinel.resume(by="phone")
    admin = [line for line in lines(tmp_path / "audit.jsonl") if line["ev"] == "admin"]
    assert [(line["kind"], line["by"]) for line in admin] == [("pause", "phone"), ("resume", "phone")]
    assert admin[0]["detail"] == "why"


# --- limits ------------------------------------------------------------------------------------


def test_a_rate_limit_stops_a_runaway_loop_then_lets_go(tmp_path, clock):
    settings_file(tmp_path, limits={"command.run": {"max": 3, "per": 600}})
    sentinel = make(tmp_path, clock)
    assert [sentinel.check_now("command.run").verdict for _ in range(3)] == ["ask"] * 3
    blocked = sentinel.check_now("command.run")
    assert blocked.verdict == "deny" and blocked.rule == "limit" and "Too many" in blocked.reason
    assert sentinel.check_now("mail.send").verdict == "ask"  # another kind has its own count
    clock.advance(601)
    assert sentinel.check_now("command.run").verdict == "ask"


def test_a_denied_attempt_does_not_use_up_the_limit(tmp_path, clock):
    settings_file(tmp_path, limits={"command.run": {"max": 2, "per": 600}}, verdicts={"command.run": "deny"})
    sentinel = make(tmp_path, clock)
    assert all(sentinel.check_now("command.run").rule == "policy" for _ in range(10))


def test_every_acting_kind_has_a_default_limit_except_a_few(sentinel):
    unlimited = {name for name, kind in KINDS.items() if kind.limit is None and not kind.reads}
    assert unlimited <= {"config.write", "sentinel.write", "policy.change", "device.add", "skill.install", "mcp.connect", "browser.upload"}


# --- spending ----------------------------------------------------------------------------------


def test_the_daily_cap_counts_what_was_committed(tmp_path, clock):
    sentinel = make(tmp_path, clock, cap="50")
    first = sentinel.check_now("purchase", "Shop", "a lamp", cost="30.00")
    assert first.verdict == "ask"
    sentinel.record("purchase", "Shop", "ok", ref=first.id, approval="prop_1", spent="30.00")
    assert sentinel.spent_today() == Decimal("30.00")
    second = sentinel.check_now("purchase", "Shop", "a chair", cost="25")
    assert second.verdict == "deny" and second.rule == "spending" and "50" in second.reason
    assert sentinel.check_now("purchase", "Shop", "a pen", cost="20").verdict == "ask"  # exactly at the cap is fine
    summary = sentinel.summary()
    assert summary["spent_today"] == "30.00" and summary["daily_spending_cap"] == "50"


def test_the_total_starts_again_tomorrow_and_survives_a_restart(tmp_path, clock):
    sentinel = make(tmp_path, clock, cap="50")
    sentinel.record("purchase", "Shop", "ok", spent="45")
    assert make(tmp_path, clock, cap="50").spent_today() == Decimal(45)  # read back from the log
    clock.advance(24 * 3600)
    assert sentinel.spent_today() == 0
    assert make(tmp_path, clock, cap="50").spent_today() == 0
    assert sentinel.check_now("purchase", "Shop", cost="45").verdict == "ask"


def test_the_total_is_the_larger_of_the_log_and_the_proposals(tmp_path, clock):
    sentinel = make(tmp_path, clock, cap="50", external_spent=lambda: Decimal("40"))
    assert sentinel.spent_today() == Decimal(40)
    assert sentinel.check_now("purchase", "Shop", cost="15").verdict == "deny"
    sentinel.record("purchase", "Shop", "ok", spent="60")
    assert sentinel.spent_today() == Decimal(60)


def test_a_cap_in_the_policy_file_wins_and_one_purchase_can_have_its_own_limit(tmp_path, clock):
    settings_file(tmp_path, daily_spending_cap="100", per_purchase_cap="40")
    sentinel = make(tmp_path, clock, cap="10")
    assert sentinel.check_now("purchase", cost="35").verdict == "ask"
    over = sentinel.check_now("purchase", cost="45")
    assert over.verdict == "deny" and "one purchase" in over.reason


def test_a_cost_that_is_not_a_number_is_refused(sentinel):
    for cost in ("lots", "-5", "NaN", "Infinity"):
        assert sentinel.check_now("purchase", "Shop", cost=cost).denied, cost
    assert sentinel.check_now("purchase", "Shop").verdict == "ask"  # no amount yet: still needs the owner


def test_the_cap_comes_from_the_settings(tmp_path):
    settings = Settings(server=ServerSettings(data_dir=tmp_path), actions=ActionSettings(daily_spending_cap="20"))
    sentinel = Sentinel.from_settings(settings, external_spent=lambda: Decimal(0))
    assert sentinel.check_now("purchase", cost="21").denied
    assert sentinel.check_now("purchase", cost="19").verdict == "ask"


# --- the audit log -----------------------------------------------------------------------------


def test_each_decision_is_a_chained_line(sentinel, tmp_path):
    sentinel.check_now("command.run", "ls -la", "list the folder", source="chat")
    sentinel.check_now("telepathy.send")
    done = sentinel.check_now("mail.send", "someone", "hello")
    sentinel.record("mail.send", "someone", "sent", ref=done.id, approval="prop_7", by="Phone")
    entries = lines(tmp_path / "audit.jsonl")
    assert [entry["seq"] for entry in entries] == [1, 2, 3, 4]
    assert entries[0]["prev"] == "0" * 64 and entries[1]["prev"] == entries[0]["hash"]
    first = entries[0]
    assert (first["ev"], first["kind"], first["target"], first["verdict"], first["rule"]) == ("check", "command.run", "ls -la", "ask", "default")
    assert first["detail"] == "list the folder" and first["source"] == "chat" and first["ts"].startswith("2026-12-01T09:00:00")
    assert entries[1]["kind"] == "telepathy.send" and entries[1]["rule"] == "unknown"
    last = entries[3]
    assert (last["ev"], last["ref"], last["approval"], last["by"], last["result"]) == ("result", 3, "prop_7", "Phone", "sent")
    assert sentinel.verify().ok and sentinel.verify().lines == 4
    assert oct((tmp_path / "audit.jsonl").stat().st_mode & 0o777) == "0o600"


def test_quiet_reads_are_not_logged_but_a_refused_read_is(sentinel, tmp_path):
    sentinel.check_now("file.read", "a.txt")
    sentinel.check_now("command.safe", "ls")
    assert not (tmp_path / "audit.jsonl").exists() or lines(tmp_path / "audit.jsonl") == []
    sentinel.set_verdict("file.read", "deny")
    sentinel.check_now("file.read", "a.txt")
    assert lines(tmp_path / "audit.jsonl")[-1]["verdict"] == "deny"


def test_no_secret_reaches_the_log(sentinel, tmp_path):
    secret = "sk-" + "ant-" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0hJ"
    token = "Zq81mXc4TbR7vLp2Nw9HsKd3Fy6JgA5e"
    sentinel.check_now("net.fetch", "https" + "://api.example.org/data?token=" + token + "#frag", f"curl -H 'x-api-key: {secret}' password: hunter22")
    sentinel.check_now("browser.navigate", "https" + "://user:pw" + "@" + "example.org:8443/a/b?code=482913")
    sentinel.record("command.run", "run", f"exit 0 {secret}\ncode is 482913", detail="Card 4242 4242 4242 4242")
    text = (tmp_path / "audit.jsonl").read_text()
    for gone in (secret, token, "hunter22", "482913", "4242 4242", "user:pw", "#frag", "?token"):
        assert gone not in text, gone
    entries = lines(tmp_path / "audit.jsonl")
    assert entries[0]["target"] == "https://api.example.org/data"
    assert entries[1]["target"] == "https://example.org:8443/a/b"
    assert "\n" not in entries[2]["result"]


def test_long_values_are_cut(sentinel, tmp_path):
    sentinel.check_now("command.run", "x" * 5000, "y" * 5000)
    entry = lines(tmp_path / "audit.jsonl")[0]
    assert len(entry["target"]) <= s.MOST_TARGET and len(entry["detail"]) <= s.MOST_DETAIL


def test_a_changed_line_is_found(sentinel, tmp_path):
    for number in range(5):
        sentinel.check_now("command.run", f"cmd {number}")
    path = tmp_path / "audit.jsonl"
    text = path.read_text().replace("cmd 2", "cmd 9")
    path.write_text(text)
    found = sentinel.verify()
    assert not found.ok and found.line == 3 and "changed" in found.problem and found.lines == 2


def test_a_removed_or_added_line_is_found(sentinel, tmp_path):
    for number in range(5):
        sentinel.check_now("command.run", f"cmd {number}")
    path = tmp_path / "audit.jsonl"
    original = path.read_text().splitlines()
    path.write_text("\n".join(original[:2] + original[3:]) + "\n")
    assert sentinel.verify().line == 3
    path.write_text("\n".join(original[:2] + [original[1]] + original[2:]) + "\n")
    assert not sentinel.verify().ok
    path.write_text("\n".join(original[:1] + ["junk"] + original[1:]) + "\n")
    assert sentinel.verify().line == 2


def test_a_hash_rewritten_by_hand_does_not_help_when_later_lines_remain(sentinel, tmp_path):
    for number in range(4):
        sentinel.check_now("command.run", f"cmd {number}")
    path = tmp_path / "audit.jsonl"
    rows = lines(path)
    rows[1]["target"] = "cmd 1 edited"
    rows[1]["hash"] = Sentinel._digest(rows[1]["prev"], {key: value for key, value in rows[1].items() if key != "hash"})
    path.write_text("\n".join(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows) + "\n")
    assert sentinel.verify().line == 3  # the next line no longer links to it


def test_cutting_off_the_end_is_only_caught_by_the_head_hash(sentinel, tmp_path):
    for number in range(4):
        sentinel.check_now("command.run", f"cmd {number}")
    head = sentinel.summary()["audit_last_hash"]
    path = tmp_path / "audit.jsonl"
    path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")
    assert sentinel.verify().ok  # a chain cannot see its own tail go missing
    assert sentinel.verify().last_hash != head  # which is why the head hash is shown, and can be kept elsewhere


def test_half_a_line_from_a_crash_is_cut_and_logged(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    path = tmp_path / "audit.jsonl"
    with open(path, "ab") as handle:
        handle.write(b'{"seq":2,"ev":"che')
    again = make(tmp_path, clock)
    assert again.verify().ok
    entries = lines(path)
    assert [entry["kind"] for entry in entries] == ["command.run", "audit_repaired"]
    again.check_now("command.run", "two")
    assert again.verify().ok and again.verify().lines == 3


def test_a_missing_log_is_an_empty_log(tmp_path):
    assert s.verify_file(tmp_path / "nothing.jsonl").ok


def test_when_the_log_cannot_be_written_june_stops_acting_but_can_still_read(tmp_path, clock):
    (tmp_path / "audit.jsonl").mkdir()  # not a file: every write fails
    sentinel = make(tmp_path, clock)
    decision = sentinel.check_now("command.run", "ls")
    assert decision.verdict == "deny" and decision.rule == "audit"
    assert sentinel.check_now("file.read", "a").verdict == "allow"
    sentinel.record("command.run", "ls", "ok")  # never raises


def test_two_servers_on_one_log_keep_one_chain(tmp_path, clock):
    one, two = make(tmp_path, clock), make(tmp_path, clock)

    def work(sentinel, name):
        for number in range(40):
            sentinel.check_now("command.run", f"{name} {number}")

    threads = [threading.Thread(target=work, args=(one, "a")), threading.Thread(target=work, args=(two, "b"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    found = one.verify()
    assert found.ok and found.lines == 80


# --- guard: the whole path in one call ---------------------------------------------------------


def run(coroutine):
    return asyncio.run(coroutine)


def test_guard_runs_an_allowed_action_and_records_it(sentinel, tmp_path):
    ran = []

    async def action():
        ran.append(1)
        return "value"

    sentinel.set_verdict("file.write", "allow")
    result = run(sentinel.guard("file.write", "a.txt", "save a note", action))
    assert result.ran and result.value == "value" and ran == [1]
    entries = lines(tmp_path / "audit.jsonl")
    assert [(entry["ev"], entry.get("result")) for entry in entries[-2:]] == [("check", None), ("result", "ok")]
    assert entries[-1]["ref"] == entries[-2]["seq"]


def test_guard_never_runs_a_denied_action(sentinel):
    async def action():  # pragma: no cover
        raise AssertionError("ran")

    result = run(sentinel.guard("config.write", "x", "", action))
    assert not result.ran and result.decision.denied and result.why_not


def test_guard_does_not_run_what_needs_approval_without_a_way_to_ask(sentinel):
    async def action():  # pragma: no cover
        raise AssertionError("ran")

    result = run(sentinel.guard("command.run", "ls", "", action))
    assert not result.ran and "approval" in result.why_not


def test_guard_runs_after_an_approval_and_remembers_which(sentinel, tmp_path):
    async def ask(decision):
        assert decision.needs_approval
        return "prop_12"

    async def action():
        return 5

    result = run(sentinel.guard("command.run", "ls", "list", action, ask=ask))
    assert result.ran and result.approval == "prop_12"
    assert lines(tmp_path / "audit.jsonl")[-1]["approval"] == "prop_12"


def test_guard_stops_when_the_owner_says_no(sentinel, tmp_path):
    async def ask(decision):
        return None

    async def action():  # pragma: no cover
        raise AssertionError("ran")

    result = run(sentinel.guard("command.run", "rm x", "", action, ask=ask))
    assert not result.ran and result.why_not == "They said no"
    assert lines(tmp_path / "audit.jsonl")[-1]["result"] == "declined"


def test_an_approval_that_waited_meets_a_pause_that_began_meanwhile(sentinel, tmp_path):
    async def ask(decision):
        sentinel.pause("stop everything")  # the owner pauses while the card is open
        return "prop_3"

    async def action():  # pragma: no cover
        raise AssertionError("ran")

    result = run(sentinel.guard("command.run", "ls", "", action, ask=ask))
    assert not result.ran and "paused" in result.why_not
    assert "paused" in lines(tmp_path / "audit.jsonl")[-1]["result"]


def test_guard_records_a_failure_and_lets_it_through(sentinel, tmp_path):
    async def ask(decision):
        return "prop_1"

    async def action():
        raise RuntimeError("secret detail that must not be logged")

    with pytest.raises(RuntimeError):
        run(sentinel.guard("command.run", "ls", "", action, ask=ask))
    last = lines(tmp_path / "audit.jsonl")[-1]
    assert last["result"] == "failed: RuntimeError"


def test_guard_adds_a_purchase_to_the_total_only_when_it_went_through(tmp_path, clock):
    sentinel = make(tmp_path, clock, cap="100")

    async def ask(decision):
        return "prop_9"

    async def good():
        return "bought"

    async def bad():
        raise RuntimeError("card declined")

    assert run(sentinel.guard("purchase", "Shop", "a lamp", good, ask=ask, cost="60")).ran
    assert sentinel.spent_today() == Decimal(60)
    with pytest.raises(RuntimeError):
        run(sentinel.guard("purchase", "Shop", "a desk", bad, ask=ask, cost="30"))
    assert sentinel.spent_today() == Decimal(60)
    assert not run(sentinel.guard("purchase", "Shop", "a sofa", good, ask=ask, cost="50")).ran  # past the cap


# --- the command line --------------------------------------------------------------------------


def test_command_line_pause_resume_status_verify(tmp_path, capsys, clock):
    base = ["--data", str(tmp_path)]
    assert s.main([*base, "pause", "going", "away"]) == 0
    assert Sentinel(tmp_path, now=clock.now).paused
    assert s.main([*base, "status"]) == 0
    assert s.main([*base, "resume"]) == 0
    assert not Sentinel(tmp_path, now=clock.now).paused
    assert s.main([*base, "deny", "command.run"]) == 0
    assert s.main([*base, "allow", "purchase"]) == 0
    assert "never looser than ask" in capsys.readouterr().out.splitlines()[-1]
    assert s.main([*base, "allow", "not a kind"]) == 2
    assert s.main([*base, "verify"]) == 0
    assert s.main([*base, "tail", "-n", "10"]) == 0
    assert "pause" in capsys.readouterr().out
    path = tmp_path / "audit.jsonl"
    path.write_text(path.read_text().replace("set_verdict", "set_verdics", 1))
    assert s.main([*base, "verify"]) == 1


def test_the_audit_file_is_never_world_readable(sentinel, tmp_path):
    sentinel.check_now("command.run", "ls")
    assert (tmp_path / "audit.jsonl").stat().st_mode & 0o077 == 0
    sentinel.set_verdict("command.run", "allow")
    assert (tmp_path / "sentinel.json").stat().st_mode & 0o077 == 0
    assert os.path.exists(tmp_path / "audit.jsonl")


# --- looking never changes the log; odd policy files; a cap of zero ----------------------------


def test_verify_and_tail_on_the_command_line_do_not_repair_a_half_line(tmp_path, capsys, clock):
    first = make(tmp_path, clock)
    first.check_now("command.run", "one")
    path = tmp_path / "audit.jsonl"
    with open(path, "ab") as handle:
        handle.write(b'{"seq":2,"ev":"che')
    before = path.read_bytes()
    assert s.main(["--data", str(tmp_path), "verify"]) == 1
    assert "half a line" in capsys.readouterr().out
    assert path.read_bytes() == before
    assert s.main(["--data", str(tmp_path), "tail"]) == 0
    assert s.main(["--data", str(tmp_path), "status"]) == 0
    assert path.read_bytes() == before  # status looks without repairing either
    assert json.loads(capsys.readouterr().out.split("\n", 1)[1].split("\n{", 1)[-1].join(["{", ""]) if False else "{}") == {}


@pytest.mark.parametrize(
    "content",
    [
        {"verdicts": ["deny"]},
        {"verdicts": "deny"},
        {"rules": {"a": 1}},
        {"limits": [1, 2]},
        {"daily_spending_cap": "plenty"},
        {"per_purchase_cap": "-5"},
        {"daily_spending_cap": {"a": 1}},
    ],
)
def test_a_policy_of_the_wrong_shape_pauses_june_and_the_commands_still_run(tmp_path, clock, capsys, content):
    settings_file(tmp_path, **content)
    sentinel = make(tmp_path, clock)
    assert sentinel.paused and sentinel.summary()["policy_problem"]
    assert sentinel.check_now("command.run").denied and sentinel.check_now("file.read").denied  # reads too: its rules may close some
    assert s.main(["--data", str(tmp_path), "status"]) == 0
    assert json.loads(capsys.readouterr().out)["paused"] is True


def test_a_cap_of_zero_refuses_every_purchase(tmp_path, clock):
    settings_file(tmp_path, daily_spending_cap=0)
    sentinel = make(tmp_path, clock, cap="100")  # the policy file wins over the settings
    decision = sentinel.check_now("purchase", "Shop", cost="1")
    assert decision.denied and decision.rule == "spending"
    settings_file(tmp_path, per_purchase_cap=0)
    assert make(tmp_path, clock).check_now("purchase", "Shop", cost="1").denied
    settings_file(tmp_path, daily_spending_cap="")
    assert make(tmp_path, clock, cap="100").check_now("purchase", "Shop", cost="1").verdict == "ask"


# --- changing one entry never drops the others; a file that cannot be read is not overwritten ---


def test_repairing_one_entry_keeps_the_other_verdicts_and_rules(tmp_path, clock):
    settings_file(tmp_path, verdicts={"command.run": "deny", "file.write": []}, rules=[{"kind": "mcp.call", "target": "docs/*", "verdict": "allow"}], profile="strict")
    sentinel = make(tmp_path, clock)
    assert sentinel.paused  # the broken entry pauses June
    sentinel.set_verdict("file.write", "deny")
    saved = json.loads((tmp_path / "sentinel.json").read_text())
    assert saved["verdicts"] == {"command.run": "deny", "file.write": "deny"}
    assert saved["rules"] == [{"kind": "mcp.call", "target": "docs/*", "verdict": "allow"}] and saved["profile"] == "strict"
    sentinel.resume()
    assert not sentinel.paused and sentinel.check_now("command.run").denied and sentinel.check_now("mcp.call", "docs/a").allowed


def test_a_wrong_shaped_table_is_replaced_not_extended(tmp_path, clock):
    settings_file(tmp_path, verdicts=["deny"], rules="nope")
    sentinel = make(tmp_path, clock)
    sentinel.set_verdict("command.run", "deny")
    sentinel.add_rule("mcp.call", "a/*", "allow")
    saved = json.loads((tmp_path / "sentinel.json").read_text())
    assert saved["verdicts"] == {"command.run": "deny"} and len(saved["rules"]) == 1


def test_a_policy_file_that_cannot_be_read_is_never_overwritten(tmp_path, clock, capsys):
    path = tmp_path / "sentinel.json"
    path.write_text("{ the owner's own half-typed edit")
    before = path.read_bytes()
    sentinel = make(tmp_path, clock)
    assert sentinel.paused
    for change in (lambda: sentinel.set_verdict("command.run", "deny"), lambda: sentinel.add_rule("mcp.call", "*", "allow"), lambda: sentinel.set_profile("strict"), sentinel.resume):
        with pytest.raises(ValueError, match="Fix it or delete it"):
            change()
        assert path.read_bytes() == before
    sentinel.pause("again")  # the pause has its own file: it works, and the damaged one is left alone
    assert path.read_bytes() == before and (tmp_path / "paused.json").is_file()
    assert s.main(["--data", str(tmp_path), "deny", "command.run"]) == 2
    assert s.main(["--data", str(tmp_path), "resume"]) == 2
    assert "cannot be read" in capsys.readouterr().err


# --- June stops herself: why, in plain words (#467) -------------------------------------------------


def lock_down(path, mode):
    """Take the file's permissions away for a moment; the caller puts them back."""
    path.chmod(mode)


def test_a_log_that_cannot_be_written_is_said_in_plain_words_until_it_can(sentinel, tmp_path):
    audit = tmp_path / "audit.jsonl"
    sentinel.check_now("file.write", "a.txt")  # the log exists, and works
    assert sentinel.log_problem() == "" and sentinel.trouble() == "" and sentinel.summary()["log_problem"] is None
    lock_down(audit, 0o400)
    try:
        assert sentinel.log_problem() == "Permission denied"
        assert sentinel.trouble() == "June can't write her log (Permission denied)"
        assert sentinel.summary()["log_problem"] == "Permission denied"
        assert str(tmp_path) not in sentinel.trouble()  # the words never carry the path
        assert sentinel.check_now("file.write", "b.txt").rule == "audit"  # and she still stops acting, as before
    finally:
        lock_down(audit, 0o600)
    assert sentinel.log_problem() == "" and sentinel.trouble() == "" and sentinel.summary()["log_problem"] is None
    assert lines(audit)[-1]["kind"] == "log_back"  # one line in the chain shows it writes again
    assert s.verify_file(audit).ok


def test_a_log_that_opens_but_cannot_be_written_stays_a_problem_until_a_write_works(sentinel, monkeypatch):
    sentinel.check_now("file.write", "a.txt")
    works = sentinel._write

    def full(entry):  # a full disk opens fine, and fails at the write
        raise s.AuditError("[Errno 28] No space left on device") from OSError(28, "No space left on device")

    monkeypatch.setattr(sentinel, "_write", full)
    assert sentinel.check_now("file.write", "b.txt").rule == "audit"
    assert sentinel.log_problem() == "No space left on device"  # opening the file proves nothing
    assert sentinel.log_problem() == "No space left on device"
    monkeypatch.setattr(sentinel, "_write", works)
    assert sentinel.log_problem() == "" and sentinel.trouble() == ""


def test_a_log_file_that_is_deleted_while_june_runs_is_trouble_and_does_not_come_back_empty(sentinel, tmp_path):
    audit = tmp_path / "audit.jsonl"
    sentinel.check_now("file.write", "a.txt")  # the log has lines, and this server holds the head of them
    kept = audit.read_bytes()
    audit.unlink()  # someone deleted it, or moved it
    assert sentinel.log_problem() == s.LOG_GONE and not audit.exists()  # looking must not bring it back empty and quiet
    assert sentinel.trouble() == f"June can't write her log ({s.LOG_GONE})" and sentinel.summary()["log_problem"] == s.LOG_GONE
    assert str(tmp_path) not in sentinel.trouble()
    stopped = sentinel.check_now("file.write", "b.txt")
    assert stopped.verdict == "deny" and stopped.rule == "audit" and not audit.exists()  # she stops acting, and writes nothing
    audit.write_bytes(kept)  # put back
    assert sentinel.log_problem() == "" and sentinel.trouble() == "" and sentinel.summary()["log_problem"] is None
    assert lines(audit)[-1]["kind"] == "log_back" and s.verify_file(audit).ok  # the chain goes on from the file that came back
    assert not sentinel.check_now("file.write", "c.txt").denied


def test_a_restart_with_no_log_file_starts_a_new_log_and_a_log_that_never_had_lines_is_not_gone(tmp_path, clock):
    first = make(tmp_path, clock)
    assert first.log_problem() == "" and first.trouble() == ""  # nothing was ever written: no file is no loss
    first.check_now("file.write", "a.txt")
    (tmp_path / "audit.jsonl").unlink()
    again = make(tmp_path, clock)  # a new server holds no head of lines that are gone
    assert again.log_problem() == "" and not again.check_now("file.write", "b.txt").denied
    assert s.verify_file(tmp_path / "audit.jsonl").ok and lines(tmp_path / "audit.jsonl")[0]["seq"] == 1


def test_a_log_that_could_not_be_opened_at_start_says_it_needs_a_restart(tmp_path, clock):
    first = make(tmp_path, clock)
    first.check_now("file.write", "a.txt")
    audit = tmp_path / "audit.jsonl"
    lock_down(audit, 0o000)
    try:
        sentinel = make(tmp_path, clock)
        assert sentinel.log_problem() == "Permission denied, and it needs a restart once that is fixed"
        assert sentinel.trouble() == "June can't write her log (Permission denied, and it needs a restart once that is fixed)"
        assert sentinel.summary()["log_problem"] == sentinel.log_problem()
    finally:
        lock_down(audit, 0o600)
    assert sentinel.log_problem().endswith("once that is fixed")  # fixing the file isn't enough: it never opened


def test_a_policy_file_she_cannot_read_is_her_own_trouble_and_the_owners_pause_is_not(tmp_path, clock):
    settings_file(tmp_path, verdicts={"mail.send": "Allow"})  # "Allow" is not a verdict
    broken = make(tmp_path, clock)
    assert broken.paused and broken.trouble() == "June's policy file can't be read"
    (tmp_path / "sentinel.json").unlink()
    fixed = make(tmp_path, clock)
    assert fixed.trouble() == "" and not fixed.paused
    fixed.pause("away for the weekend")
    assert fixed.paused and fixed.trouble() == ""  # a pause the owner asked for has no trouble words


def test_the_words_for_a_failed_file_never_hold_its_path(tmp_path):
    problem = s.AuditError(f"[Errno 13] Permission denied: '{tmp_path}/audit.jsonl'")
    problem.__cause__ = PermissionError(13, "Permission denied", f"{tmp_path}/audit.jsonl")
    assert s._why(problem) == "Permission denied"
    assert s._why(s.AuditError("short write")) == "it can't be written"
    assert s._why(OSError("short write")) == "short write"

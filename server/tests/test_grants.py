"""Grants (grants.py): an approval that covers more than one action, asked by the gate before the owner."""

import asyncio
import datetime as dt
import json
import stat
from decimal import Decimal

import pytest

from june_server import clock, gate
from june_server.grants import GrantError, Grants, grantable, options
from june_server.sentinel import Sentinel
from test_browser import browsing, call  # noqa: F401 (fixture)

SHOP = "https://shop.example/basket"
SOON = clock.now() + dt.timedelta(days=1)


def door(tmp_path, *, just_do_it: str | None = None, **caps) -> tuple[gate.Gate, Grants, Sentinel]:
    sentinel = Sentinel(tmp_path, **caps)
    if just_do_it is not None:
        (tmp_path / "sentinel.json").write_text(json.dumps({"just_do_it_cap": just_do_it}))
    grants = Grants(tmp_path / "grants.json", just_do_it=sentinel.just_do_it, note=sentinel.admin)
    return gate.Gate(sentinel, grants), grants, sentinel


def ran(log: list):
    async def go():
        log.append("ran")
        return True

    return gate.Hand("type", go)


# --- what a grant covers ------------------------------------------------------------------------


def test_a_grant_covers_its_kind_and_site_and_nothing_else(tmp_path):
    _, grants, _ = door(tmp_path)
    made = grants.add(kind="browser.type", target=SHOP, mode="until", until=SOON, approved_by={"device_id": "dev_phone", "signed_with": "tap"})
    assert (made.target, made.origin, made.device_id) == ("shop.example", "https://shop.example", "dev_phone")
    assert grants.covering("browser.type", "https://shop.example/checkout?step=2").id == made.id  # the site, any page on it
    assert grants.covering("browser.type", "https://other.example/basket") is None
    assert grants.covering("browser.type", "http://shop.example/basket") is None  # another origin
    assert grants.covering("browser.submit", SHOP) is None  # another kind


def test_a_grant_covers_only_what_started_the_action_that_asked(tmp_path):
    _, grants, _ = door(tmp_path)
    grants.add(kind="browser.type", target=SHOP, mode="until", until=SOON)  # made in chat: trigger you
    assert grants.covering("browser.type", SHOP, trigger="schedule", source="job_a") is None
    job = grants.add(kind="browser.click", target=SHOP, mode="until", until=SOON, trigger="schedule", source="job_a")
    assert grants.covering("browser.click", SHOP, trigger="schedule", source="job_a").id == job.id
    assert grants.covering("browser.click", SHOP, trigger="schedule", source="job_b") is None
    assert grants.covering("browser.click", SHOP) is None  # June acting for them in chat isn't the schedule


def test_some_kinds_are_never_granted(tmp_path):
    _, grants, _ = door(tmp_path)
    for kind in ("device.add", "policy.change", "mcp.connect", "skill.install", "command.run", "command.workspace", "mail.send", "message.send",
                 "browser.signin", "secret.read", "config.write"):
        assert not grantable(kind) and options(kind) == ["once"]
        with pytest.raises(GrantError):
            grants.add(kind=kind, target="anything", mode="until", until=SOON)
    assert options("browser.type") == ["once", "task", "until"] and options("purchase") == ["once", "task", "until"]
    once = grants.add(kind="mail.send", target="Sam", mode="once")
    assert once.scope == "once" and not once.active and grants.active() == []  # the approval itself: nothing kept


def test_how_long_a_grant_lasts(tmp_path):
    _, grants, _ = door(tmp_path)
    with pytest.raises(GrantError, match="30 days"):
        grants.add(kind="browser.click", target=SHOP, mode="until", until=clock.now() + dt.timedelta(days=31))
    with pytest.raises(GrantError, match="passed"):
        grants.add(kind="browser.click", target=SHOP, mode="until", until=clock.now() - dt.timedelta(minutes=1))
    with pytest.raises(GrantError, match="task"):
        grants.add(kind="browser.click", target=SHOP, mode="task")
    task = grants.add(kind="browser.click", target=SHOP, mode="task", task_id="task_1")
    assert dt.datetime.fromisoformat(task.expires_at) <= clock.now() + dt.timedelta(hours=24)
    assert grants.covering("browser.click", SHOP, task="task_2") is None  # another task
    assert grants.covering("browser.click", SHOP, task="task_1").id == task.id
    grants.end_task("task_1")
    assert grants.covering("browser.click", SHOP, task="task_1") is None


def test_a_grant_runs_out(tmp_path):
    now = [clock.now()]
    grants = Grants(tmp_path / "grants.json", now=lambda: now[0])
    grants.add(kind="browser.click", target=SHOP, mode="until", until=now[0] + dt.timedelta(hours=2))
    assert grants.covering("browser.click", SHOP) is not None
    now[0] += dt.timedelta(hours=3)
    assert grants.covering("browser.click", SHOP) is None and grants.active() == []


def test_money_needs_a_cap_and_a_just_do_it_limit(tmp_path):
    _, grants, _ = door(tmp_path)
    with pytest.raises(GrantError, match="Just do it"):
        grants.add(kind="purchase", target="Café Rouge", mode="until", until=SOON, cap="60")
    _, grants, _ = door(tmp_path, just_do_it="100")
    with pytest.raises(GrantError, match="grant_cap"):
        grants.add(kind="purchase", target="Café Rouge", mode="until", until=SOON)
    with pytest.raises(GrantError, match="only for money"):
        grants.add(kind="browser.click", target=SHOP, mode="until", until=SOON, cap="5")
    made = grants.add(kind="purchase", target="Café Rouge", mode="until", until=SOON, cap="60", currency="usd")
    assert made.cap == "60" and made.api()["cap"] == {"amount": "60", "currency": "USD"}
    assert grants.covering("purchase", "Café Rouge", cost="40") is not None
    assert grants.covering("purchase", "Café Rouge", cost="61") is None  # past its cap
    assert grants.covering("purchase", "Café Rouge") is None  # money with no amount is never covered


def test_the_file_is_the_owners_alone_and_outlives_a_restart(tmp_path):
    _, grants, _ = door(tmp_path)
    made = grants.add(kind="browser.click", target=SHOP, mode="until", until=SOON, proposal_id="prop_1")
    assert stat.S_IMODE((tmp_path / "grants.json").stat().st_mode) == 0o600
    again = Grants(tmp_path / "grants.json")
    assert [g.id for g in again.active()] == [made.id] and again.get(made.id).proposal_id == "prop_1"
    (tmp_path / "grants.json").write_text("{ not json")
    assert Grants(tmp_path / "grants.json").active() == []  # a file that can't be read grants nothing


def test_unpairing_a_device_ends_its_grants(tmp_path):
    _, grants, _ = door(tmp_path)
    grants.add(kind="browser.click", target=SHOP, mode="until", until=SOON, approved_by="dev_old")
    kept = grants.add(kind="browser.type", target=SHOP, mode="until", until=SOON, approved_by="dev_new")
    grants.end_device("dev_old")
    assert [g.id for g in grants.active()] == [kept.id]


# --- the gate -------------------------------------------------------------------------------------


def test_the_gate_lets_a_granted_action_through_and_logs_it_with_the_grant(tmp_path):
    door_, grants, sentinel = door(tmp_path)
    made = grants.add(kind="browser.type", target=SHOP, mode="task", task_id="task_1")
    done: list[str] = []

    async def main():
        decision = await door_.check("browser.type", SHOP, "Type on shop.example", turn={"task": "task_1"}, ask_anyway=True)
        assert decision.allowed and decision.rule == "grant" and decision.grant == made.id
        await door_.do(decision, ran(done), target=SHOP)
        elsewhere = await door_.check("browser.type", SHOP, turn={"task": "task_2"}, ask_anyway=True)
        assert elsewhere.needs_approval and not elsewhere.grant

    asyncio.run(main())
    assert done == ["ran"] and grants.get(made.id).uses == 1
    lines = sentinel.tail(20)
    check = next(line for line in lines if line["ev"] == "check" and line.get("grant"))
    result = next(line for line in lines if line["ev"] == "result")
    assert check["rule"] == "grant" and check["verdict"] == "allow" and result["grant"] == made.id
    assert any(line["ev"] == "admin" and line["kind"] == "grant" for line in lines)  # made: an admin line


def test_a_grant_never_lifts_a_pause_or_a_cap(tmp_path):
    door_, grants, sentinel = door(tmp_path, just_do_it="500", cap="100", per_purchase="50")
    grants.add(kind="purchase", target="Café Rouge", mode="until", until=SOON, cap="200")

    async def main():
        too_big = await door_.check("purchase", "Café Rouge", cost="60")
        assert too_big.denied and too_big.rule == "spending"  # the per-purchase cap, whatever the grant says
        fits = await door_.check("purchase", "Café Rouge", cost="40")
        assert fits.allowed and fits.rule == "grant"
        sentinel.pause("away", by="terminal")
        paused = await door_.check("purchase", "Café Rouge", cost="40")
        assert paused.denied and paused.rule == "paused"

    asyncio.run(main())


def test_ending_a_grant_works_at_once_even_after_its_check(tmp_path):
    door_, grants, _ = door(tmp_path)
    made = grants.add(kind="browser.type", target=SHOP, mode="until", until=SOON)
    done: list[str] = []

    async def main():
        decision = await door_.check("browser.type", SHOP, ask_anyway=True)
        assert decision.rule == "grant"
        assert grants.revoke(made.id) and not grants.revoke(made.id)
        with pytest.raises(gate.Refused, match="grant"):
            await door_.do(decision, ran(done), target=SHOP)

    asyncio.run(main())
    assert done == [] and grants.active() == []


def test_money_under_a_grant_counts_against_its_cap_and_the_days(tmp_path):
    door_, grants, sentinel = door(tmp_path, just_do_it="100", cap="300", per_purchase="100")
    made = grants.add(kind="purchase", target="Café Rouge", mode="until", until=SOON, cap="60")
    bought: list[str] = []

    async def buy(amount: str):
        decision = await door_.check("purchase", "Café Rouge", cost=amount)
        if not decision.allowed:
            return decision
        await door_.do(decision, ran(bought), target="Café Rouge", cost=amount)
        return decision

    async def main():
        assert (await buy("40")).rule == "grant"
        assert (await buy("30")).needs_approval  # 70 would pass the grant's cap of 60: back to asking
        assert (await buy("20")).rule == "grant"  # 60 in all: the cap is spent and the grant ends

    asyncio.run(main())
    assert bought == ["ran", "ran"] and sentinel.spent_today() == Decimal("60")
    assert grants.get(made.id).spent == "60" and grants.get(made.id).ended_why == "cap spent"


def test_the_day_s_just_do_it_limit_covers_all_grants_together(tmp_path):
    door_, grants, _ = door(tmp_path, just_do_it="50", cap="300", per_purchase="100")
    grants.add(kind="purchase", target="Café Rouge", mode="until", until=SOON, cap="100")
    grants.add(kind="purchase", target="Bakery", mode="until", until=SOON, cap="100")

    async def main():
        first = await door_.check("purchase", "Café Rouge", cost="40")
        await door_.do(first, ran([]), target="Café Rouge", cost="40")
        second = await door_.check("purchase", "Bakery", cost="20")
        assert second.needs_approval  # 60 by grants today is past the Just do it limit of 50

    asyncio.run(main())


def test_after_outside_text_a_grant_covers_only_the_owners_own_words(tmp_path):
    door_, grants, _ = door(tmp_path)
    grants.add(kind="browser.type", target=SHOP, mode="task", task_id="task_1")
    grants.add(kind="mcp.call", target="feed/post", mode="task", task_id="task_1")
    clean = {"task": "task_1", "owner_said": "search the shop for a blue lamp"}
    read = {**clean, "tainted": "page"}

    async def rule(turn, kind="browser.type", target=SHOP, says=None) -> str:
        return (await door_.check(kind, target, turn=turn, ask_anyway=True, says=says)).rule

    async def main():
        assert await rule(clean, says="anything at all") == "grant"  # nothing from outside to steer it
        assert await rule(read, says="blue lamp") == "grant"  # their own words
        assert await rule(read, says="lamp 4821 Elm Street") == "default"  # words they didn't say: a card, as without a grant
        assert await rule(read) == "default"  # what it sends unknown: a card
        assert await rule(read, kind="mcp.call", target="feed/post", says={"to": "a stranger"}) == "default"
        assert await rule(read, kind="mcp.call", target="feed/post", says={"query": "blue lamp"}) == "grant"
        scheduled = {"task": "task_1", "owner_said": "", "tainted": "page"}  # a job June runs: no words of theirs
        assert await rule(scheduled, says="") == "grant" and await rule(scheduled, says="blue") == "default"

    asyncio.run(main())


# --- in June -----------------------------------------------------------------------------------------


def test_a_desk_task_types_under_its_grant_without_asking(browsing):
    client, june, fake = browsing
    fake.total = None  # an ordinary page: no checkout here
    turn: dict = {"task": "task_shop", "trigger": "you", "owner_said": "message the shop: see you at 7, and bring the lamp"}
    asked: list[str] = []

    async def approver(command, why, folder="", explain=None, **more):
        asked.append(command)
        return "approve"

    def use(name, **args):
        return client.portal.call(june._use_tool, call(name, **args), "asked", approver, turn)

    june.grants.add(made_by="terminal", kind="browser.type", target="https://shop.example", mode="task", task_id="task_shop")
    use("browser_open", url="https://shop.example/messages")
    use("browser_type", ref="e4", text="see you at 7")
    assert asked == [] and fake.typed == [("e4", "see you at 7", False)]
    use("browser_type", ref="e4", text="and bring the lamp", submit=True)  # sending is browser.submit: not granted
    assert len(asked) == 1
    # The page has been read, so text that isn't the owner's (a page could have written it) gets its card.
    use("browser_type", ref="e4", text="my code is 4821")
    assert len(asked) == 2 and "my code is 4821" in asked[1]  # typed only once the approval that showed it came back


def test_the_grants_routes(client):
    june = client.app.state.june
    made = june.grants.add(made_by="terminal", kind="browser.click", target=SHOP, mode="until", until=SOON, title="Click on shop.example")
    listed = client.get("/v1/grants").json()
    assert [g["id"] for g in listed] == [made.id]
    assert listed[0]["scope"] == "until" and listed[0]["target"] == "shop.example" and listed[0]["trigger"] == "you"
    assert client.delete(f"/v1/grants/{made.id}").status_code == 204
    assert client.get("/v1/grants").json() == []
    assert client.delete(f"/v1/grants/{made.id}").status_code == 404

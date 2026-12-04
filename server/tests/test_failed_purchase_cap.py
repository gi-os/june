"""A purchase that ended before its order step moved no money, so it stops counting toward the day's spending cap.

An approved purchase's cost counts toward today's cap from the moment it is approved (two purchases at once can't both
fit). That count used to stay when the purchase failed, even when nothing was paid ("The total on the page isn't ... so
nothing was paid"), and the same purchase was then refused by the cap. Now the cost goes back out when the purchase
ended before the order step began, and stays counted from that step on, whatever happens next: a restart in the
middle, a click that threw, a shop that declined afterwards. A way to spend says ``spending`` right before its step (the
click, the real card going in, the one-time card opening): a browser purchase that ends without having said so moved no
money and gives its cost back, and a bare action that says nothing stays counted.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from decimal import Decimal

import pytest

from june_server import clock, intents
from june_server.config import ActionSettings
from june_server.models import Money, Proposal, ProposalDetail
from june_server.proposals import CHANGED, NOT_FINISHED, Proposals
from june_server.sentinel import Sentinel
from test_browser import approve, browsing, paying, tool  # noqa: F401 (browsing and paying are fixtures)
from test_cards import buy, shop  # noqa: F401 (shop is a fixture)

pytestmark = pytest.mark.timeout(30)  # a purchase that hangs fails here in seconds, not in a minute


# --- the day's total, without the browser ---------------------------------------------------------


def purchase(proposal_id: str, cost: str = "6.50") -> Proposal:
    return Proposal(
        id=proposal_id, kind="purchase", title="Buy a lamp", summary="A lamp", details=[ProposalDetail(id="page", label="Page", value="https://shop.example", editable=False)],
        revision=1, cost=Money(amount=cost, currency="USD"), can_undo=False, status="waiting",
    )


def keeper(tmp_path) -> Proposals:
    return Proposals(0, None, tmp_path / "proposals.json")


async def settle(proposals: Proposals, proposal_id: str) -> Proposal:
    for _ in range(500):
        found = proposals.get(proposal_id)
        if found.status in ("done", "failed"):
            return found
        await asyncio.sleep(0.01)
    raise AssertionError("the proposal never ended")


def test_a_purchase_that_says_nothing_was_paid_gives_its_cost_back(tmp_path, pinned_day):
    async def run():
        proposals = keeper(tmp_path)

        async def action():
            return False, "The total on the page isn't 6.50 USD anymore, so nothing was paid."

        async def action_that_says_so():
            assert proposals.not_spent("prop_a") is True
            return await action()

        proposals.add(purchase("prop_a"), action=action_that_says_so)
        proposals.decide("prop_a", "approve", 1)
        assert (await settle(proposals, "prop_a")).status == "failed"
        assert proposals.spent_today() == 0
        await proposals.stop()

    asyncio.run(run())
    assert keeper(tmp_path).spent_today() == 0  # and the file says so too: a restart doesn't count it again


def test_a_purchase_that_failed_without_saying_so_stays_counted(tmp_path, pinned_day):
    async def run():
        proposals = keeper(tmp_path)

        async def action():
            return False, "Couldn't do it"

        proposals.add(purchase("prop_a"), action=action)
        proposals.decide("prop_a", "approve", 1)
        assert (await settle(proposals, "prop_a")).status == "failed"
        assert proposals.spent_today() == Decimal("6.50")  # nobody said nothing was paid, so it may have been
        await proposals.stop()

    asyncio.run(run())
    assert keeper(tmp_path).spent_today() == Decimal("6.50")


def test_a_purchase_that_reached_its_order_step_stays_counted_whatever_happens(tmp_path, pinned_day):
    async def run():
        proposals = keeper(tmp_path)

        async def action():
            proposals.spending("prop_a")  # the order button is about to be pressed
            assert proposals.not_spent("prop_a") is False  # nothing can take it back now
            return False, "The order button didn't work."

        proposals.add(purchase("prop_a"), action=action)
        proposals.decide("prop_a", "approve", 1)
        assert (await settle(proposals, "prop_a")).status == "failed"
        assert proposals.spent_today() == Decimal("6.50")
        await proposals.stop()

    asyncio.run(run())
    assert keeper(tmp_path).spent_today() == Decimal("6.50")


def test_only_the_cost_of_that_purchase_goes_back(tmp_path, pinned_day):
    async def run():
        proposals = keeper(tmp_path)

        async def paid():
            return True, "Placed the order."

        async def stopped():
            assert proposals.not_spent("prop_b") is True
            return False, "Nothing was paid."

        proposals.add(purchase("prop_a", "6.50"), action=paid)
        proposals.add(purchase("prop_b", "7.25"), action=stopped)  # another amount on the same day
        proposals.decide("prop_a", "approve", 1)
        proposals.decide("prop_b", "approve", 1)
        await settle(proposals, "prop_a")
        await settle(proposals, "prop_b")
        assert proposals.spent_today() == Decimal("6.50")  # the one that was paid, and not the other one
        await proposals.stop()

    asyncio.run(run())


def test_a_cost_goes_back_only_once_and_only_from_a_purchase_that_is_running(tmp_path, pinned_day):
    async def run():
        proposals = keeper(tmp_path)

        async def paid():
            return True, "Placed the order."

        proposals.add(purchase("prop_a"), action=paid)
        proposals.add(purchase("prop_b"), action=paid)
        assert proposals.not_spent("prop_a") is False  # still waiting: nothing was counted yet
        assert proposals.not_spent("prop_missing") is False
        proposals.decide("prop_a", "approve", 1)
        await settle(proposals, "prop_a")
        assert proposals.not_spent("prop_a") is False  # done: it was paid
        proposals.decide("prop_b", "deny", 1)
        assert proposals.not_spent("prop_b") is False
        assert proposals.spent_today() == Decimal("6.50")
        await proposals.stop()

    asyncio.run(run())


def test_a_cost_goes_back_once_even_if_it_is_asked_for_twice_while_the_purchase_runs(tmp_path, pinned_day):
    async def run():
        proposals = keeper(tmp_path)

        async def stopped():
            assert proposals.not_spent("prop_a") is True
            assert proposals.not_spent("prop_a") is False  # already out
            return False, "Nothing was paid."

        async def paid():
            return True, "Placed the order."

        proposals.add(purchase("prop_a"), action=stopped)
        proposals.add(purchase("prop_b", "3.10"), action=paid)
        proposals.decide("prop_b", "approve", 1)  # another approved purchase, not running yet when the first one ends
        proposals.decide("prop_a", "approve", 1)
        await settle(proposals, "prop_a")
        assert proposals.spent_today() == Decimal("3.10")  # the other purchase stays, and nothing went back twice
        await proposals.stop()

    asyncio.run(run())


def test_an_approval_whose_content_changed_runs_nothing_and_counts_for_nothing(tmp_path, pinned_day):
    ran = []
    cart = {"total": "6.50"}

    async def action():
        ran.append(1)
        return True, "Placed the order."

    async def run():
        proposals = keeper(tmp_path)
        proposals.add(
            purchase("prop_a"), action=action,
            intent=intents.parts("browser.checkout", "shop.example", lambda: f"Total {cart['total']}\n"),
        )
        cart["total"] = "9.00"  # the cart changed after the phone signed what it showed: nothing runs
        proposals.decide("prop_a", "approve", 1)
        found = await settle(proposals, "prop_a")
        await proposals.stop()
        return found, proposals

    found, proposals = asyncio.run(run())
    assert found.status == "failed" and found.result == CHANGED and ran == []
    assert proposals.spent_today() == 0  # it never ran, so nothing was paid


def test_a_restart_in_the_middle_keeps_the_cost_counted(tmp_path, pinned_day):
    started = []

    async def action():
        started.append(1)
        await asyncio.sleep(10)
        return True, "Placed the order."

    async def run():
        first = keeper(tmp_path)
        first.add(purchase("prop_a"), action=action)
        first.decide("prop_a", "approve", 1)
        for _ in range(500):
            if started:
                break
            await asyncio.sleep(0.01)
        assert started == [1]
        await first.stop()  # the server goes away while the purchase runs

    asyncio.run(run())
    second = keeper(tmp_path)
    assert second.get("prop_a").status == "failed" and second.get("prop_a").result == NOT_FINISHED
    assert second.spent_today() == Decimal("6.50")  # it may or may not have been paid: still counted
    assert second.not_spent("prop_a") is False


def test_amounts_kept_before_they_named_their_proposal_still_count(tmp_path, pinned_day):
    (tmp_path / "proposals.json").write_text(
        json.dumps({"proposals": [], "approved": [[clock.today().isoformat(), "6.50"]], "nonces": []}), encoding="utf-8"
    )

    async def run():
        proposals = keeper(tmp_path)
        assert proposals.spent_today() == Decimal("6.50")
        proposals.add(purchase("prop_a", "3.00"))
        proposals.decide("prop_a", "approve", 1)
        assert proposals.spent_today() == Decimal("9.50")
        await proposals.stop()

    asyncio.run(run())
    saved = json.loads((tmp_path / "proposals.json").read_text(encoding="utf-8"))["approved"]
    assert [entry[1:] for entry in saved] == [["6.50", ""], ["3.00", "prop_a"]]  # old ones keep no id and can't be given back


def test_a_kept_amount_whose_id_is_not_text_counts_and_cannot_be_given_back(tmp_path, pinned_day):
    today = clock.today().isoformat()
    (tmp_path / "proposals.json").write_text(
        json.dumps({"proposals": [], "approved": [[today, "6.50", 7], [today, "2.00", None]], "nonces": []}), encoding="utf-8"
    )
    proposals = keeper(tmp_path)
    assert proposals.spent_today() == Decimal("8.50")
    assert proposals.not_spent("7") is False
    assert proposals.spent_today() == Decimal("8.50")


# --- the three ways June buys, end to end ----------------------------------------------------------


def with_caps(june, day="60", each="50", saved_card=False) -> None:
    june.settings = dataclasses.replace(
        june.settings, actions=ActionSettings(daily_spending_cap=day, per_purchase_cap=each, pay_with_saved_card=saved_card)
    )
    june.gate.sentinel = Sentinel.from_settings(june.settings, external_spent=june.proposals.spent_today)


def test_the_same_purchase_can_be_asked_again_after_one_that_stopped_before_its_order(shop):
    """Issue 572's own steps: cap 60 and 50 a purchase; the shop's total moves after the card is shown."""
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    with_caps(june)
    _, _, proposal = buy(client, june)
    fake.total = "45.00"  # the shop changed its total while the card waited
    done = approve(client, proposal)
    assert done["status"] == "failed" and "so nothing was paid" in done["result"]
    assert issuer.made == [] and june.proposals.spent_today() == 0 and june.gate.sentinel.spent_today() == 0
    fake.total = "42.50"
    result, _, proposal = buy(client, june)  # the same purchase: it was refused by the cap before
    assert proposal is not None and proposal.status == "waiting", result
    done = approve(client, proposal)
    assert done["status"] == "done" and june.gate.sentinel.spent_today() == Decimal("42.50")
    assert june.proposals.spent_today() == Decimal("42.50")  # and this one counts, once


def stops_on_the_page(shop):
    shop.fake.version += 1  # the page swapped the button for another


def stops_on_the_total(shop):
    shop.fake.total = "45.00"


def stops_at_a_form_that_sends_the_card_elsewhere(shop):
    shop.fake.card_outcome = "unsafe"


def stops_at_no_card_fields(shop):
    shop.fake.card_outcome = "failed"


def stops_when_the_card_service_says_no(shop):
    shop.issuer.fail = "Test issuer said no (400)."


def stops_when_the_total_moves_as_the_card_goes_in(shop):
    fill = shop.fake.fill_card

    async def fill_and_raise_the_total(card, origin):
        shop.fake.total = "49.00"
        return await fill(card, origin)

    shop.fake.fill_card = fill_and_raise_the_total


def stops_when_the_card_service_fails_as_the_card_opens(shop):
    fill = shop.fake.fill_card

    async def fill_then_break_the_service(card, origin):
        done = await fill(card, origin)
        shop.issuer.fail = "Test issuer said no (500)."  # the next call to the service is the card opening
        return done

    shop.fake.fill_card = fill_then_break_the_service


def stops_when_the_gate_refuses_at_its_last_look(shop):
    fill = shop.fake.fill_card

    async def fill_then_pause(card, origin):
        done = await fill(card, origin)
        Sentinel(shop.june.settings.server.data_dir).pause("a test", by="terminal")  # from a terminal, as the owner would
        return done

    shop.fake.fill_card = fill_then_pause


@pytest.mark.parametrize(
    "stop",
    [
        stops_on_the_page, stops_on_the_total, stops_at_a_form_that_sends_the_card_elsewhere, stops_at_no_card_fields,
        stops_when_the_card_service_says_no, stops_when_the_total_moves_as_the_card_goes_in,
        stops_when_the_card_service_fails_as_the_card_opens, stops_when_the_gate_refuses_at_its_last_look,
    ],
)
def test_every_stop_before_the_order_step_gives_the_cost_back(shop, stop):
    client, june, fake = shop.client, shop.june, shop.fake
    with_caps(june)
    _, _, proposal = buy(client, june)
    stop(shop)
    done = approve(client, proposal)
    assert done["status"] == "failed", done
    assert fake.clicked == []  # the order button was never pressed
    assert june.proposals.spent_today() == 0
    assert june.gate.sentinel.spent_today() == 0


def fails_when_the_button_throws(shop):
    async def broken(pin):
        raise RuntimeError("the page went away")

    shop.fake.click_marked = broken


def fails_when_the_shop_asks_for_more(shop):
    shop.charges = "47.00"


def fails_when_the_shop_says_declined(shop):
    shop.fake.after_click = "Your card was declined."


@pytest.mark.parametrize("fail", [fails_when_the_button_throws, fails_when_the_shop_asks_for_more, fails_when_the_shop_says_declined])
def test_a_failure_from_the_order_step_on_stays_counted(shop, fail):
    client, june, fake = shop.client, shop.june, shop.fake
    with_caps(june)
    _, _, proposal = buy(client, june)
    fail(shop)
    done = approve(client, proposal)
    assert done["status"] == "failed", done
    assert june.proposals.spent_today() == Decimal("42.50")  # the card was open and the button was pressed: it may have paid
    result, _, proposal = buy(client, june, amount="20.00")
    assert proposal is None and "spending cap of 60" in result  # 42.50 and 20.00 are past 60


def test_a_saved_card_purchase_that_stopped_before_the_card_went_in_gives_its_cost_back(paying):
    client, june, fake = paying
    with_caps(june, saved_card=True)
    tool(client, june, "browser_open", url="https://shop.example/checkout")
    _, _, _, proposal = tool(client, june, "browser_pay", ref="e2", amount="42.50", currency="USD")
    fake.total = "45.00"
    done = approve(client, proposal)
    assert done["status"] == "failed" and "so nothing was paid" in done["result"]
    assert fake.cards_filled == [] and june.proposals.spent_today() == 0
    fake.total = "42.50"
    tool(client, june, "browser_open", url="https://shop.example/checkout")
    _, _, _, proposal = tool(client, june, "browser_pay", ref="e2", amount="42.50", currency="USD")
    assert proposal is not None and approve(client, proposal)["status"] == "done"


def test_a_saved_card_purchase_stays_counted_once_the_real_card_is_in_the_page(paying):
    client, june, fake = paying
    with_caps(june, saved_card=True)
    tool(client, june, "browser_open", url="https://shop.example/checkout")
    _, _, _, proposal = tool(client, june, "browser_pay", ref="e2", amount="42.50", currency="USD")
    fake.fill_error = "the page went away while typing"  # the real number may be on its way
    done = approve(client, proposal)
    assert done["status"] == "failed" and fake.clicked == []
    assert june.proposals.spent_today() == Decimal("42.50")
    fake.fill_error = None
    tool(client, june, "browser_open", url="https://shop.example/checkout")
    result, _, _, proposal = tool(client, june, "browser_pay", ref="e2", amount="20.00", currency="USD")
    assert proposal is None and "spending cap of 60" in result  # 42.50 and 20.00 are past 60


def test_a_click_that_spends_gives_its_cost_back_when_the_gate_refuses_it_before_the_click(browsing):
    client, june, fake = browsing
    fake.card_field = True
    with_caps(june)
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e2", amount="42.50", currency="USD")
    real = fake.marked_print

    async def marked_then_pause(pin):
        Sentinel(june.settings.server.data_dir).pause("a test", by="terminal")  # after the OK, before the gate's last look
        return await real(pin)

    fake.marked_print = marked_then_pause
    done = approve(client, proposal)
    assert done["status"] == "failed" and fake.clicked == []  # the gate stopped it before the click
    assert june.proposals.spent_today() == 0  # and nothing moved, so nothing counts


def test_a_click_that_spends_gives_its_cost_back_when_the_page_changed_and_keeps_it_when_the_click_threw(browsing):
    client, june, fake = browsing
    fake.card_field = True  # a page with a card field: the click is a spending step June may ask about
    with_caps(june)
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e2", amount="42.50", currency="USD")
    fake.total = "45.00"
    done = approve(client, proposal)
    assert done["status"] == "failed" and "so nothing was bought" in done["result"]
    assert june.proposals.spent_today() == 0

    fake.total = "42.50"
    tool(client, june, "browser_open", url="https://shop.example")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e2", amount="42.50", currency="USD")
    assert proposal is not None  # asked again, as the cap allows it

    async def broken(pin):
        raise RuntimeError("the page went away")

    fake.click_marked = broken
    done = approve(client, proposal)
    assert done["status"] == "failed" and "didn't go through" in done["result"]
    assert june.proposals.spent_today() == Decimal("42.50")  # the click may have gone through

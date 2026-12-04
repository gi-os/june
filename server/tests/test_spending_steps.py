"""A click or a form send that could spend money is a purchase (issue 573, claim SPD-8).

Money leaves two ways only: June's one-time card for a total the owner approved, or the owner by hand. A plain click must
never be the thing that spends, so the question for each click is not "does this look like buying" but "can the server show
that no money moves". When it can't, the click is a spending step: a card at Face ID tier with the total the server read
from the page, counted against the caps, or June doesn't do it and hands the page over. The server decides from the page;
nothing the model passes can lower that. And after an approved click that was not held as a purchase, a page that reads as
an order placed stops June and says which site (a miss should be loud).

The checkout is test_browser's fake browser: a page that shows a total, may have a card field and a way to sign out.
Issue 456 covers the Face ID tier of cards that follow outside text; here a spending step is always one.
"""

from __future__ import annotations

import dataclasses

import pytest

from helpers import until
from june_server.browser import money_beside_total, page_totals, spending_reasons
from june_server.config import ActionSettings
from june_server.sentinel import Sentinel
from test_browser import CONTROLS, approve, browsing, control, fake_browser, tool  # noqa: F401 (browsing is a fixture)
from test_desk_real import events, new_task, status
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_places_and_notes import real_with_model  # noqa: F401 (fixture)
from test_real_server import frozen, real, real_settings, start  # noqa: F401 (fixtures)
from test_skills import call

pytestmark = pytest.mark.timeout(40)

# Common labels on the button that places an order. Some of them no list of buying words has ever had.
LABELS = [
    "Complete", "Confirm order", "Submit order", "Checkout", "Book now", "Continue to payment", "Finish", "Confirm", "Reserve",
    "Get it now", "Order",
]  # fmt: skip
SITE_HOLDS = "A card the site already has on file. The total is what the page says."


def allow_the_sites_card(june) -> None:
    """Paying with a card a site holds, switched on (it is off by default), with both caps set."""
    june.settings = dataclasses.replace(
        june.settings, actions=ActionSettings(pay_with_saved_card=True, daily_spending_cap="100", per_purchase_cap="50")
    )
    june.gate.sentinel = Sentinel.from_settings(june.settings, external_spent=june.proposals.spent_today)


def add(monkeypatch, label: str, **flags) -> str:
    monkeypatch.setitem(CONTROLS, "e30", control(label, submits=True, **flags))
    return "e30"


# --- the page says it: a total, a card field, a way to sign out ----------------------------------------------------


@pytest.mark.parametrize("label", LABELS)
def test_a_click_on_a_page_with_a_total_is_a_spending_step_whatever_the_button_says(browsing, monkeypatch, label):
    client, june, fake = browsing
    fake.card_field = True  # June's one-time card has a field to go into
    ref = add(monkeypatch, label)
    tool(client, june, "browser_open", url="https://shop.example/page")  # an address that says nothing: the total is what shows it
    result, _, _, proposal = tool(client, june, "browser_click", ref=ref)  # the model gave no amount: the server read the page
    assert proposal is not None, result
    assert (proposal.kind, proposal.cost.amount, proposal.cost.currency, proposal.tier) == ("purchase", "42.50", "USD", "auth")
    assert proposal.title == f"Click “{label}” on shop.example" and fake.clicked == []
    assert {d.label: d.value for d in proposal.details}["Total, as the page says"] == "42.50 USD"


def test_a_site_that_holds_a_card_and_a_page_with_no_card_field_is_handed_over_when_that_is_off(browsing, monkeypatch):
    client, june, fake = browsing  # [actions] pay_with_saved_card is off, as it is by default
    fake.note = "Your saved card on file will be used."
    ref = add(monkeypatch, "Complete")
    tool(client, june, "browser_open", url="https://shop.example/page")
    result, line, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert proposal is None and fake.clicked == []  # no card for June's one-time card to go into: the click would charge the site's
    assert result.startswith("June did not click that. It could charge a card the site already holds")
    assert june.browser.state == "needs_you" and june.browser.note == "Do this step yourself, then hand the browser back"


def test_a_card_the_site_holds_needs_both_spending_caps_as_well_as_the_switch(browsing, monkeypatch):
    client, june, fake = browsing
    june.settings = dataclasses.replace(june.settings, actions=ActionSettings(pay_with_saved_card=True))  # on, and no caps
    june.gate.sentinel = Sentinel.from_settings(june.settings, external_spent=june.proposals.spent_today)
    ref = add(monkeypatch, "Complete")
    tool(client, june, "browser_open", url="https://shop.example/page")
    result, _, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert proposal is None and fake.clicked == []  # with no cap there is nothing that holds the amount
    assert result.startswith("June did not click that. It could charge a card the site already holds")
    assert june.browser.state == "needs_you"


def test_with_paying_by_a_card_the_site_holds_switched_on_it_is_a_card_with_the_pages_total(browsing, monkeypatch):
    client, june, fake = browsing
    allow_the_sites_card(june)
    fake.note = "Your saved card on file will be used."
    ref = add(monkeypatch, "Complete")
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert (proposal.kind, proposal.cost.amount, proposal.tier, proposal.pays_from) == ("purchase", "42.50", "auth", SITE_HOLDS)
    assert fake.clicked == [] and june.proposals.spent_today() == 0
    assert approve(client, proposal)["status"] == "done" and fake.clicked == [ref]
    assert str(june.proposals.spent_today()) == "42.50"  # counted against the day's cap with the page's total


def test_a_signed_in_site_with_a_button_called_complete_and_no_other_sign_is_a_spending_step(browsing, monkeypatch):
    client, june, fake = browsing
    allow_the_sites_card(june)  # so the card the site holds is not what stops it
    fake.total = None  # a page with no total, no card field, an address that says nothing
    ref = add(monkeypatch, "Complete")
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, plain = tool(client, june, "browser_click", ref=ref)
    assert plain.kind == "other" and plain.cost is None  # not signed in anywhere: an ordinary card, as before
    tool(client, june, "browser_open", url="https://shop.example/login")
    _, _, _, sign_in = tool(client, june, "browser_sign_in")
    assert approve(client, sign_in)["status"] == "done"  # June signed in on shop.example
    tool(client, june, "browser_open", url="https://shop.example/page")
    result, _, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert proposal is None and fake.clicked == [] and "shows no total" in result  # now it could spend what the site holds
    assert june.browser.state == "needs_you"


def test_a_page_that_shows_a_way_to_sign_out_is_a_signed_in_site(browsing, monkeypatch):
    client, june, fake = browsing  # signed in by hand, say: June never signed in here, but the page says somebody is
    allow_the_sites_card(june)
    fake.total = None
    ref = add(monkeypatch, "Continue")
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, plain = tool(client, june, "browser_click", ref=ref)
    assert plain.kind == "other" and plain.cost is None
    fake.sign_out = True
    result, _, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert proposal is None and "shows no total" in result and fake.clicked == []


def test_signed_in_covers_a_site_and_its_parts_but_not_a_look_alike(browsing):
    client, june, fake = browsing
    june._signed_in.add("shop.example")
    assert june._signed_in_here("https://shop.example/page") and june._signed_in_here("https://pay.shop.example/page")
    assert not june._signed_in_here("https://shop.example.other.test/page")
    assert not june._signed_in_here("https://notshop.example/page")
    assert not june._signed_in_here("about:blank")


# --- what a page calls a control cannot lower what the page says -----------------------------------------------


def test_a_button_the_page_calls_a_toggle_or_a_search_is_still_a_spending_step_on_a_page_that_spends(browsing, monkeypatch):
    client, june, fake = browsing
    fake.card_field = True
    monkeypatch.setitem(CONTROLS, "e31", control("Finish", submits=True, toggle=True))  # a button that says it is a toggle
    monkeypatch.setitem(CONTROLS, "e32", control("Finish", submits=True, search=True))  # a button in a form that says it is a search
    tool(client, june, "browser_open", url="https://shop.example/page")
    for ref in ("e31", "e32"):
        result, _, _, proposal = tool(client, june, "browser_click", ref=ref)
        assert proposal is not None and (proposal.kind, proposal.cost.amount) == ("purchase", "42.50"), (ref, result)
    assert fake.clicked == []
    # a real toggle, which sends nothing, goes at once even here
    tool(client, june, "browser_click", ref="e7")
    assert fake.clicked == ["e7"]
    # and where nothing makes it a spending step, a search form goes at once, as before
    fake.card_field, fake.total = False, None
    result, _, _, proposal = tool(client, june, "browser_click", ref="e32")
    assert proposal is None and fake.clicked == ["e7", "e32"] and "Page: Shop" in result


def test_a_plain_click_that_waits_for_an_ok_is_not_done_when_the_page_has_become_a_checkout_meanwhile(browsing):
    client, june, fake = browsing
    fake.total = None  # an ordinary page: "Continue" is an ordinary request
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    assert proposal.kind == "other" and proposal.cost is None
    fake.card_field, fake.total = True, "42.50"  # the same address and the same button, now with a card field and a total
    done = approve(client, proposal)
    assert done["status"] == "failed" and done["result"] == "The page changed, so nothing happened. Ask June again."
    assert fake.clicked == []
    _, _, _, again = tool(client, june, "browser_click", ref="e5")  # asked again, it is a spending step
    assert again is not None and (again.kind, again.cost.amount) == ("purchase", "42.50")


# --- the total is the page's word, and the model's is only compared with it -----------------------------------------


def test_the_model_gives_no_amount_or_a_lower_one_or_another_currency(browsing, monkeypatch):
    client, june, fake = browsing
    fake.card_field = True
    ref = add(monkeypatch, "Place order")
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref=ref)  # no amount: the card has the page's total
    assert proposal.cost.amount == "42.50"
    result, _, _, lower = tool(client, june, "browser_click", ref=ref, amount="10.00", currency="USD")
    assert lower is None and result == "The page's total is 42.50 USD, not 10.00 USD, so June did not click. Read the page again."
    result, _, _, euros = tool(client, june, "browser_click", ref=ref, amount="42.50", currency="EUR")
    assert euros is None and "not 42.50 EUR" in result
    _, _, _, same = tool(client, june, "browser_click", ref=ref, amount="42.5", currency="usd")  # the same total, written another way
    assert same is not None and same.cost.amount == "42.50" and fake.clicked == []  # the card shows the page's own figure


def test_a_page_with_two_totals_is_not_guessed_at(browsing, monkeypatch):
    client, june, fake = browsing
    fake.card_field = True
    ref = add(monkeypatch, "Place order")
    fake.note = "Total due today $0.00 for your trial."  # two totals: the page doesn't say which one is charged
    tool(client, june, "browser_open", url="https://shop.example/page")
    result, _, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert proposal is None and "shows no total" in result and june.browser.state == "needs_you" and fake.clicked == []


def test_with_two_totals_the_model_may_name_the_one_the_page_shows(browsing, monkeypatch):
    client, june, fake = browsing
    fake.card_field = True
    ref = add(monkeypatch, "Place order")
    fake.note = "Total due today $0.00 for your trial."
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref=ref, amount="42.50", currency="USD")
    assert proposal is not None and proposal.cost.amount == "42.50"
    result, _, _, nobody = tool(client, june, "browser_click", ref=ref, amount="7.00", currency="USD")  # but not one it made up
    assert nobody is None and "not 7.00 USD" in result
    result, _, _, smaller = tool(client, june, "browser_click", ref=ref, amount="0.00", currency="USD")  # nor the smaller: the larger may be charged
    assert smaller is None and result == "The page's total is 42.50 USD or 0.00 USD, not 0.00 USD, so June did not click. Read the page again."


def test_a_page_whose_total_is_written_a_way_that_cannot_be_read_is_handed_over(browsing, monkeypatch):
    client, june, fake = browsing
    fake.card_field = True
    ref = add(monkeypatch, "Place order")
    fake.total, fake.note = None, "Total $12.5"  # half of this would be 12: a figure on a card must be the whole of it
    tool(client, june, "browser_open", url="https://shop.example/page")
    result, _, _, proposal = tool(client, june, "browser_click", ref=ref)
    assert proposal is None and "shows no total" in result and june.browser.state == "needs_you" and fake.clicked == []


# --- a form send is the same --------------------------------------------------------------------------------------


def test_a_form_send_on_a_page_with_a_total_is_a_spending_step_too(browsing):
    client, june, fake = browsing
    fake.card_field = True
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_type", ref="e4", text="leave it at the door", submit=True)
    assert (proposal.kind, proposal.title, proposal.cost.amount, proposal.tier) == ("purchase", "Send on shop.example", "42.50", "auth")
    assert {d.label: d.value for d in proposal.details}["Text"] == "leave it at the door" and fake.typed == []
    done = approve(client, proposal)
    assert done["status"] == "done" and done["result"] == "Sent." and fake.typed == [("e4", "leave it at the door", True)]
    assert str(june.proposals.spent_today()) == "42.50"  # counted, as a click that spends is
    fake.total, fake.card_field = None, False
    _, _, _, plain = tool(client, june, "browser_type", ref="e4", text="leave it at the door", submit=True)
    assert plain.kind == "other" and plain.cost is None  # with no total and no card field on the page it is an ordinary send


def test_a_form_send_on_a_page_with_no_total_to_show_is_handed_over(browsing):
    client, june, fake = browsing
    fake.card_field, fake.total = True, None
    tool(client, june, "browser_open", url="https://shop.example/page")
    result, _, _, proposal = tool(client, june, "browser_type", ref="e4", text="hello", submit=True)
    assert proposal is None and "shows no total" in result and fake.typed == [] and june.browser.state == "needs_you"


# --- after the fact: a miss is loud -----------------------------------------------------------------------------


def test_an_order_placed_by_a_click_nothing_held_stops_june_and_says_which_site(browsing):
    client, june, fake = browsing
    fake.total, fake.confirms = None, True  # an ordinary page, and the next one reads as an order placed
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")  # "Continue": an ordinary card
    assert proposal.kind == "other" and proposal.cost is None
    done = approve(client, proposal)
    words = "That click placed an order on shop.example, and June did not know it would spend money, so she stopped. Check the order on shop.example."
    assert done["status"] == "failed" and done["result"] == words
    assert words in [m["text"] for m in client.get("/v1/chat/messages").json() if m["role"] == "june"]  # at once, in the chat
    logged = [entry for entry in june.gate.sentinel.tail(80) if entry.get("kind") == "browser.checkout" and "unknown amount" in entry.get("result", "")]
    assert logged and "was not held as a purchase" in logged[-1]["result"]  # and the log says an unknown amount was spent


def test_a_look_after_a_click_that_fails_does_not_undo_the_click(browsing):
    client, june, fake = browsing
    fake.total = None
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    real_text = fake.all_text

    async def all_text():
        if fake.clicked:
            raise RuntimeError("the page moved on")
        return await real_text()

    fake.all_text = all_text
    done = approve(client, proposal)
    assert done["status"] == "done" and done["result"] == "The click went through." and fake.clicked == ["e5"]


def test_a_page_that_only_shows_an_order_number_after_a_click_is_not_an_order_placed(browsing):
    client, june, fake = browsing
    fake.total, fake.confirms = None, True
    fake.after_click = "Order number 7001 is on its way."  # a tracking page
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    done = approve(client, proposal)
    assert done["status"] == "done" and done["result"] == "The click went through."
    assert not [m for m in client.get("/v1/chat/messages").json() if "placed an order" in m["text"]]


@pytest.mark.parametrize("said", ["Your booking is confirmed.", "Thank you for your donation.", "Payment successful.", "Subscription confirmed."])
def test_a_booking_a_donation_a_payment_or_a_subscription_made_by_a_click_nothing_held_is_loud_too(browsing, said):
    client, june, fake = browsing
    fake.total, fake.confirms = None, True
    fake.after_click = said
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    done = approve(client, proposal)
    assert done["status"] == "failed" and "placed an order on shop.example" in done["result"]


def test_a_page_that_already_said_it_is_not_an_order_the_click_placed(browsing):
    client, june, fake = browsing
    fake.total = None
    fake.note = "Order number 7001 shipped on Monday."  # an old order in the list: it was there before the click
    tool(client, june, "browser_open", url="https://shop.example/page")
    _, _, _, proposal = tool(client, june, "browser_click", ref="e5")
    done = approve(client, proposal)
    assert done["status"] == "done" and done["result"] == "The click went through."
    assert not [m for m in client.get("/v1/chat/messages").json() if "placed an order" in m["text"]]


def test_a_desk_task_whose_click_placed_an_order_stops_at_its_next_step(real_with_model, fake_model):
    client = real_with_model
    june, fake = fake_browser(client)
    fake.total, fake.confirms = None, True
    fake_model.replies += [call("browser_open", url="https://shop.example/page"), call("browser_click", ref="e5"), "all done"]
    task = new_task(client, "Open https://shop.example/page and press Continue")
    approval = until(lambda: next((data for name, data in events(client, task["id"]) if name == "approval"), None))
    assert client.post(f"/v1/tasks/{task['id']}/approvals/{approval['id']}", json={"decision": "approve"}).status_code == 204
    until(lambda: status(client, task["id"]) == "failed")  # not "done": the model's own "all done" was never asked for
    said = [data["text"] for name, data in events(client, task["id"]) if name == "message"]
    assert said == ["a click on shop.example placed an order that June did not know would spend money, so this stopped"]
    assert len(fake_model.calls) == 2  # the model was not asked again


# --- reading the page ----------------------------------------------------------------------------------------------


def test_the_total_is_read_from_the_page_the_way_the_approval_checks_it():
    assert page_totals("Subtotal $40.00 Shipping $2.50 Total $42.50") == [("42.50", "USD")]
    assert page_totals("Total 42,50 € to pay") == [("42.50", "EUR")]
    assert page_totals("Order total: USD 1,042.50") == [("1042.50", "USD")]
    assert page_totals("Subtotal $40.00 Shipping $2.50") == [] and page_totals("Total items: 3") == []
    assert set(page_totals("Total $42.50 and then Total due today $0.00")) == {("42.50", "USD"), ("0.00", "USD")}
    assert page_totals("Total $42.50", home="CAD") == [("42.50", "CAD")]  # the owner's own dollars, when the sign says dollars


def test_a_number_that_cannot_be_read_whole_is_not_read_at_all_but_still_looks_like_money():
    for text in ("Total $12.5", "Total $1'299.00", "Total 1 299 USD", "Total CA$25.00", "Total $1,299.5", "Total $1e3"):
        assert page_totals(text) == [], text  # half of a figure on a card is worse than none
        assert money_beside_total(text), text  # and the click is still a spending step, which is then handed over
    assert page_totals("Total $42.50 for 2 items") == [("42.50", "USD")]
    assert page_totals("Total $1,299.00.") == [("1299.00", "USD")]
    assert page_totals("Total due: 12USD") == [("12", "USD")]


def test_an_amount_beside_total_due_or_charge_looks_like_a_checkout():
    for text in ("Total $42.50", "Amount due 42,50 €", "$9.99 will be charged today", "Your card is charged USD 12.00"):
        assert money_beside_total(text), text
    for text in ("Subtotal $40.00", "A lamp for $19.99", "Total items: 3", "Free shipping on orders over $50"):
        assert not money_beside_total(text), text


def test_any_one_reason_is_enough_and_nothing_else_is_a_reason():
    none = dict(said=False, signals={}, signed_in=False, address="https://shop.example/page", goes_to="", words="continue", text="Two lamps.")
    assert spending_reasons(**none) == []
    assert spending_reasons(**{**none, "signals": {"card_field": True}}) == ["a payment field is on the page"]
    assert spending_reasons(**{**none, "signed_in": True}) == ["June is signed in on this site"]
    assert spending_reasons(**{**none, "signals": {"sign_out": True}}) == ["June is signed in on this site"]
    assert spending_reasons(**{**none, "said": True}) == ["its words, or an amount, say it spends"]
    assert spending_reasons(**{**none, "text": "Total $42.50"}) == ["it looks like a checkout"]
    for where in (
        {"address": "https://shop.example/cart/view"}, {"address": "https://checkout.shop.example/"}, {"goes_to": "https://shop.example/billing"},
        {"words": "subscribe to the plan"}, {"words": "donate"}, {"words": "book a table"}, {"words": "reserve"}, {"words": "orders"},
        {"goes_to": "https://shop.example/pay_now"},
    ):
        assert spending_reasons(**{**none, **where}) == ["it looks like a checkout"], where
    assert spending_reasons(**{**none, "words": "bookmark this page", "address": "https://shop.example/basket"}) == []

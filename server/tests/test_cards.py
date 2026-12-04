"""One-time cards (contract 0.11, Buying; cards.py): a card for each approved purchase, and matching its charge.

The checkout is test_browser's fake browser, the card service is ``FakeIssuer`` (one charge per card, nothing past the
limit, nothing once closed), and the shop charges the card when June presses its order button. Everything else is
real: the proposal, the gate and its caps, the stand-in that carries the number to the checkout.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import logging
import os
import re
from decimal import Decimal
from types import SimpleNamespace

import httpx2
import pytest

from june_server import cards as cards_module
from june_server.cards import CardError, Cards, CardSecret, CardVault, FakeIssuer, PrivacyIssuer, same_shop
from june_server.config import ActionSettings, CardSettings
from june_server.sentinel import Sentinel
from test_browser import approve, browsing, tool  # noqa: F401 (browsing is a fixture)

NUMBER = "4111" + "1111" * 3  # a well-known test number, built here
SHOP = "https://lamps.example/checkout"
KEY = "test-" + "key-" + "0" * 8


@pytest.fixture
def shop(browsing):
    """A checkout on lamps.example and a card service. When June presses Place order, the shop charges whatever
    card went in, for ``charges`` (the page's own total unless a test changes it)."""
    client, june, fake = browsing
    issuer = FakeIssuer(NUMBER)
    june.cards = Cards(june.settings.server.data_dir, issuer, on_change=june._card_changed, name="Sam Shopper")
    june.cards.on_extra = june._charged_more
    filled: list[str] = []
    fill, click = fake.fill_card, fake.click_marked
    how = SimpleNamespace(
        client=client, june=june, fake=fake, issuer=issuer, descriptor="LAMPS EXAMPLE CO", charges="", at_click=True, at_fill=False,
        settled=True,
    )

    async def fill_card(card: dict, origin: str, may=None) -> str:
        filled.append(card["number"])
        if how.at_fill:  # a shop that checks the card as it goes in
            how.early = issuer.charge(card["number"], how.descriptor, "1.00")
        return await fill(card, origin, may=may)

    async def click_marked(pin: str) -> bool:
        done = await click(pin)
        if done and filled and how.at_click:
            issuer.charge(filled[-1], how.descriptor, how.charges or fake.total, settled=how.settled)
        return done

    fake.fill_card, fake.click_marked = fill_card, click_marked
    return how


def buy(client, june, amount="42.50"):
    tool(client, june, "browser_open", url=SHOP)
    result, line, _, proposal = tool(client, june, "browser_pay", ref="e2", amount=amount, currency="USD", why="Two lamps")
    return result, line, proposal


def everything_kept(client, june) -> str:
    """What the app, the chat and the disk hold: every file under the data folder, every route the app reads."""
    texts = [json.dumps([client.get(path).json() for path in ("/v1/chat/messages", "/v1/proposals", "/v1/today")])]
    for folder, _, files in os.walk(june.settings.server.data_dir):
        for name in files:
            try:
                texts.append(open(os.path.join(folder, name), encoding="utf-8", errors="replace").read())
            except OSError:
                pass
    return "\n".join(texts)


# --- one card, one purchase ---------------------------------------------------------------------


def test_an_approved_purchase_gets_its_own_card_capped_at_its_total_and_closed_after_the_charge(shop, caplog):
    caplog.set_level(logging.DEBUG)
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    result, line, proposal = buy(client, june)
    assert proposal.pays_from == "One-time card from Test issuer, up to 42.50 USD, for lamps.example"
    assert "One-time card from Test issuer, up to 42.50 USD" in june.proposals.content(proposal.id)  # what pays is signed
    assert (proposal.payment.method, proposal.payment.merchant, proposal.payment.limit.amount) == ("one_time_card", "lamps.example", "42.50")
    assert issuer.made == [] and fake.cards_filled == []  # nothing until they approve
    done = approve(client, proposal)
    assert done["status"] == "done", done
    assert done["result"] == "Placed the order on lamps.example with a one-time card ending 1111. Look for the confirmation."
    assert [limit for limit, _ in issuer.made] == [Decimal("42.50")]
    assert re.fullmatch(r"June: lamps\.example #[0-9a-f]{8}", issuer.made[0][1])  # the shop, and a mark for finding the card again
    assert [origin for _, origin in fake.cards_filled] == ["https://lamps.example"] and fake.clicked == ["e2"]
    assert fake.cards_filled[0][0]["name"] == "Sam Shopper"  # the owner's name, for a checkout that asks
    card = june.cards.all()[0]
    assert (card.status, card.receipt, card.charged, card.closed, card.limit) == ("used", "matched", "42.50", True, "42.50")
    assert issuer.closed == ["tok_1"] and len(june.cards.vault) == 0
    payment = client.get(f"/v1/proposals/{proposal.id}").json()["payment"]
    assert payment["card"]["last4"] == "1111" and payment["card"]["status"] == "used"
    assert payment["charged"] == {"amount": "42.50", "currency": "USD"} and payment["receipt"]["status"] == "matched"
    # The number went into the checkout and nowhere else: not the model, the chat, a proposal, the log or any file.
    seen = everything_kept(client, june) + json.dumps([result, line.summary, done]) + caplog.text
    assert NUMBER not in seen and "1111" in seen
    checkout = [entry for entry in june.gate.sentinel.tail(100) if entry.get("kind") == "browser.checkout"]
    assert [entry.get("result") for entry in checkout if entry["ev"] == "result"] == ["card ending 1111", "filled", "ok"]


def test_paying_with_a_one_time_card_still_asks_and_holds_to_the_caps(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    june.settings = dataclasses.replace(june.settings, actions=ActionSettings(daily_spending_cap="100", per_purchase_cap="40"))
    june.gate.sentinel = Sentinel.from_settings(june.settings, external_spent=june.proposals.spent_today)
    result, _, proposal = buy(client, june)
    assert proposal is None and issuer.made == []
    assert "42.50" in result or "cap" in result.lower() or "limit" in result.lower()
    _, _, proposal = buy(client, june, amount="39.00")
    assert proposal is not None and proposal.status == "waiting"  # within the caps it still asks: no card yet
    assert issuer.made == []


def test_a_shop_that_asks_for_more_than_approved_is_declined_and_the_card_closed(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.charges = "47.00"  # the page said 42.50; at the press of the button the shop asks for more
    _, _, proposal = buy(client, june)
    done = approve(client, proposal)
    assert done["status"] == "failed"
    assert done["result"] == "lamps.example asked for more than the 42.50 USD you approved, so the card declined it. June closed the card."
    card = june.cards.all()[0]
    assert (card.status, card.receipt, card.closed, card.charged) == ("declined", "differs", True, "")
    assert "asked for 47.00 USD, more than the 42.50 USD you approved" in card.why
    assert done["payment"]["card"]["status"] == "declined"
    today = [c for c in client.get("/v1/today").json()["cards"] if c["id"] == f"card_{card.id}"]
    assert today and today[0]["kind"] == "money" and "more than the 42.50 USD you approved" in today[0]["title"]
    assert june.gate.sentinel.spent_today() == Decimal("42.50")  # the approved total was counted; nothing more was charged


def test_a_charge_that_differs_closes_the_card_and_puts_a_card_on_today(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.charges = "41.90"
    _, _, proposal = buy(client, june)
    done = approve(client, proposal)
    assert done["status"] == "done"
    card = june.cards.all()[0]
    assert (card.receipt, card.charged, card.limit, card.closed) == ("differs", "41.90", "42.50", True)
    today = [c for c in client.get("/v1/today").json()["cards"] if c["id"] == f"card_{card.id}"]
    assert today[0]["title"] == "LAMPS EXAMPLE CO charged 41.90 USD, you approved 42.50 USD"
    assert "June closed the one-time card ending 1111" in today[0]["body"]


def test_a_charge_is_watched_until_it_settles_and_more_than_approved_counts(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.settled = False  # only authorized at the order: the shop settles it later, a little higher
    _, _, proposal = buy(client, june)
    assert approve(client, proposal)["status"] == "done"
    card = june.cards.all()[0]
    assert (card.receipt, card.settled, card.done) == ("matched", False, False)  # still watched
    issuer.settle("42.90")
    client.portal.call(june.cards.check)
    assert (card.receipt, card.charged, card.settled, card.done) == ("differs", "42.90", True, True)
    assert [c["title"] for c in client.get("/v1/today").json()["cards"] if c["id"] == f"card_{card.id}"] == [
        "LAMPS EXAMPLE CO charged 42.90 USD, you approved 42.50 USD",
    ]
    assert june.gate.sentinel.spent_today() == Decimal("42.90")  # the 40 cents over count too


def test_a_warning_on_today_goes_when_the_charge_settles_at_what_was_approved_or_is_taken_back(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.settled, shop.charges = False, "41.90"  # authorized low at first

    def warned(card) -> bool:
        return any(c["id"] == f"card_{card.id}" for c in client.get("/v1/today").json()["cards"])

    _, _, proposal = buy(client, june)
    assert approve(client, proposal)["status"] == "done"
    card = june.cards.all()[0]
    assert card.receipt == "differs" and warned(card)
    issuer.settle("42.50")  # settles at what was approved
    client.portal.call(june.cards.check)
    assert card.receipt == "matched" and not warned(card)

    shop.charges = "41.90"
    _, _, second = buy(client, june)
    assert approve(client, second)["status"] == "done"
    other = june.cards.for_proposal(second.id)
    assert other.receipt == "differs" and warned(other)
    issuer.void()
    client.portal.call(june.cards.check)
    assert other.receipt == "none" and not warned(other)


def test_a_charge_the_shop_takes_back_leaves_nothing_charged(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.settled = False
    _, _, proposal = buy(client, june)
    assert approve(client, proposal)["status"] == "done"
    issuer.void()
    client.portal.call(june.cards.check)
    card = june.cards.all()[0]
    assert (card.charged, card.receipt, card.why, card.done) == ("", "none", "the shop took the charge back", True)
    assert client.get(f"/v1/proposals/{proposal.id}").json()["payment"]["receipt"]["status"] == "none"


def test_a_card_cannot_be_charged_before_june_presses_the_order_button(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.at_fill = True
    _, _, proposal = buy(client, june)
    assert approve(client, proposal)["status"] == "done"
    assert shop.early is False  # the shop's try as the number went in was declined: the card was still paused
    card = june.cards.all()[0]
    assert (card.status, card.receipt, card.charged) == ("used", "matched", "42.50")  # and the order's charge went through


def test_a_decline_seen_after_the_order_fails_the_purchase(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.at_click = False  # the shop charges a little later
    _, _, proposal = buy(client, june)
    assert approve(client, proposal)["status"] == "done"
    issuer.charge(NUMBER, "LAMPS EXAMPLE CO", "99.00")
    client.portal.call(june.cards.check)
    after = client.get(f"/v1/proposals/{proposal.id}").json()
    assert after["status"] == "failed"
    assert after["result"] == "LAMPS EXAMPLE CO asked for 99.00 USD, more than the 42.50 USD you approved. June closed the card."
    assert after["payment"]["card"]["status"] == "declined"


def test_a_charge_from_another_shop_differs(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    shop.descriptor = "SOMEWHERE ELSE LLC"
    _, _, proposal = buy(client, june)
    assert approve(client, proposal)["status"] == "done"
    card = june.cards.all()[0]
    assert card.receipt == "differs" and card.why == "the charge came from SOMEWHERE ELSE LLC, not lamps.example"


def test_a_purchase_that_stops_before_the_order_closes_its_card(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    fill = fake.fill_card

    async def fill_and_raise_the_total(card, origin, may=None):
        fake.total = "49.00"  # the card brought shipping with it
        return await fill(card, origin, may=may)

    fake.fill_card = fill_and_raise_the_total
    _, _, proposal = buy(client, june)
    done = approve(client, proposal)
    assert done["status"] == "failed" and "The total changed after the card went in" in done["result"]
    card = june.cards.all()[0]
    assert (card.status, card.receipt, card.closed) == ("closed", "none", True) and fake.clicked == []
    assert issuer.cards["tok_1"]["charges"] == [] and len(june.cards.vault) == 0


def test_a_total_that_changed_since_the_ok_makes_no_card(shop):
    client, june, fake, issuer = shop.client, shop.june, shop.fake, shop.issuer
    _, _, proposal = buy(client, june)
    fake.total = "52.00"
    done = approve(client, proposal)
    assert done["status"] == "failed" and "isn't 42.50 USD anymore" in done["result"]
    assert issuer.made == [] and june.cards.all() == []


def test_with_no_card_service_a_saved_card_or_the_owner_pays_as_before(browsing):
    client, june, fake = browsing
    assert not june.cards.ready()
    result, _, proposal = buy(client, june)
    assert proposal is None and "checkout is theirs" in result


# --- the parts ----------------------------------------------------------------------------------


def test_a_stand_in_gives_the_number_once_and_only_to_its_site():
    vault = CardVault()
    secret = CardSecret(NUMBER, "123", "12", "2030")
    assert NUMBER not in repr(secret) and NUMBER not in str(secret)
    first = vault.hold(secret, "https://lamps.example")
    assert first.startswith("june-card-") and NUMBER not in first
    assert vault.redeem(first, "https://collect.example") is None
    assert vault.redeem(first, "https://lamps.example") is None  # tried on the wrong site: gone for good
    second = vault.hold(CardSecret(NUMBER, "123", "12", "2030"), "https://lamps.example")
    assert vault.redeem(second, "https://lamps.example")["number"] == NUMBER
    assert vault.redeem(second, "https://lamps.example") is None and len(vault) == 0


def test_a_card_nobody_charged_is_closed_after_its_hour(tmp_path):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer, close_after=0.0)

    async def go():
        card, stand_in = await cards.issue("prop_1", "6.75", "USD", "cafe.example", "https://cafe.example")
        cards.placed(card.id)
        await cards.check()
        return card

    card = asyncio.run(go())
    assert (card.receipt, card.closed) == ("none", True) and issuer.closed == ["tok_1"]
    kept = json.loads((tmp_path / "cards.json").read_text())
    assert kept[0]["last4"] == "1111" and NUMBER not in json.dumps(kept)
    assert oct((tmp_path / "cards.json").stat().st_mode & 0o777) == "0o600"
    again = Cards(tmp_path, issuer)  # kept across a restart, and not looked at again
    assert again.get(card.id).done and asyncio.run(again.check()) == []


def test_a_charge_outside_the_cards_hour_differs(tmp_path):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)

    async def go():
        card, stand_in = await cards.issue("prop_1", "6.75", "USD", "cafe-rouge.example", "https://cafe-rouge.example")
        await cards.open(card.id)
        later = dt.datetime.fromisoformat(card.closes_at) + dt.timedelta(hours=3)
        issuer.charge(NUMBER, "CAFE ROUGE", "6.75", at=later)
        await cards.check()
        return card

    card = asyncio.run(go())
    assert card.receipt == "differs" and "outside the hour the card was open" in card.why and card.closed


def test_a_close_that_failed_is_tried_again(tmp_path):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer, close_after=0.0)

    close, tries = issuer.close, []

    async def flaky(token):
        tries.append(token)
        if len(tries) == 1:
            raise CardError("Test issuer didn't answer (ConnectError).")
        await close(token)

    issuer.close = flaky

    async def go():
        card, _ = await cards.issue("prop_1", "6.75", "USD", "cafe.example", "https://cafe.example")
        cards.placed(card.id)
        await cards.check()  # nobody charged it in its time: closing it fails
        first = (card.closed, card.receipt, card.done)
        await cards.check()  # the next look tries again
        return first, card

    first, card = asyncio.run(go())
    assert first == (False, "none", False)
    assert (card.closed, card.done) == (True, True) and issuer.closed == ["tok_1"] and len(tries) == 2


def test_a_card_service_that_makes_a_higher_limit_than_approved_is_refused(tmp_path):
    issuer = FakeIssuer(NUMBER)
    create = issuer.create

    async def more(limit, memo):
        return await create(limit + 1, memo)

    issuer.create = more
    cards = Cards(tmp_path, issuer)
    with pytest.raises(CardError) as refused:
        asyncio.run(cards.issue("prop_1", "6.75", "USD", "cafe.example", "https://cafe.example"))
    assert "higher limit than approved" in str(refused.value) and issuer.closed == ["tok_1"] and cards.all() == []


def test_a_shop_name_is_matched_loosely_and_only_on_what_names_the_shop():
    assert same_shop("cafe-rouge.example", "SQ *CAFE ROUGE NEW YORK")
    assert same_shop("order.bluebottle.example", "BLUEBOTTLE 1234")
    assert not same_shop("cafe-rouge.example", "AMZN MKTP US")
    assert same_shop("shop.example", "ANYTHING")  # nothing in the host names the shop: it can't be told apart


def test_the_privacy_issuer_speaks_its_documented_api():
    asked: list[httpx2.Request] = []
    pan = {"pan": NUMBER, "cvv": "123", "exp_month": "12", "exp_year": "2030"}

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx2.Response(200, json={"token": "c-1", "last_four": "1111", "spend_limit": body["spend_limit"], **pan})
        if request.method == "PATCH":
            return httpx2.Response(200, json={"token": "c-1", "state": json.loads(request.content)["state"]})
        return httpx2.Response(200, json={"data": [
            {"token": "t-1", "amount": -4250, "result": "APPROVED", "status": "PENDING", "created": "2026-12-03T10:00:00Z", "merchant": {"descriptor": "LAMPS  EXAMPLE"}},
            {"token": "t-2", "amount": -9000, "result": "USER_TRANSACTION_LIMIT", "status": "DECLINED", "created": "2026-12-03T10:01:00Z", "merchant": {"descriptor": "LAMPS"}},
            {"token": "t-3", "amount": -100, "result": "APPROVED", "status": "VOIDED", "created": "2026-12-03T10:02:00Z", "merchant": {}},
            {"token": "t-4", "amount": -100, "result": "APPROVED", "status": "SETTLED", "created": "2026-12-03T10:03:00Z", "merchant": {}},
        ]})  # fmt: skip

    issuer = PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(answer))

    async def go():
        made = await issuer.create(Decimal("42.50"), "June: lamps.example")
        await issuer.open(made.token)
        await issuer.close(made.token)
        return made, await issuer.charges(made.token)

    made, charges = asyncio.run(go())
    assert (made.token, made.last4, made.limit) == ("c-1", "1111", Decimal("42.50"))  # exactly the approved total
    assert made.secret.details()["number"] == NUMBER and NUMBER not in repr(made)
    created, opened, close, listed = asked
    assert all(request.headers["authorization"] == f"api-key {KEY}" for request in asked)
    assert (created.method, created.url.path, json.loads(created.content)) == (
        "POST", "/v1/cards", {"type": "SINGLE_USE", "spend_limit": 4250, "spend_limit_duration": "TRANSACTION", "memo": "June: lamps.example", "state": "PAUSED"},
    )  # fmt: skip
    assert (opened.method, opened.url.path, json.loads(opened.content)) == ("PATCH", "/v1/cards/c-1", {"state": "OPEN"})
    assert (close.method, close.url.path, json.loads(close.content)) == ("PATCH", "/v1/cards/c-1", {"state": "CLOSED"})
    assert (listed.method, listed.url.path, listed.url.params["card_token"]) == ("GET", "/v1/transactions", "c-1")
    assert [(c.amount, c.merchant, c.approved, c.why, c.settled) for c in charges] == [
        (Decimal("42.50"), "LAMPS EXAMPLE", True, "", False), (Decimal("90"), "LAMPS", False, "user_transaction_limit", False),
        (Decimal("1"), "", True, "", True),
    ]


def test_a_card_service_that_wants_whole_dollars_is_never_given_more(tmp_path):
    asked: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        return httpx2.Response(400, json={"message": "spend_limit must be whole dollars"})

    cards = Cards(tmp_path, PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(answer)))
    with pytest.raises(CardError) as refused:
        asyncio.run(cards.issue("prop_1", "42.50", "USD", "lamps.example", "https://lamps.example"))
    assert "said no (400)" in str(refused.value) and len(asked) == 1 and cards.all() == []  # no second try, rounded up


def test_a_card_service_that_gives_no_number_has_its_card_closed_and_says_why():
    closed: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method == "PATCH":
            closed.append(request.url.path)
            return httpx2.Response(200, json={})
        return httpx2.Response(200, json={"token": "c-9", "last_four": "9999", "spend_limit": 700})

    issuer = PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(answer))
    with pytest.raises(CardError) as refused:
        asyncio.run(issuer.create(Decimal("7"), "June: x"))
    assert "didn't give the card's number" in str(refused.value) and closed == ["/v1/cards/c-9"]

    def broken(request):
        raise httpx2.ConnectError(f"failed to reach {request.url} with {KEY}")

    with pytest.raises(CardError) as down:
        asyncio.run(PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(broken)).charges("c-9"))
    assert KEY not in str(down.value) and "didn't answer" in str(down.value)


def test_the_config_names_the_service_and_its_key_file(settings, tmp_path):
    chosen = dataclasses.replace(settings, cards=CardSettings(issuer="privacy", api_key_file="secrets/card.key"))
    off = cards_module.from_settings(chosen)
    assert not off.ready() and off.why_none == "The card service key file card.key can't be read."
    key = chosen.server.data_dir / "secrets" / "card.key"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(KEY + "\n")
    key.chmod(0o644)
    assert "can be read by other people" in cards_module.from_settings(chosen).why_none
    key.chmod(0o600)
    ready = cards_module.from_settings(chosen)
    assert ready.ready() and ready.issuer.name == "Privacy.com" and ready.issuer.base_url == cards_module.PRIVACY
    with pytest.raises(ValueError):
        CardSettings(issuer="somebank")
    with pytest.raises(ValueError):
        CardSettings(issuer="privacy", base_url="http://plain.example")

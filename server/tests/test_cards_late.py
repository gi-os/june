"""A one-time card the card service makes after June stopped waiting for it is closed.

June waits 30 seconds for the service to answer a request for a card. A service that is slower makes the card anyway,
paused and with a limit equal to the approved total, and June never heard of it: nothing closed it. A restart in the
middle of the request does the same. Now each request leaves a note with a mark that is also in the card's memo, and
``Cards.sweep`` (every two minutes, and once as the server starts) looks for the unclosed card with that mark and
closes it. A card June has a record of, and a request that is still waiting for its answer, are left alone.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from decimal import Decimal

import httpx2
import pytest

from june_server import cards as cards_module
from june_server.cards import CardError, Cards, FakeIssuer, OneTimeCard, PrivacyIssuer
from helpers import until
from test_browser import approve, browsing  # noqa: F401 (browsing is a fixture the shop needs)
from test_cards import KEY, NUMBER, buy, shop  # noqa: F401 (shop is a fixture)

pytestmark = pytest.mark.timeout(30)  # a request that hangs fails here in seconds, not in a minute


async def issue(cards: Cards, amount="42.50", merchant="lamps.example"):
    return await cards.issue("prop_1", amount, "USD", merchant, f"https://{merchant}")


def pending_file(path) -> dict:
    return json.loads((path / "cards-pending.json").read_text(encoding="utf-8"))


def test_a_card_made_after_june_stopped_waiting_is_closed(tmp_path):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)

    async def go():
        issuer.lose_answer = True  # the service takes too long, then makes the card
        with pytest.raises(CardError) as lost:
            await issue(cards)
        assert "didn't answer" in str(lost.value)
        assert issuer.cards["tok_1"]["state"] == "PAUSED" and cards.all() == []  # it exists, and June has no record of it
        assert len(pending_file(tmp_path)) == 1  # but she kept a note of the request
        await cards.sweep()

    asyncio.run(go())
    assert issuer.cards["tok_1"]["state"] == "CLOSED" and issuer.closed == ["tok_1"]
    assert pending_file(tmp_path) == {}  # closed: nothing left to look for
    assert oct((tmp_path / "cards-pending.json").stat().st_mode & 0o777) == "0o600"


def test_a_card_made_while_june_was_down_is_closed_after_the_restart(tmp_path):
    issuer = FakeIssuer(NUMBER)
    make = issuer.create

    async def slow(limit, memo):
        made = await make(limit, memo)  # the service makes the card ...
        await asyncio.sleep(60)  # ... and takes its time to say so
        return made

    issuer.create = slow

    async def first_run():
        cards = Cards(tmp_path, issuer)
        waiting = asyncio.create_task(issue(cards))
        while not issuer.cards:
            await asyncio.sleep(0.01)
        waiting.cancel()  # the server stops while June waits
        with pytest.raises(asyncio.CancelledError):
            await waiting

    asyncio.run(first_run())
    assert issuer.cards["tok_1"]["state"] == "PAUSED"

    async def second_run():
        again = Cards(tmp_path, issuer)  # the server is back; the note was kept
        assert again.all() == [] and len(again._pending) == 1
        await again.sweep()
        return again

    again = asyncio.run(second_run())
    assert issuer.cards["tok_1"]["state"] == "CLOSED" and again._pending == {} and pending_file(tmp_path) == {}


def test_a_request_still_waiting_for_its_answer_is_left_alone_and_its_card_is_kept(tmp_path):
    issuer = FakeIssuer(NUMBER)
    make, answer = issuer.create, asyncio.Event()

    async def held(limit, memo):
        made = await make(limit, memo)
        await answer.wait()
        return made

    issuer.create = held

    async def go():
        cards = Cards(tmp_path, issuer)
        waiting = asyncio.create_task(issue(cards))
        while not issuer.cards:
            await asyncio.sleep(0.01)
        await cards.sweep()  # the card exists at the service, but June is still waiting for the answer about it
        assert issuer.cards["tok_1"]["state"] == "PAUSED"
        answer.set()
        card, _ = await waiting
        await cards.sweep()
        return cards, card

    cards, card = asyncio.run(go())
    assert issuer.cards["tok_1"]["state"] == "PAUSED" and cards.all() == [card]  # recorded, and not closed
    assert cards._pending == {} and pending_file(tmp_path) == {}


def test_a_card_june_has_a_record_of_is_never_closed_by_the_sweep(tmp_path):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)

    async def go():
        issuer.lose_answer = True
        with pytest.raises(CardError):
            await issue(cards)
        cards._items["otc_known"] = OneTimeCard(  # the same card, as if June had a record of it
            id="otc_known", proposal_id="prop_1", issuer=issuer.name, token="tok_1", last4="1111", merchant="lamps.example",
            origin="https://lamps.example", approved="42.50", limit="42.50", currency="USD", made_at=dt.datetime.now(dt.UTC).isoformat(),
            closes_at=dt.datetime.now(dt.UTC).isoformat(),
        )
        await cards.sweep()

    asyncio.run(go())
    assert issuer.cards["tok_1"]["state"] == "PAUSED" and issuer.closed == []
    assert cards._pending == {}  # looked after as any other card from here


def test_a_look_or_a_close_that_fails_is_tried_again(tmp_path):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)
    close, tries = issuer.close, []

    async def flaky(token):
        tries.append(token)
        if len(tries) == 1:
            raise CardError("Test issuer didn't answer (ConnectError).")
        await close(token)

    issuer.close = flaky

    async def go():
        issuer.lose_answer = True
        with pytest.raises(CardError):
            await issue(cards)
        issuer.fail = "Test issuer didn't answer (ConnectError)."  # the look itself fails
        await cards.sweep()
        first = (issuer.cards["tok_1"]["state"], len(cards._pending), tries[:])
        await cards.sweep()  # the look works, the close fails
        second = (issuer.cards["tok_1"]["state"], len(cards._pending), tries[:])
        await cards.sweep()  # both work
        return first, second

    first, second = asyncio.run(go())
    assert first == ("PAUSED", 1, []) and second == ("PAUSED", 1, ["tok_1"])
    assert issuer.cards["tok_1"]["state"] == "CLOSED" and cards._pending == {}


def test_a_note_ends_when_no_card_showed_in_an_hour(tmp_path, monkeypatch):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)

    async def go():
        issuer.lose_answer = True
        with pytest.raises(CardError):
            await issue(cards)
        issuer.cards.clear()  # the service never made a card after all
        await cards.sweep()
        kept = len(cards._pending)
        real = cards_module.clock.now
        monkeypatch.setattr(cards_module.clock, "now", lambda: real() + dt.timedelta(hours=2))
        await cards.sweep()
        return kept

    assert asyncio.run(go()) == 1  # kept while it might still show
    assert cards._pending == {} and pending_file(tmp_path) == {}


def test_a_refusal_leaves_no_note_and_a_server_error_does(tmp_path):
    answers = {"POST": 400}

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            return httpx2.Response(answers["POST"], json={"message": "no"})
        return httpx2.Response(200, json={"data": [], "total_pages": 1})

    cards = Cards(tmp_path, PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(answer)))
    with pytest.raises(CardError):
        asyncio.run(issue(cards))
    assert cards._pending == {}  # a 400 made no card: nothing to look for
    answers["POST"] = 500
    with pytest.raises(CardError) as down:
        asyncio.run(issue(cards))
    assert str(down.value) == "Privacy.com had a problem on its side (500)."  # not "said no": the service didn't refuse anything
    assert len(cards._pending) == 1  # a server error may have made one
    asyncio.run(cards.sweep())
    assert len(cards._pending) == 1  # none showed yet: June keeps looking for an hour


def test_a_slow_card_service_that_makes_the_card_late_has_it_closed(tmp_path):
    """The audit's own case, with the real service's request shapes: the answer comes after June gave up."""
    service: dict[str, dict] = {}

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            body = json.loads(request.content)
            service["c-1"] = {"token": "c-1", "memo": body["memo"], "state": body["state"], "spend_limit": body["spend_limit"]}
            raise httpx2.ReadTimeout("the service took 40 seconds")
        if request.method == "PATCH":
            service[request.url.path.rsplit("/", 1)[1]]["state"] = json.loads(request.content)["state"]
            return httpx2.Response(200, json={})
        return httpx2.Response(200, json={"data": list(service.values()), "total_pages": 1})

    cards = Cards(tmp_path, PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(answer)))
    with pytest.raises(CardError) as slow:
        asyncio.run(issue(cards))
    assert str(slow.value) == "Privacy.com didn't answer (ReadTimeout)."
    assert service["c-1"]["state"] == "PAUSED" and service["c-1"]["spend_limit"] == 4250 and cards.all() == []
    asyncio.run(cards.sweep())
    assert service["c-1"]["state"] == "CLOSED" and cards._pending == {}


def test_the_privacy_issuer_lists_cards_to_find_the_one_with_a_mark():
    asked: list[dict] = []
    pages = {
        "1": [
            {"token": "c-1", "memo": "June: lamps.example #aaaa1111", "state": "PAUSED"},
            {"token": "c-2", "memo": "June: lamps.example #bbbb2222", "state": "PAUSED"},
        ],
        "2": [
            {"token": "c-3", "memo": "June: lamps.example #aaaa1111", "state": "CLOSED"},
            {"token": "c-4", "memo": "June: other.example #aaaa1111", "state": "OPEN"},
        ],
    }

    def answer(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET" and request.url.path == "/v1/cards"
        asked.append(dict(request.url.params))
        page = request.url.params["page"]
        return httpx2.Response(200, json={"data": pages[page], "page": int(page), "total_pages": 2})

    issuer = PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(answer))
    found = asyncio.run(issuer.find("#aaaa1111", dt.datetime(2026, 12, 3, 10, 0, tzinfo=dt.UTC)))
    assert found == ["c-1", "c-4"]  # c-2 has another mark, c-3 is closed already
    assert asked == [{"begin": "2026-12-03", "page": "1", "page_size": "50"}, {"begin": "2026-12-03", "page": "2", "page_size": "50"}]


def test_a_card_is_named_for_its_shop_with_a_mark_and_the_name_always_fits(tmp_path):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)
    long_name = "a" * 100 + ".example"

    async def go():
        await issue(cards)
        await issue(cards, "6.75", long_name)

    asyncio.run(go())
    first, second = (memo for _, memo in issuer.made)
    assert re.fullmatch(r"June: lamps\.example #[0-9a-f]{8}", first)
    assert re.fullmatch(r"June: a{40} #[0-9a-f]{8}", second) and len(second) <= 60
    assert first.rsplit(" ", 1)[1] != second.rsplit(" ", 1)[1]  # a mark for each request
    assert [limit for limit, _ in issuer.made] == [Decimal("42.50"), Decimal("6.75")]


def test_a_purchase_whose_card_came_late_has_the_card_closed_by_the_cards_own_look(shop, monkeypatch):
    """Through a purchase and the loop that runs while the server is up: the card is closed without anyone calling for it."""
    client, june, issuer = shop.client, shop.june, shop.issuer
    make = issuer.create

    async def lost(limit, memo):
        await make(limit, memo)  # the service makes the card ...
        raise CardError("Test issuer didn't answer (ReadTimeout).")  # ... after June gave up

    issuer.create = lost
    _, _, proposal = buy(client, june)
    done = approve(client, proposal)
    assert done["status"] == "failed"
    assert done["result"] == "Test issuer didn't answer (ReadTimeout). Nothing was paid: check out in the browser."
    assert issuer.cards["tok_1"]["state"] == "PAUSED" and june.cards.all() == [] and shop.fake.clicked == []
    monkeypatch.setattr(cards_module, "CHECK_EVERY", 0.05)
    client.portal.call(june.cards.start)
    try:
        until(lambda: issuer.cards["tok_1"]["state"] == "CLOSED", seconds=10)
    finally:
        client.portal.call(june.cards.stop)
    assert issuer.closed == ["tok_1"]


def test_a_request_answered_while_an_earlier_note_is_being_looked_up_is_not_closed(tmp_path):
    """The sweep began with a request still waiting for its answer. A slow look at an earlier note must not end with the card
    of that request, answered meanwhile and recorded, closed as if it were one June never heard of."""
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)
    find, make = issuer.find, issuer.create
    looking, go, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow_find(mark, since):
        looking.set()
        await go.wait()  # the look at the first note takes a while
        return await find(mark, since)

    async def held(limit, memo):
        made = await make(limit, memo)  # the service has made the card ...
        await release.wait()  # ... and its answer is on its way
        return made

    async def scenario():
        issuer.lose_answer = True
        with pytest.raises(CardError):
            await issue(cards)  # a stale note first: tok_1 exists and nobody knows it
        issuer.create = held
        waiting = asyncio.create_task(issue(cards, "6.75", "cafe.example"))  # a second request, in flight: tok_2
        while "tok_2" not in issuer.cards:
            await asyncio.sleep(0.01)
        issuer.find = slow_find
        sweeping = asyncio.create_task(cards.sweep())  # it starts with both notes, the second still waiting for its answer
        await looking.wait()
        release.set()  # the second answer comes while the first note is being looked up: its card is recorded
        card, _ = await waiting
        go.set()
        await sweeping
        return card

    card = asyncio.run(scenario())
    assert issuer.cards["tok_1"]["state"] == "CLOSED" and issuer.closed == ["tok_1"]  # the stale one
    assert issuer.cards[card.token]["state"] == "PAUSED" and cards.all() == [card] and cards._pending == {}  # June's own, left alone


def test_an_odd_mark_in_the_notes_never_matches_the_accounts_cards(tmp_path):
    (tmp_path / "cards-pending.json").write_text(json.dumps({"": "2026-12-03T10:00:00+00:00", "#zz": "2026-12-03T10:00:00+00:00"}))
    issuer = FakeIssuer(NUMBER)
    issuer.cards["tok_mine"] = {"limit": Decimal("5"), "state": "PAUSED", "charges": [], "memo": "June: somewhere #00000000"}
    cards = Cards(tmp_path, issuer)
    assert cards._pending == {}  # neither is a mark
    asyncio.run(cards.sweep())
    assert issuer.cards["tok_mine"]["state"] == "PAUSED"
    answers: list = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        answers.append(request)
        return httpx2.Response(200, json={"data": [{"token": "c-1", "memo": "June: anything", "state": "OPEN"}], "total_pages": 1})

    service = PrivacyIssuer(lambda: KEY, transport=httpx2.MockTransport(answer))
    assert asyncio.run(service.find("", dt.datetime(2026, 12, 3, 10, 0, tzinfo=dt.UTC))) == [] and answers == []  # not even asked


def test_a_note_whose_look_keeps_failing_ends_after_a_day(tmp_path, monkeypatch):
    issuer = FakeIssuer(NUMBER)
    cards = Cards(tmp_path, issuer)
    told: list[int] = []
    cards.on_unconfirmed = lambda: told.append(1)

    async def go():
        issuer.lose_answer = True
        with pytest.raises(CardError):
            await issue(cards)
        down = issuer.find

        async def broken(mark, since):
            raise CardError("Test issuer didn't answer (ConnectError).")

        issuer.find = broken
        await cards.sweep()
        kept = len(cards._pending)
        assert told == []  # nothing is said while it might still be looked for
        real = cards_module.clock.now
        monkeypatch.setattr(cards_module.clock, "now", lambda: real() + dt.timedelta(hours=25))
        await cards.sweep()
        return kept

    assert asyncio.run(go()) == 1  # kept while it might still be looked for
    assert cards._pending == {}
    assert told == [1]  # and when it ends without an answer, that is said, once


def test_june_tells_you_when_she_gives_up_confirming_that_a_late_card_was_closed(browsing, monkeypatch):
    client, june, fake = browsing
    issuer = FakeIssuer(NUMBER)
    june.cards.issuer = issuer

    async def go():
        issuer.lose_answer = True
        with pytest.raises(CardError):
            await issue(june.cards)

        async def broken(mark, since):
            raise CardError("Test issuer did not answer (ConnectError).")

        issuer.find = broken
        real = cards_module.clock.now
        monkeypatch.setattr(cards_module.clock, "now", lambda: real() + dt.timedelta(hours=25))
        await june.cards.sweep()

    client.portal.call(go)
    said = [m["text"] for m in client.get("/v1/chat/messages").json() if m["role"] == "june"]
    assert said.count("June could not confirm that a one-time card was closed. Check it at your card service.") == 1

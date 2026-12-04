"""One-time cards (contract 0.11, Buying): a card made for one approved purchase, and checking what it was charged.

Without them June pays only by handing checkout to the owner, or with the owner's real saved card when they switch
that on. With a card issuer set up (``[cards]``, ``server/docs/one-time-cards.md``), each approved purchase gets a
card of its own:

- **One card, one purchase.** Only once the owner approves does June ask the issuer for a card: single use, its limit
  the approved total, closed after the charge or an hour unused. Single use locks it to one shop: the first shop that
  charges it is the only one that can. It is made paused, so nothing can charge it while June fills in the checkout
  and checks it again; it opens only when she presses the order button, after the gate held the cost
  (``gate.open_card_and_press``).
- **The number never reaches a model, a log or a record.** The issuer's answer goes into ``CardVault``, in memory
  only, which gives back a stand-in (``june-card-…``). The purchase holds the stand-in; the gate's hand
  (``gate.fill_one_time_card``) swaps it for the number at the moment it fills the checkout, on the origin the owner
  approved, once. What is kept (``cards.json``, the proposal, the gate's log) has the last four digits.
- **It is still a purchase.** It asks (``browser.checkout`` has an ask floor), and the day's and per-purchase caps
  hold. The card's limit is one more cap, held by the issuer.
- **The charge is matched to what was approved** (``Cards.check``): the amount, the shop and the time. A match is
  recorded as ``charged`` and the card is closed. A charge that differs closes the card and puts a card on Today. A
  card nobody charged within the hour is closed.
- **A card made after June stopped waiting is closed.** A service that answers a request for a card too late (or not
  before a restart) has made it all the same. Each request leaves a note with a mark that is also in the card's memo;
  ``Cards.sweep`` looks for the unclosed card with that mark and closes it.

The issuer is Privacy.com's card API (``PrivacyIssuer``), chosen because a person can get it on their own account:
cards of type ``SINGLE_USE`` with a ``spend_limit`` in cents, closed with ``PATCH``, and transactions listed by card.
``FakeIssuer`` stands in for it in tests, and behaves as the real one does at the edges that matter: one charge per
card, nothing past the limit, nothing once closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import json
import logging
import os
import re
import secrets
import tempfile
import threading
from collections.abc import Callable
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from . import clock

log = logging.getLogger("june.cards")

CLOSE_AFTER = 60 * 60.0  # seconds a card waits for its charge (contract 0.11: an hour)
SETTLE_WITHIN = dt.timedelta(days=3)  # a charge is watched until it settles or is taken back, at most this long
CHECK_EVERY = 120.0  # how often open cards are looked at
EARLY = dt.timedelta(minutes=5)  # a charge this much before the card was made is clock drift, not a mismatch
LATE = dt.timedelta(minutes=30)  # and this long after it closed, a charge that was authorized in time and posted later
STAND_IN = "june-card-"
FILE = "cards.json"
PENDING = "cards-pending.json"  # cards June asked the service for and may not have heard back about
LOOK_FOR = 60 * 60.0  # how long June keeps looking for a card whose answer she never got
MOST_PENDING = 50
MARK = re.compile(r"#[0-9a-f]{8}")  # what a request's mark looks like: the end of a card's memo
LOOK_AT_MOST = 24 * 60 * 60.0  # a note whose look keeps failing is dropped after a day, with a warning
MOST_PAGES = 10  # pages of cards the service lists, 50 a page, when she looks for one
MOST_KEPT = 500
PRIVACY = "https://api.privacy.com/v1"
PRIVACY_SANDBOX = "https://sandbox.privacy.com/v1"


class CardError(Exception):
    """A card couldn't be made, closed or looked at. The words are plain and never hold a number or a key.

    ``none_left`` says that the service made no card, or closed the one it made: there is nothing left to find. A failure
    without it (no answer in time, a server error) may have made a card that June never heard of."""

    def __init__(self, message: str = "", *, none_left: bool = False) -> None:
        super().__init__(message)
        self.none_left = none_left


# --- the number, kept in memory only ------------------------------------------------------------


class CardSecret:
    """A card's number, code and expiry. Never printed: ``repr`` and ``str`` say nothing, and it isn't JSON."""

    __slots__ = ("_details",)

    def __init__(self, number: str, code: str, exp_month: str, exp_year: str, name: str = "") -> None:
        self._details = {"number": number, "code": code, "exp_month": exp_month, "exp_year": exp_year, "name": name}

    def __repr__(self) -> str:
        return "CardSecret(…)"

    __str__ = __repr__

    def name(self, name: str) -> None:
        """The cardholder's name, for a checkout that asks for one, when the card service gives none."""
        if not self._details.get("name"):
            self._details["name"] = name

    def details(self) -> dict:
        """What a checkout's fields take (``browser.fill_card``): number, name, exp_month, exp_year, code."""
        return dict(self._details)

    def forget(self) -> None:
        self._details.clear()


class CardVault:
    """Card numbers held for the moment between the issuer and the checkout. Each one is behind a stand-in, bound to
    the one origin the owner approved, and given out once."""

    def __init__(self) -> None:
        self._held: dict[str, tuple[str, CardSecret]] = {}
        self._lock = threading.Lock()

    def hold(self, secret: CardSecret, origin: str) -> str:
        stand_in = STAND_IN + secrets.token_urlsafe(18)
        with self._lock:
            self._held[stand_in] = (origin, secret)
        return stand_in

    def redeem(self, stand_in: str, origin: str) -> dict | None:
        """The card's details, once, and only for ``origin``. None for a stand-in that is gone or bound elsewhere
        (and then it is gone too: a stand-in tried on the wrong site is never good again)."""
        with self._lock:
            held = self._held.pop(stand_in, None)
        if held is None:
            return None
        bound, secret = held
        try:
            return secret.details() if bound == origin else None
        finally:
            secret.forget()

    def drop(self, stand_in: str) -> None:
        with self._lock:
            held = self._held.pop(stand_in, None)
        if held is not None:
            held[1].forget()

    def __len__(self) -> int:
        return len(self._held)


# --- the issuer ----------------------------------------------------------------------------------


@dataclasses.dataclass
class Issued:
    """A new card, as the issuer gave it: its id there, its last four digits, its limit, and the number."""

    token: str
    last4: str
    limit: Decimal
    secret: CardSecret


@dataclasses.dataclass(frozen=True)
class Charge:
    """A charge the issuer reports on a card."""

    id: str
    amount: Decimal  # what was charged, positive, in the card's currency
    merchant: str  # the shop as the card network names it ("CAFE ROUGE NEW YORK")
    at: dt.datetime
    approved: bool  # False: the issuer declined it (over the limit, the card closed, used once already)
    why: str = ""  # the issuer's word for a decline
    settled: bool = True  # False while it is only an authorization: its amount can still change, or it can be taken back


class Issuer(Protocol):
    name: str
    currency: str

    async def create(self, limit: Decimal, memo: str) -> Issued: ...  # paused: nothing can charge it yet

    async def open(self, token: str) -> None: ...

    async def close(self, token: str) -> None: ...

    async def charges(self, token: str) -> list[Charge]: ...

    async def find(self, mark: str, since: dt.datetime) -> list[str]: ...  # cards not closed, made since then, whose memo ends with the mark


def cents(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value(rounding=ROUND_CEILING))


def _time(value: Any) -> dt.datetime:
    text = str(value or "").strip().replace("Z", "+00:00").replace(" ", "T", 1)
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError:
        return clock.now()
    return when if when.tzinfo else when.replace(tzinfo=dt.UTC)


class PrivacyIssuer:
    """Privacy.com's card API: ``POST /cards`` makes a ``SINGLE_USE`` card with a ``spend_limit`` in cents,
    ``PATCH /cards/{token}`` with ``state: CLOSED`` closes it, ``GET /transactions?card_token=`` lists its charges.
    Authorization is ``api-key <key>``. US dollars only."""

    name = "Privacy.com"
    currency = "USD"

    def __init__(self, key: Callable[[], str], base_url: str = PRIVACY, *, transport=None, seconds: float = 30.0) -> None:
        self._key = key  # read when needed, so a fixed key file counts without a restart
        self.base_url = base_url.rstrip("/")
        self._transport = transport  # tests pass a fake one
        self._seconds = seconds

    async def _call(self, method: str, path: str, *, body: dict | None = None, query: dict | None = None) -> Any:
        import httpx2

        try:
            key = self._key()
        except Exception as problem:  # the key file's own words: its name, never its contents
            raise CardError(str(problem)) from None
        headers = {"Authorization": f"api-key {key}", "Accept": "application/json"}
        options = {"transport": self._transport} if self._transport is not None else {}
        try:
            async with httpx2.AsyncClient(base_url=self.base_url, timeout=self._seconds, **options) as http:
                answer = await http.request(method, path, json=body, params=query, headers=headers)
        except Exception as problem:  # never its words: an error can quote the request
            raise CardError(f"{self.name} didn't answer ({type(problem).__name__}).") from None
        if answer.status_code == 401:
            raise CardError(f"{self.name} didn't accept the API key.", none_left=True)
        if answer.status_code == 429:
            raise CardError(f"{self.name} says June is asking too often. Try again in a minute.", none_left=True)
        if answer.status_code >= 500:  # a server error may have made a card, and is not the service saying no
            raise CardError(f"{self.name} had a problem on its side ({answer.status_code}).")
        if answer.status_code >= 400:  # a refusal made no card
            raise CardError(f"{self.name} said no ({answer.status_code}).", none_left=True)
        try:
            return answer.json()
        except ValueError:
            raise CardError(f"{self.name}'s answer couldn't be read.") from None

    async def create(self, limit: Decimal, memo: str) -> Issued:
        # The limit is exactly the approved total, never rounded up: a card service that wants whole dollars refuses
        # it, and the owner checks out by hand. Made paused: it opens only when June presses the order button.
        body = {"type": "SINGLE_USE", "spend_limit": cents(limit), "spend_limit_duration": "TRANSACTION", "memo": memo[:60], "state": "PAUSED"}
        card = await self._call("POST", "/cards", body=body)
        if not isinstance(card, dict) or not card.get("token"):
            raise CardError(f"{self.name}'s answer had no card in it.")
        number = "".join(ch for ch in str(card.get("pan") or "") if ch.isdigit())
        if len(number) < 12 or not card.get("cvv"):
            shut = await self._shut(str(card["token"]))
            raise CardError(f"{self.name} didn't give the card's number. The API key's plan may not include it.", none_left=shut)
        secret = CardSecret(number, str(card.get("cvv") or ""), str(card.get("exp_month") or ""), str(card.get("exp_year") or ""))
        made = Decimal(int(card.get("spend_limit") or body["spend_limit"])) / 100
        if made > limit:  # a limit above what was approved is a card June won't use
            shut = await self._shut(str(card["token"]))
            raise CardError(f"{self.name} made the card with a higher limit than approved, so June closed it.", none_left=shut)
        return Issued(str(card["token"]), str(card.get("last_four") or number[-4:])[-4:], made, secret)

    async def open(self, token: str) -> None:
        await self._call("PATCH", f"/cards/{token}", body={"state": "OPEN"})

    async def close(self, token: str) -> None:
        await self._call("PATCH", f"/cards/{token}", body={"state": "CLOSED"})

    async def _shut(self, token: str) -> bool:
        """Close a card June won't use. Whether it worked: when it didn't, the card is still there to find."""
        try:
            await self.close(token)
        except CardError:
            return False
        return True

    async def find(self, mark: str, since: dt.datetime) -> list[str]:
        """The cards made since ``since`` that are not closed and whose memo ends with ``mark``: the card of a request that
        June stopped waiting for, which the service may have made after all."""
        if not MARK.fullmatch(mark):
            return []  # a short or empty mark would match every card
        begin = (since - dt.timedelta(hours=1)).astimezone(dt.UTC).date().isoformat()
        found: list[str] = []
        for page in range(1, MOST_PAGES + 1):
            said = await self._call("GET", "/cards", query={"begin": begin, "page": page, "page_size": 50})
            if not isinstance(said, dict):
                break
            listed = said.get("data")
            for card in listed if isinstance(listed, list) else []:
                if not isinstance(card, dict) or not card.get("token"):
                    continue
                if str(card.get("memo") or "").endswith(mark) and str(card.get("state") or "").upper() != "CLOSED":
                    found.append(str(card["token"]))
            try:
                if page >= int(said.get("total_pages") or 1):
                    break
            except (TypeError, ValueError):
                break
        return found

    async def charges(self, token: str) -> list[Charge]:
        said = await self._call("GET", "/transactions", query={"card_token": token, "page_size": 50})
        found = []
        for item in (said or {}).get("data") or [] if isinstance(said, dict) else []:
            if not isinstance(item, dict):
                continue
            try:
                amount = abs(Decimal(int(item.get("amount") or 0))) / 100
            except (TypeError, ValueError, InvalidOperation):
                continue
            merchant = item.get("merchant") if isinstance(item.get("merchant"), dict) else {}
            result = str(item.get("result") or "")
            status = str(item.get("status") or "").upper()
            if status == "VOIDED":
                continue  # taken back: nothing was charged
            found.append(Charge(
                str(item.get("token") or ""), amount, " ".join(str(merchant.get("descriptor") or "").split())[:80],
                _time(item.get("created")), result == "APPROVED", "" if result == "APPROVED" else result.lower()[:40],
                status == "SETTLED",
            ))  # fmt: skip
        return found


class FakeIssuer:
    """An issuer on this machine, for tests. A shop charges a card with ``charge``: one charge per card, nothing past
    its limit, nothing while paused or once closed, as a real single-use card behaves. ``settle`` and ``void`` change
    a charge afterwards, as a real one can."""

    name = "Test issuer"
    currency = "USD"

    def __init__(self, number: str = "4111" + "1111" * 3) -> None:
        self.number = number
        self.cards: dict[str, dict] = {}
        self.made: list[tuple[Decimal, str]] = []  # (limit, memo)
        self.closed: list[str] = []
        self.fail: str = ""  # set to make the next call fail with these words
        self.lose_answer = False  # set to make the next card, but lose the answer: the service made it after June stopped waiting

    def _maybe_fail(self) -> None:
        if self.fail:
            words, self.fail = self.fail, ""
            raise CardError(words, none_left=True)  # a refusal: no card was made

    async def create(self, limit: Decimal, memo: str) -> Issued:
        self._maybe_fail()
        token = f"tok_{len(self.cards) + 1}"
        self.cards[token] = {"limit": limit, "state": "PAUSED", "charges": [], "memo": memo}
        self.made.append((limit, memo))
        if self.lose_answer:
            self.lose_answer = False
            raise CardError("Test issuer didn't answer (ReadTimeout).")  # the card is there, and June never learns of it
        return Issued(token, self.number[-4:], limit, CardSecret(self.number, "123", "12", "2030"))

    async def find(self, mark: str, since: dt.datetime) -> list[str]:
        self._maybe_fail()
        return [token for token, card in self.cards.items() if card.get("memo", "").endswith(mark) and card["state"] != "CLOSED"]

    async def open(self, token: str) -> None:
        self._maybe_fail()
        if self.cards[token]["state"] == "PAUSED":
            self.cards[token]["state"] = "OPEN"

    async def close(self, token: str) -> None:
        self._maybe_fail()
        self.cards[token]["state"] = "CLOSED"
        self.closed.append(token)

    async def charges(self, token: str) -> list[Charge]:
        self._maybe_fail()
        return list(self.cards[token]["charges"])

    def charge(self, number: str, merchant: str, amount: str, at: dt.datetime | None = None, *, settled: bool = True) -> bool:
        """A shop charges the card with this number. Returns whether the issuer let it through."""
        if number != self.number or not self.cards:
            return False
        card = list(self.cards.values())[-1]  # every fake card has the same number: the newest is the one in the checkout
        total = Decimal(amount)
        state = card["state"]
        why = "card_paused" if state == "PAUSED" else "card_closed" if state != "OPEN" else "user_transaction_limit" if total > card["limit"] else ""
        card["charges"].append(Charge(f"txn_{len(card['charges']) + 1}", total, merchant, at or clock.now(), not why, why, settled or bool(why)))
        if not why:
            card["state"] = "CLOSED"  # single use: closed on its first charge
        return not why

    def settle(self, amount: str | None = None) -> None:
        """The newest card's charge settles, at ``amount`` if the shop changed it."""
        card = list(self.cards.values())[-1]
        charge = next(c for c in card["charges"] if c.approved)
        card["charges"][card["charges"].index(charge)] = dataclasses.replace(charge, amount=Decimal(amount or charge.amount), settled=True)

    def void(self) -> None:
        """The shop takes the newest card's charge back."""
        card = list(self.cards.values())[-1]
        card["charges"] = [c for c in card["charges"] if not c.approved]


# --- the records ---------------------------------------------------------------------------------


@dataclasses.dataclass
class OneTimeCard:
    """What June keeps about a card: never its number, code or expiry."""

    id: str
    proposal_id: str
    issuer: str
    token: str  # the issuer's id for the card: useless without the API key
    last4: str
    merchant: str  # the shop's host, as approved
    origin: str
    approved: str  # the total approved, a decimal string
    limit: str  # the card's limit at the issuer
    currency: str
    made_at: str
    closes_at: str
    status: str = "ready"  # ready, used, closed, declined
    charged: str = ""
    charged_by: str = ""
    charged_at: str = ""
    receipt: str = "waiting"  # waiting, matched, differs, none
    why: str = ""  # how it differs, in plain words
    closed: bool = False  # closed at the issuer
    settled: bool = False  # its charge is final: settled, taken back, or watched for long enough
    extra: str = ""  # what was charged above the approved total and already counted toward the day's spending

    @property
    def done(self) -> bool:
        """Nothing more to look at: closed, and its charge final (or it had none)."""
        return self.closed and self.receipt != "waiting" and (self.settled or not self.charged)


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


GENERIC = {"www", "shop", "store", "checkout", "pay", "secure", "order", "orders", "buy", "app", "m"}


def same_shop(host: str, descriptor: str) -> bool:
    """Whether a card network's name for a shop (``CAFE ROUGE NEW YORK``, ``SQ *CAFE ROUGE``) fits the site the owner
    approved (``caferouge.example``, ``order.cafe-rouge.example``): a name in the host, not a generic word, inside it."""
    words = _squash(descriptor)
    labels = [_squash(label) for label in host.lower().split(".")[:-1] if label and label not in GENERIC]
    labels = [label for label in labels if len(label) >= 3]
    return not labels or any(label in words for label in labels)  # a host of only generic words can't be told apart


def _money(text: str) -> Decimal:
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return Decimal(0)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".cards-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(name, 0o600)
        os.replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


class Cards:
    """The one-time cards June made, and the issuer she makes them with."""

    def __init__(
        self, data_dir: Path, issuer: Issuer | None = None, *, why_none: str = "", on_change: Callable[[OneTimeCard], None] | None = None,
        close_after: float = CLOSE_AFTER, name: str = "",
    ) -> None:
        self.path = Path(data_dir) / FILE
        self.name = name  # the cardholder's name for a checkout that asks for one (``[you] name``)
        self.issuer = issuer
        self.why_none = why_none  # why there is no issuer, when the config names one that can't be used
        self.vault = CardVault()
        self.on_change = on_change  # a card's status or receipt changed: update its proposal, maybe a Today card
        self.on_extra: Callable[[OneTimeCard, Decimal], None] | None = None  # a charge above the approved total
        self.on_unconfirmed: Callable[[], None] | None = None  # June gave up looking for a card the service made late: you check it
        self.close_after = close_after
        self._items: dict[str, OneTimeCard] = {}
        self._pending: dict[str, str] = {}  # mark -> when the card was asked for: one the service may have made that June never heard of
        self._in_flight: set[str] = set()  # the marks whose answer June is waiting for right now (after a restart there are none)
        self._lock = threading.RLock()
        self._job: asyncio.Task | None = None
        self._load()
        self._load_pending()

    # --- keeping them ---

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.warning("%s can't be read; one-time cards start over", FILE)
            return
        fields = {field.name for field in dataclasses.fields(OneTimeCard)}
        for item in raw if isinstance(raw, list) else []:
            if isinstance(item, dict) and fields >= set(item) and "id" in item:
                with contextlib.suppress(TypeError):
                    card = OneTimeCard(**item)
                    self._items[card.id] = card

    def _save(self) -> None:
        with self._lock:
            kept = list(self._items.values())[-MOST_KEPT:]
            _write(self.path, json.dumps([dataclasses.asdict(card) for card in kept], indent=1))

    def _load_pending(self) -> None:
        try:
            raw = json.loads(self.path.with_name(PENDING).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.warning("%s can't be read; June can't look for cards made late", PENDING)
            return
        for mark, asked in raw.items() if isinstance(raw, dict) else []:
            if isinstance(mark, str) and isinstance(asked, str) and MARK.fullmatch(mark):  # an odd one could match every card
                self._pending[mark] = asked

    def _save_pending(self) -> None:
        with self._lock:
            while len(self._pending) > MOST_PENDING:
                self._pending.pop(next(iter(self._pending)))
            _write(self.path.with_name(PENDING), json.dumps(self._pending))

    def _forget(self, mark: str) -> None:
        """Nothing is left to look for under this mark."""
        with self._lock:
            if self._pending.pop(mark, None) is None:
                return
            try:
                self._save_pending()
            except OSError as problem:  # it is looked for again, and found closed, at the next look
                log.warning("couldn't update %s: %s", PENDING, problem.strerror)

    def _changed(self, card: OneTimeCard) -> None:
        self._save()
        if self.on_change is not None:
            try:
                self.on_change(card)
            except Exception:  # what the app is told must never stop the bookkeeping
                log.exception("a one-time card's change couldn't be passed on")

    def all(self) -> list[OneTimeCard]:
        return list(self._items.values())

    def get(self, card_id: str) -> OneTimeCard:
        return self._items[card_id]

    def for_proposal(self, proposal_id: str) -> OneTimeCard | None:
        return next((card for card in reversed(self._items.values()) if card.proposal_id == proposal_id), None)

    # --- making one ---

    def ready(self) -> bool:
        return self.issuer is not None

    def takes(self, currency: str) -> bool:
        return self.issuer is not None and currency.upper() == self.issuer.currency

    async def issue(self, proposal_id: str, amount: str, currency: str, merchant: str, origin: str) -> tuple[OneTimeCard, str]:
        """A new card for one approved purchase: its record, and the stand-in for its number. Raises ``CardError``."""
        if self.issuer is None:
            raise CardError(self.why_none or "There's no card service set up.")
        if not self.takes(currency):
            raise CardError(f"{self.issuer.name} cards are in {self.issuer.currency} only.")
        total = _money(amount)
        if total <= 0:
            raise CardError("There's no total to make a card for.")
        # A note first: if the answer never comes (no answer in time, a restart in the middle) the service may have made the
        # card all the same, and the mark in its memo is how June finds it again to close it (``sweep``).
        mark = "#" + secrets.token_hex(4)
        now = clock.now()
        with self._lock:
            self._pending[mark] = now.isoformat()
            self._in_flight.add(mark)
        try:
            self._save_pending()
        except OSError:
            self._in_flight.discard(mark)
            self._pending.pop(mark, None)
            raise CardError("June couldn't write down the card she was about to ask for", none_left=True) from None
        try:
            issued = await self.issuer.create(total, f"June: {merchant[:40]} {mark}")
        except CardError as problem:
            if problem.none_left:
                self._forget(mark)
            raise
        finally:
            self._in_flight.discard(mark)  # a call cut short (a stop) leaves its note: the next look closes the card
        if issued.limit > total:  # never a card that could take more than was approved
            issued.secret.forget()
            shut = True
            try:
                await self.issuer.close(issued.token)
            except CardError:
                shut = False  # its note stays, and the next look tries again
            if shut:
                self._forget(mark)
            raise CardError(f"{self.issuer.name} made the card with a higher limit than approved, so June closed it.", none_left=shut)
        now = clock.now()
        card = OneTimeCard(
            id="otc_" + secrets.token_hex(6), proposal_id=proposal_id, issuer=self.issuer.name, token=issued.token,
            last4=issued.last4, merchant=merchant, origin=origin, approved=str(total), limit=str(issued.limit),
            currency=currency.upper(), made_at=now.isoformat(), closes_at=(now + dt.timedelta(seconds=self.close_after)).isoformat(),
        )
        with self._lock:
            self._items[card.id] = card
        if self.name:
            issued.secret.name(self.name)
        stand_in = self.vault.hold(issued.secret, origin)
        issued.secret = None  # the vault has the only copy
        self._changed(card)
        self._forget(mark)  # June has the card now
        return card, stand_in

    async def sweep(self) -> None:
        """Close the card the service made after June stopped waiting for its answer, or that she never heard of because
        she restarted first. Each request for a card left a note with a mark that is in the card's memo; this looks for the
        unclosed card with that mark and closes it. A card June has a record of is looked after as any other, and a request
        still waiting for its answer is left alone. A look that fails is tried again at the next one, and a note is dropped
        once its card was closed, or after an hour in which none showed."""
        if self.issuer is None or not self._pending:
            return
        for mark, asked in list(self._pending.items()):
            # Each note is looked at when its turn comes, not as the sweep began: a request that was waiting for its answer may have
            # been answered while an earlier note was looked up, and then its card is June's, not one to close.
            if mark not in self._pending or mark in self._in_flight:
                continue
            when = _time(asked)
            try:
                tokens = await self.issuer.find(mark, when)
            except CardError as problem:
                log.info("couldn't look for a one-time card made late: %s", problem)
                if clock.now() >= when + dt.timedelta(seconds=LOOK_AT_MOST):
                    log.warning("gave up looking for a one-time card made late: the card service hasn't answered in a day")
                    self._forget(mark)
                    if self.on_unconfirmed is not None:  # the card is paused and capped, but whether it is closed is yours to check
                        self.on_unconfirmed()
                continue
            known = {card.token for card in self._items.values()}
            shut = True
            for token in tokens:
                if token in known:
                    continue
                try:
                    await self.issuer.close(token)
                except CardError as problem:
                    shut = False
                    log.info("a one-time card made late couldn't be closed yet: %s", problem)
                    continue
                log.warning("closed a one-time card that the card service made after June stopped waiting for it")
            if shut and (tokens or clock.now() >= when + dt.timedelta(seconds=LOOK_FOR)):
                self._forget(mark)

    async def cancel(self, card_id: str, why: str, stand_in: str = "") -> None:
        """The purchase didn't go ahead: the card is closed now, and its number forgotten."""
        if stand_in:
            self.vault.drop(stand_in)
        card = self._items.get(card_id)
        if card is None:
            return
        card.why = why[:200]
        await self._close(card, "none" if card.receipt == "waiting" else card.receipt)

    async def _close(self, card: OneTimeCard, receipt: str | None = None) -> None:
        if not card.closed and self.issuer is not None:
            try:
                await self.issuer.close(card.token)
                card.closed = True
            except CardError as problem:  # tried again at the next check
                log.warning("a one-time card couldn't be closed yet: %s", problem)
        if card.status in ("ready", "used") and card.closed:
            card.status = "closed" if card.status == "ready" else card.status
        if receipt:
            card.receipt = receipt
        self._changed(card)

    async def open(self, card_id: str) -> None:
        """Let the card be charged: the moment June presses the order button, after the gate held the cost."""
        card = self._items[card_id]
        await self.issuer.open(card.token)

    def placed(self, card_id: str) -> None:
        """The order was placed with it: its charge is next."""
        card = self._items.get(card_id)
        if card is not None and card.status == "ready":
            card.status = "used"
            self._changed(card)

    # --- what it was charged ---

    async def check(self, card_id: str | None = None) -> list[OneTimeCard]:
        """Ask the issuer what each card still open, or still waiting for its charge, was charged, and compare it with
        what was approved. Returns the cards that changed."""
        if self.issuer is None:
            return []
        changed = []
        for card in [self._items[card_id]] if card_id else list(self._items.values()):
            if card.done or card.issuer != self.issuer.name:
                continue
            before = dataclasses.astuple(card)
            try:
                await self._check_one(card)
            except CardError as problem:
                log.info("couldn't look at a one-time card's charges: %s", problem)
                continue
            if dataclasses.astuple(card) != before:
                changed.append(card)
        return changed

    async def _check_one(self, card: OneTimeCard) -> None:
        charges = await self.issuer.charges(card.token)
        now = clock.now()
        made, closes = dt.datetime.fromisoformat(card.made_at), dt.datetime.fromisoformat(card.closes_at)
        taken = [charge for charge in charges if charge.approved]
        # A shop that tried before June opened the card (checking it as the number went in) was declined as paused:
        # that isn't the purchase, and the card is still good for the order.
        refused = [charge for charge in charges if not charge.approved and charge.why != "card_paused"]
        if taken:
            charge = taken[0]
            approved = _money(card.approved)
            over, counted = charge.amount - approved, _money(card.extra) if card.extra else Decimal(0)
            if over > counted and self.on_extra is not None:
                try:  # counted once, and again only by what a later settlement added
                    self.on_extra(card, over - counted)
                    card.extra = str(over)
                except Exception:
                    log.exception("an extra charge couldn't be counted")
            card.status = "used"
            card.charged, card.charged_by, card.charged_at = str(charge.amount), charge.merchant, charge.at.isoformat()
            card.settled = charge.settled or now >= made + SETTLE_WITHIN
            differs = []
            if charge.amount != approved:
                differs.append(f"{charge.merchant or card.merchant} charged {charge.amount} {card.currency}, you approved {card.approved} {card.currency}")
            if charge.merchant and not same_shop(card.merchant, charge.merchant):
                differs.append(f"the charge came from {charge.merchant}, not {card.merchant}")
            if not made - EARLY <= charge.at <= closes + LATE:
                differs.append(f"the charge came at {charge.at:%H:%M}, outside the hour the card was open")
            if len(taken) > 1:
                differs.append(f"there were {len(taken)} charges on a card made for one")
            card.why = "; ".join(differs)[:300]
            await self._close(card, "differs" if differs else "matched")
            return
        if card.charged:  # it had a charge and now has none: the shop took it back
            card.charged = card.charged_by = card.charged_at = ""
            card.settled, card.why = True, "the shop took the charge back"
            await self._close(card, "none")
            return
        if refused and card.status != "declined":
            charge = refused[-1]
            card.status = "declined"
            card.why = f"{charge.merchant or card.merchant} asked for {charge.amount} {card.currency}, more than the {card.approved} {card.currency} you approved"[:300] if charge.amount > _money(card.approved) else f"the card service declined it ({charge.why or 'no reason given'})"
            await self._close(card, "differs")
            return
        if now >= closes and card.receipt == "waiting":
            await self._close(card, "none")  # nobody charged it within the hour
        elif not card.closed and card.receipt != "waiting":
            await self._close(card)  # a close that failed before is tried again

    # --- the loop ---

    def start(self) -> None:
        if self.issuer is not None and self._job is None:
            self._job = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            try:
                await self.sweep()  # first, so a card the service made while June was down is closed as she starts
            except Exception:
                log.exception("looking for one-time cards made late failed")
            await asyncio.sleep(CHECK_EVERY)
            try:
                await self.check()
            except Exception:
                log.exception("checking one-time cards failed")

    async def stop(self) -> None:
        job, self._job = self._job, None
        if job is not None:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)


def from_settings(settings, on_change=None) -> Cards:
    """The cards, with the issuer ``[cards]`` names. A config that names one that can't be used says why, and June
    hands checkout to the owner meanwhile."""
    from .config import PrivateFileError, private_text, under_data_dir

    chosen = settings.cards
    issuer, why = None, ""
    if chosen.issuer == "privacy":
        path = under_data_dir(settings, chosen.api_key_file)

        def key() -> str:
            text = private_text(path, "card service key file").strip()
            if not text or any(ch.isspace() for ch in text):
                raise PrivateFileError(f"The card service key file {path.name} should hold only the key.")
            return text

        try:
            key()
            issuer = PrivacyIssuer(key, chosen.base_url or PRIVACY)
        except PrivateFileError as problem:
            why = str(problem)
            log.warning("one-time cards are off: %s", problem)
    return Cards(
        settings.server.data_dir, issuer, why_none=why, on_change=on_change, close_after=chosen.close_after_minutes * 60.0,
        name=getattr(settings.you, "name", "") or "",
    )

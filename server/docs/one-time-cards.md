# One-time cards

When June buys something for you, a hostile checkout page could try to take more than you approved, or to get the card number out of her. A one-time card limits what it can take: it is made for one purchase, capped at the total you approved, good at one shop, and closed afterwards.

This is contract 0.11's Buying, with the method `one_time_card`. The code is `server/src/june_server/cards.py`; the checkout is `State._pay_once`.

## How a purchase goes

1. June fills the cart and reads the total. She asks you, as for any purchase: the card shows the shop, the total and what pays ("One-time card from Privacy.com, up to 24.00 USD, for hinges.example"). What pays is in the content your phone signs. The day's and per-purchase caps hold as always.
2. **Only once you approve** does June ask the card service for a new card: single use, its limit exactly the total you approved, and paused, so nothing can charge it yet.
3. The card's number goes from the card service into June's memory, behind a stand-in (`june-card-…`). The checkout step holds only the stand-in. At the moment June fills the checkout's card fields, the gate swaps the stand-in for the number, once, and only on the site you approved. No model, chat, proposal, log or file ever has it: they keep the last four digits.
4. June presses the order button. Only then, once the gate has held the cost against the caps, is the card opened for its charge. A shop that tries to charge it while June fills in the checkout is declined. If anything changed before the button (the page, the site, the total), she stops and the card is closed at once, never having been chargeable. That purchase moved no money, so its total stops counting toward the day's spending and the same purchase can be asked for again. From the order button on, the approved total stays counted whatever happens next (a click that threw, a restart in the middle).
5. June asks the card service what the card was charged and compares it with what you approved: the amount, the shop and the time.
   - **Matched**: the proposal shows `charged` and `receipt` `matched`, and the card is closed.
   - **Differs**: the card is closed, and a card on Today says how ("LAMPS EXAMPLE CO charged 42.90 USD, you approved 42.50 USD"). A charge above the total you approved counts toward the day's spending too.
   - **Declined**: the shop asked for more than the limit, and the card service said no. The proposal ends `failed` (even when the decline shows up after the order looked placed), the card is closed, and Today says so. June asks again with the new total if you still want it.
   - **Nobody charged it** within the hour: it is closed (`receipt` `none`).
   - **Taken back**: a shop that voids its charge leaves nothing charged (`receipt` `none`).

A charge is often only an authorization at first: its amount can change when it settles, or it can be taken back. June keeps looking until it settles, for up to three days, and a settlement that differs from what you approved is a mismatch like any other. She looks at cards every two minutes until each is closed and final, and a close that failed is tried again at the next look.

A checkout that asks for the cardholder's name gets `[you] name` from the config.

The proposal carries all of this as `payment` (contract 0.11): `method`, `merchant`, `limit`, `issuer`, `card` (`last4`, `status`, `closes_at`), `charged` and `receipt`.

## Which card service

June talks to **Privacy.com's card API** (`PrivacyIssuer`): `POST /v1/cards` with `type` `SINGLE_USE`, `spend_limit` in cents and `spend_limit_duration` `TRANSACTION`; `PATCH /v1/cards/{token}` with `state` `CLOSED`; `GET /v1/transactions?card_token=…`. Authorization is `api-key <key>`.

Why this one: a person can get it on their own account, without a company or a card program of their own. Lithic and Stripe Issuing have the same shape of API, but they are for businesses. A `SINGLE_USE` card closes after its first charge, which is what locks it to one shop: the first shop that charges it is the only one that can.

Things to know about it:

- **US dollars only.** A purchase in another currency is handed to you, as before.
- **Whole dollars.** Privacy.com's guide says a limit is in whole dollars. June asks for the exact total and never rounds it up: if the service refuses a total with cents, that purchase is handed to you. A card that comes back with a higher limit than asked is closed at once and not used.
- **The card number has to come back.** Privacy.com's reference says the number (`pan`) comes back only on some plans. If it doesn't come back, June closes the card at once and hands checkout to you, and says why.
- **A slow service.** June waits 30 seconds for a new card. A service that answers later has made the card anyway, paused and capped at the total, and June never heard of it. So each request leaves a note with a mark that is also at the end of the card's memo ("June: lamps.example #1a2b3c4d"). Every two minutes, and once as the server starts, June looks in the card service's list for the unclosed card with that mark and closes it. A card June has a record of is never closed this way, and nor is one whose answer she is still waiting for. The notes are in `cards-pending.json` in the data folder (no numbers in it) and end when the card is closed, or after an hour in which none showed. If the service cannot be asked for a whole day, the note ends and June says in the chat that she could not confirm the card was closed, so you can check it at your card service. A refusal (a 400, a wrong key) made no card, so it leaves no note.
- **No webhooks.** Privacy.com can tell a server about each charge, but that needs an address on the public internet, which June doesn't have. She asks for each card's charges instead.

`FakeIssuer` stands in for the service in tests: one charge per card, nothing past its limit, nothing once closed.

## Setting it up (the owner)

1. Make a Privacy.com account and finish its identity check. API access is on its paid plans (Plus or above at the time of writing).
2. Make an API key in your Privacy.com account settings (the API key section). Check that your plan's key can create cards and returns the card number: the sandbox (`https://sandbox.privacy.com/v1`) is the place to try it.
3. Put the key in a file by itself, with June's other secrets, and make it private:

   ```bash
   chmod 600 data/secrets/card-issuer.key
   ```

   The key never goes in the config file or the repo.
4. In `config/june.local.toml`:

   ```toml
   [cards]
   issuer = "privacy"
   api_key_file = "secrets/card-issuer.key"   # under data_dir
   # base_url = "https://sandbox.privacy.com/v1"   # to try it first with test cards
   close_after_minutes = 60
   ```

5. Set the caps under `[actions]` (`daily_spending_cap`, `per_purchase_cap`) if you haven't. A one-time card doesn't need them, but they hold.

A key file that is missing or that other users can read turns one-time cards off, and June hands checkout to you meanwhile.

## What the other ways to pay do now

- With a card service set up, a one-time card is the default.
- `pay_with_saved_card` under `[actions]` still works as before, and is used only when June names a saved card for a purchase.
- Without a card service and without the saved card, June fills the cart and hands checkout to you (`by_hand`).

## Not built yet

- Matching the receipt in your mail (contract 0.11's three-day look for a receipt). The match here is the charge the card service reports.
- A charge below the approved total doesn't lower the day's spending yet: the approved total stays counted until the day ends (contract 0.11 says a one-time card counts at `charged` once charged). That is the strict side, and it belongs with the work on the caps (`server/autonomy-budgets`), which changes how spending is counted.
- The `pay_with` choice on the proposal when more than one way to pay is possible.
- What June Did's `bought` items, which come with the What June Did server work.
- Whether a purchase with a one-time card may ever be Just do it. Contract 0.11 leaves the rule as it is: each purchase asks, or runs under a grant with a cap.

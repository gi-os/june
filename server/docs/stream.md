# The stream

Everything June brings up on her own comes through one place: [`stream.py`](../src/june_server/stream.py). A check-in, a follow-up from a meeting, and later an app's note, a suggestion or what a job wants you to see. Each is an item, and each shows on Today as a card with `stream` (contract 0.11, "The stream"). The design is in [`docs/proactive.md`](../../docs/proactive.md); this page says what is built.

## What an item has to have

- **A source it can name.** `Stream.offer` takes the sources the item rests on (a mail, an event, a reminder, an app's item, something in What June Did). One with no source is turned away (`no source`) and never shown.
- **Words that are in those sources.** Every number, date and capitalized name in the card's words has to be in a source (`stream.unsupported`). When something isn't, the card says `checked: false`: it shows only Keep and Not now, can't carry an offer, and never notifies. Check-ins are stricter: a check-in that doesn't check is not said at all.
- **No link.** A card has no link in its words. What it offers goes through its own action.

What the check can't see: a name written in lowercase (the chat voice writes everything lowercase, so a check-in's invented name is not caught), and a plain word at the start of a sentence. Numbers and dates are always checked.

## Words from outside

An item rests on words someone else wrote when any of its sources is a mail, a message, a page, a file, a meeting note, an app's item or a calendar invite. Then:

- the card's tag says where from ("From June · from mail");
- its only actions are Keep, Not now, and a link or page that opens something inside June (`june://…`). An `approve`, `run` or `draft` action, an `offer`, and any web link are dropped;
- its priority never goes above `normal`, so it never notifies.

So a mail that says "tell them to click this" can become, at most, a card that quotes what the mail says with the mail as its source. It can't make June do anything. `untrusted()` fences such words when they go into a model prompt.

## Keep and Not now

Both are `server` actions with the ids `act_keep` and `act_not_now`, on `POST /cards/{id}/actions/{action id}`.

| | The card | The same thing | That kind |
|---|---|---|---|
| **Not now** | Goes | Not raised again for 90 days | Held 1 day after the first Not now in the last 30 days, then 2, 4, 8, up to 14, counted from the last one |
| **Keep** | Stays until you remove it (`kept: true`) | | Goes first when cards wait. After three more Keeps than Not nows, a low item of that kind becomes a card. Each Keep takes the weight off one Not now |

When a card offers something (an app, a connector), Keep is that offer: an `approve` action on its proposal, or a `link`. Approving the proposal counts as Keep. Not now on a card you kept removes it and quiets the same thing, but doesn't mark its kind down: you found it useful.

**The kind** is what the caller says: `check_in:calendar` (check-ins that rest mostly on your calendar), `app:<id>`, `job:<id>`. The same thing is the item's `subject` (for a check-in, the sources it rests on).

**What it learned is words.** `GET /stream/learned` lists it as sentences with an id ("You said Not now to check-ins about your calendar 2 times in the last 30 days, so June holds them until Dec 9."). `DELETE /stream/learned/{id}` takes one back. These two routes are not in the contract yet, so they are left out of the schema. The files hold dates and titles, no score: `stream-learned.json`.

## Pace

- **Quiet hours.** New cards wait outside `[checkins] start` to `end`. They come out when Today is read after that.
- **Three at a time.** At most three cards that are not kept. The rest wait (a day at most) and take a seat as one goes.
- **Low.** A `low` item makes no card. It goes into the next check-in as something to mention (`Stream.low_lines`), or the evening recap.
- **The check-in limits hold:** `most_per_day`, `min_gap_minutes` and `most_looks_per_day` in `[checkins]`, and no check-in while you're chatting.
- **Kept cards sort after** what needs you now (a reminder, the browser), so they can't push it off the first screen.
- **Gone by itself.** A card nobody touched is gone after three days (a check-in at the end of its day) and teaches nothing.

## What feeds it

- **Check-ins** (`checkins.py`). The model is shown your day and each line it is shown is also a source. The check-in is made only if its words are in the sources it uses. The old routes and the message in chat are as they were. Cards saved before the stream came back as they were.
- **Follow-ups** from a notes service (`life.py`) get `stream` with `from: follow_up`, the meeting as their source, Keep and Not now. Today makes them each time it is read, so the stream lets them on the way it lets its own cards on: not in quiet hours, not while a hold on their kind is on, and only while fewer than three cards that are not kept are on Today (its own and follow-ups together). One let on stays three days, then goes and isn't let on again. What is kept about them is the card's id and a time: never its words, because a work space's action items must not be saved (the list of what it learned says "a follow-up from a meeting"). Keep holds a follow-up while its meeting is in the notes service's recent window, two weeks; it can't keep the words past that. Not now on one tells the app to take it off. A hold on the kind doesn't hide one you kept.
- **Not built yet:** the evening recap, suggestions (apps, connectors), overnight cards, notes from apps and jobs have no producer on `main` today. They call `Stream.offer` when they land. The overnight "Learned" card has no source it can name, so it stays as it was.

## Files

`stream.json` (cards, waiting and low items) and `stream-learned.json`, in the data folder, readable by the owner only.

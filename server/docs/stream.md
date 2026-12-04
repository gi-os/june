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
- **Kept cards sort after** what needs you now (a reminder, the browser), so they can't push it off the first screen. They hold places on it too: Today shows eight cards, and up to three of the eight go to the cards you kept last, even when there are more new cards than places left. Places the new cards leave empty go to more kept ones. The rest of what you kept is still on Today, past the eight, until you remove it.
- **Gone by itself.** A card nobody touched is gone after three days (a check-in at the end of its day, or when the last calendar event it is about is over, if that comes first) and teaches nothing.

## What feeds it

- **Check-ins** (`checkins.py`). The model is shown your day and each line it is shown is also a source. A check-in about a calendar event stands for that event's "Coming up" card and for the day's list when the event is the only one on it (`life.py`): one event is one card, and a mail's event that is on today's calendar makes none of its own. The check-in is made only if its words are in the sources it uses. The old routes and the message in chat are as they were. Cards saved before the stream came back as they were.
- **Follow-ups** from a notes service (`life.py`) get `stream` with `from: follow_up`, the meeting as their source, Keep and Not now. Today makes them each time it is read, so the stream lets them on the way it lets its own cards on: not in quiet hours, not while a hold on their kind is on, and only while fewer than three cards that are not kept are on Today (its own and follow-ups together). One let on stays three days, then goes and isn't let on again. What is kept about them is the card's id and a time: never its words, because a work space's action items must not be saved (the list of what it learned says "a follow-up from a meeting"). Keep holds a follow-up while its meeting is in the notes service's recent window, two weeks; it can't keep the words past that. Not now on one tells the app to take it off. A hold on the kind doesn't hide one you kept.
- **The evening recap** (`life.py`): the sentence "Today I filed 12 emails…" with the day's What June Did items as its sources (`activity`), and every number in it checked against them. From 20:00 when she did something on her own.
- **What she learned overnight** (`life.py`): each change of the night is a source (`note`); the card says how many.
- **Apps she offers** (`app_suggestions.py`): the card has Look, Keep (the approve action on the offer's proposal; approving it counts as Keep) and Not now. It rests on the proposal's own details. Not now takes the offer back: the proposal is let go and the app is removed, so nothing waits where no card shows it. The card is held for quiet hours or room and comes when Today is read; one that can't be raised goes up as the old card did.
- **What a job wants you to see** (`jobs.py`): a run that failed, one skipped for its budget, or a job its budget just paused, resting on that run (`from: job`, `job_id`). A run that went well, or one skipped because June was off, isn't news. Not now holds that job's cards.
- **Notes from apps** (`app_packages/hooks.py`): a note's card speaks as the app (its name, its pebble), `from: app` with `app` and `note_id`, resting on the items the note names (`app` sources). The app's words are outside text: nothing in them runs, and the links are the ones the notes check already let through (https, a host you approved). A note that couldn't be checked says so and has no link. The note's own push rules decide what notifies, so `high` stays `high`. Keep and Not now are also the note's status (`kept`, `not_now`), and a repeat of a note after Not now stays off Today for 90 days; it stays in the app's notes. A note with no items has no source and no card. The same words from the same app and account are one card while the first is on Today, whatever key the app gave the note (a daily note with the date in its key doesn't stack up; case, spacing and a full stop at the end make no difference, a sign or a decimal mark does); the later note stays in the app's notes.
- **Not built yet:** suggested connectors have no producer on `main`; low items still only go into check-ins, not into the recap.

## Files

`stream.json` (cards, waiting and low items) and `stream-learned.json`, in the data folder, readable by the owner only.

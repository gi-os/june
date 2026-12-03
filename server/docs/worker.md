# The background worker

The model on the GPU box costs only electricity, so time when nobody is using it is wasted time. [`worker.py`](../src/june_server/worker.py) uses that time. It runs on a real server that has a model (`[machines.gpu] base_url`), starts with the server and stops with it. On a sample server it never runs.

## What it does

One step at a time (one model call), highest priority first. After every step it starts again from the top, so new work always goes before older work.

| # | Job | What |
|---|---|---|
| 1 | import | Reads newly imported items (photos, places, reminders today, mail and Messages when they come) and writes the facts and links they say into the wiki. |
| 2 | day | Writes June's line for today's day page, and tomorrow's and yesterday's, before you open the app. |
| 3 | tidy | Merges duplicate pages (when a model is clear they are the same), writes empty summaries, makes pages for people and places that are named in a fact but have none, and asks one profile question when it would really help. |
| 4 | ahead | Looks at tomorrow, what to prepare and what's still open (a promise, a reply you wait for), and keeps the notes for check-ins to use. |
| 5 | tasks | Starts a Desk task again that failed only because the model was down, once, and only if everything it had done was looking (reading, looking up, a safe command, a page): nothing that saved, wrote, clicked, typed or asked for approval. |
| 6 | apps | When she sees a use for an app (Money is here and there is no budget yet), makes the one that ships with the server and offers it as a suggestion you keep or deny. At most once an app, one offer open at a time, a look every 10 minutes at most. It asks no model, so nothing goes to Claude ([apps.md](apps.md)). |

What it learns shows in Learned, one entry a day per kind ("Added 3 facts from your reminders.", "Wrote summaries for 4 pages.", "Made a page for Mara.", "Merged the mac-mini into Mac mini."), each with an undo. Every job writes one log line with how long it took. `Worker.status()` has the current job, what was done today and what is queued, for a later view in the app. No contract change.

### Rules it follows

- **Only what the items say.** A fact from an item is refused if it has a number, or a capitalized word after its first, that is not in the item or in the name of a page. A new page is made only for a person or a place whose name is written in the item. A link needs one item that names both pages.
- **Your words stay yours.** It never edits a fact you set or a summary you wrote, and never merges a page that holds either.
- **Facts keep their source.** Facts made from an item are kept in the importer's books with the item (a group of photos with all of them), so changing or deleting the item, or forgetting its source in Setup, takes them out too. A fact is written only if its items are still as the model read them: an item forgotten or edited while the model was thinking writes nothing, and an edited one is read again.
- **The phone sends everything again now and then.** What the worker read is kept as a fingerprint of the item and of what the model was given with it (the same day's calendar), so an unchanged item costs no model call and its facts stay where they are. What you took back in Learned stays taken back until the item, or what was given with it, really changes. Forgetting a source forgets the fingerprints too.
- **Nothing is merged on a guess.** Pages with a close name (same name but for case, spaces or punctuation, or a short name inside a longer one) are asked about: the answer has to be exactly SAME ("Not the same" is not an answer, and an unclear one is asked again once), and it counts only for the pages as they were when asked: if either page changed meanwhile, the store refuses the merge and the new words are asked about. Names are compared in any script and accents and vowel signs count (José is not Jose, समीर is not समर).
- **One question at a time**, at most one every three days, only about a person with four or more facts. It is kept until you answer, also over a restart. Your answer is written to the page as your own summary, or, if you have written a summary since, as a fact beside it.

## Chat first

A chat turn, a call, a check-in and a Desk task that is working all go before background work:

- the worker doesn't start a step, and waits four seconds after the last of them ends;
- an open call holds it from the moment it opens until you hang up, not only while June answers, so nothing else uses the model between turns and the call's prompt stays in the model server's cache. Check-ins wait for the end of the call too;
- a background call already under way on the local model is cut off at once (it is read as a stream, and closing the stream stops the model), so the first word of a reply never waits for it. A test with a fake model that does one thing at a time measures this;
- a Desk task waiting for your OK is not using the model, so it doesn't hold the worker up;
- there is never more than one background call at a time.

A stream is only cut when the model sends its next line, so a prompt that takes the model a long time to read is not cut until it's read. Background prompts are small for this reason.

## Kind to the GPU box

Each call's speed (tokens a second) is compared with the median of the last good ones. Three slow calls in a row (under 40% of usual), or any failed call, back off one step: 30 seconds, 2 minutes, 10 minutes between steps, and then a pause of an hour with one log line. A good call steps back down. After a pause the usual speed is measured again.

```toml
[worker]
enabled = true
quiet_hours = "23:00-07:00"   # no background work at night; empty (the default) means none
cloud_daily_tokens = 20000    # on a Claude brain, the most background work may use in a day
```

## On a Claude brain

Background work uses the server's own brain. On a cloud brain (`where == "cloud"`) it runs only inside `cloud_daily_tokens` a day (counted as about four characters a token, in and out), and a call that would go over waits for tomorrow. Every job says which privacy categories its prompt draws on, and a category on your never-send list is never in the prompt: the call isn't made. A cloud brain doesn't write the day's line unless all of calendar, reminders, photos, location and messages may leave, doesn't read your chat, Desk tasks or proposals, and doesn't see pages with facts from a withheld category.

## For importers

Call `state.worker.queue(source, ids)` after bringing items in. Everything that goes through `Importer.take` does it already. Make the facts yourself in the importer, then the worker adds what the importer's rules can't: facts about people and places named in the text, and links.

To change the stages or the settings, see the top of [`worker.py`](../src/june_server/worker.py).

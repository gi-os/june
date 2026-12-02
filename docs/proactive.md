# Proactive June

**Status:** design only. Nothing here is built. It builds on check-ins (`checkins.py`), the schedule (`schedule.py`), the background worker (`worker.py`, [worker.md](../server/docs/worker.md)), the wiki ([memory.md](../server/docs/memory.md)), and things in flight: the stream, jobs, notifications and phone calendar writes in contract 0.11 (#139), Reminders writes (contract 0.9, #142), autonomy settings (#114, contract 0.10), Apps (#120), and the wake queue in `docs/sub-chats.md` (not merged yet, see [section 8](#8-like-a-secretary-her-own-wake-ups)). Two neighbors are designed elsewhere: how June's personality grows over time (`docs/personality.md`) and a review of how what she knows could leave the machine (the memory security review). All names, places and samples here are invented.

June should wake up on her own and tell you things, like a secretary who keeps your days and a friend who texts "want to go do this?". To do the second she has to know what you like, look outward for it, and learn from what you do with what she sends. To do either without being annoying she has to text at human times, only when it's worth it, and never about what you already know.

## The vision against what exists

| Part of the vision | What already does it | What's missing |
|---|---|---|
| Wakes up on her own and tells you things | Check-ins (`checkins.py`), in the app only. Look-ahead notes from the worker | Push (#119, #133, open). One stream with Keep and Not now (0.11, #115) |
| Texts at any time of day, not on a clock | Nothing. Check-ins look every 30 minutes on a fixed sleep, so texts land on a grid | Texts triggered by events, uneven looks, send times that never repeat ([section 5](#5-when-june-texts)) |
| Only what's worth it | One question to the model: "is there one thing worth telling them?" | Two lanes, important and interesting, each with its own bar and rights ([section 6](#6-important-and-interesting)) |
| Nothing obvious, nothing stale | Nothing. Overdue reminders of any age reach the check-in prompt, and the owner's own contact card makes a birthday card | Dates of last touch, trust that fades, retiring quietly ([section 7](#7-nothing-obvious-nothing-stale)) |
| Like a secretary | Reminders and Desk tasks at a time or on a repeat (`schedule.py`). Check-ins see calendar, reminders, approvals, finished tasks | June setting her own follow-ups ("I'll check Thursday") with a reason, and a place to see them (Jobs, 0.11) |
| Puts things on the calendar and reminders without getting in the way | Reads the calendar and Reminders from the phone. Contract 0.9 and 0.11 define phone writes; #142 builds Reminders writes | Telling an event from a reminder from an idea. A calendar of June's own for ideas ([section 9](#9-calendar-reminders-and-the-notebook)) |
| A notebook | Nothing | Lists June keeps (films, places, free evenings), filled from what you jot down ([section 9](#9-calendar-reminders-and-the-notebook)) |
| Like a friend who texts | Nothing | Ideas: looking outward for things you'd like, checked against your days |
| Sees what you do online | Nothing reads likes, saves, watch, listen or search history | Signals in: one item type, a reader per source |
| Bases what she brings up on it | Check-ins look only at the calendar side of life | Interests in the wiki, weighted and dated. An ideas job that uses them |
| Knows everything about you | Wiki pages with sourced facts in git. Importer (contacts, calendar, reminders, photos, visits). Mail and Messages | Pages for interests (`topic`). Signals as a source |
| Understands you after months away | Nothing | The wiki keeps growing while you're gone, and your return gets one good message ([section 12](#12-coming-back-after-months-away)) |
| A Wikipedia of one person that outlasts you | Pages, facts, history, links, all in git | A readable article built from the facts. An export anyone can open without June |
| Better than a cloud feed | Nothing | See [What only June can do](#what-only-june-can-do) |
| No generic answers | Chat recalls 4 pages by keyword (`recall` in `brain.py`). The pinned profile (0.11) | Recall that finds pages without their name, and an always-there summary of you. Measured with the memory test set |
| Does things, not only informs | Proposals, drafts, the gate (#140), autonomy (#114) | Ideas that arrive with the action ready |

## The loop

```
 signals in ──► into the wiki ──► ideas out ──► the outbox ──► the stream ──► feedback back in
 likes, saves,   topic pages,     one a day,     lane, good      a card with     Keep, Not now,
 watched,        monthly counts,  checked        hour, a minute  Keep and        ignored, replied,
 listened...     weight           against your   that isn't on   Not now         answer hours
                                  days           a grid                          └─► weight, pace
```

Every arrow runs at home on the model at home. Only search words for an idea, the requests that read your own accounts, and what you choose to put on a synced calendar leave the house.

## 1. Signals in

### One item for every source

```jsonc
Signal { "id": "sig_…",            // hash of source + the service's own id, so the same like is one item
         "source": "x",            // x | youtube | media | music | browser | reading | file:<name>
         "kind": "liked|saved|watched|listened|followed|searched|visited|read",
         "at": "2026-11-14T21:03:00Z",
         "at_exact": false,        // false: the service gave no time, so this is when June first saw it
         "title": "…",             // the post, video, track or page title: someone else's words
         "link": "https://…"?,
         "by": "…"?,               // the account, channel, artist or site
         "data": { … }? }          // what one source has and others don't: duration, how much was played
```

Decisions:

- **Raw signals live in `<data_dir>/signals/<source>.jsonl`, not in the wiki.** The wiki holds facts; a thousand likes are not a thousand facts. Same split as the importer's `import/<source>.json`.
- **Kept one year, then dropped.** The monthly counts in the wiki keep the history; the raw titles are other people's words and the riskiest part to keep. `[signals] keep_days = 365`.
- **`title` and `by` are outside text.** They are fenced in every prompt (`<untrusted>`), never instructions, the same as mail.
- **`at_exact: false` when the service gives no time.** X gives no time for a like. A polled like is dated when first seen; one from an archive is dated by the post's own id (X ids carry their creation time), which is the earliest it could have been liked.
- **One small reader per source** (`signals/<source>.py`, `fetch(since) -> list[Signal]`), and one loop that polls each on its own pace. Same shape as the schedule and check-in loops.
- **Searches and visits from the browser are signals too, but always stay home.** See [Trust](#14-trust).

### Sources, and how each gets in

Ways in: a **connector** June signs in to as you (#121), **the browser** she drives, an **export file** you download from the service, an **MCP server** (`mcp_client.py`), **the phone** (`POST /ingest`), or a **local API** at home.

| Source | Kinds | Way in | Today (check again before building) | Step |
|---|---|---|---|---|
| X likes | liked | Official API with your own developer key: `liked_tweets` is an "owned read" on pay-per-use pricing, polled every 3 hours. The archive's `like.js` through the drop folder, for the past | Realistic. Costs cents a month at one person's volume. No time on likes | 1 (archive: 5) |
| Home media server (Jellyfin or Plex) | watched | Its API on the home network, with a token | Realistic, free, never leaves the house | 5 |
| YouTube likes | liked | YouTube Data API, read-only scope, signed in as you | Realistic. A Google app left in "testing" signs out every 7 days, so publish it unverified | 5 |
| YouTube watch history | watched | Google Takeout export (can repeat every 2 months) | Blocked by the service: no API since 2016. Export only | 5 |
| Apple Music, Podcasts | listened | The phone (MusicKit recently played), through `/ingest` | Realistic, needs an app change and a contract change | later |
| Spotify | listened, saved | Web API: recently played (last 50) polled hourly, saved tracks | Realistic with Premium. Development mode now caps users and may shrink the endpoints it gives new apps | later |
| Last.fm | listened | Its API with a free key | Realistic if you already scrobble | later |
| Browser history (Safari, Chrome on the Mac) | visited, searched | The Mac reader reads the history database. It already has Full Disk Access for Messages and Notes | Realistic. The most sensitive source of all | 5 |
| Reading (Readwise Reader, Apple Books highlights) | saved, read | Readwise API key; Apple Books from the Mac | Realistic | later |
| Letterboxd | watched, liked | Your public diary feed (RSS) | Realistic | later |
| Instagram, Threads, Facebook, TikTok | liked, saved, watched | Export file ("Download your information"), dropped in a folder | Blocked by the service: no API for your own likes. Export only | 5 |
| Reddit saved and upvoted | saved, liked | Export file. Its API now needs approval | Export realistic, API uncertain | later |

Decisions:

- **X first, through its API with your key.** You named it, the API is the only way that keeps up without you, and an owned read costs little. The key is read from a file named in config, never code.
- **Not through the browser for polling.** Scrolling a signed-in feed by script breaks most services' terms and can get your account locked. The browser is for downloading an export you asked for, once.
- **Export files go in one drop folder**, `<data_dir>/signals/inbox/`. A reader per format (X archive, Takeout, Meta, TikTok) turns them into signals and moves the file to `done/`. Every "blocked by the service" source still gets in this way.
- **Connectors (#121) later.** None of these services is in its catalog today (Notion, Linear, Todoist, Atlassian, Calendly). When a service ships an official MCP server with a "my likes" tool, its reader becomes a thin wrapper over the connector.
- **Places you visit are not signals.** They already come in from the phone as visits.

## 2. Interests in the wiki

### Topic pages

- **A new page kind, `topic`.** An interest is not a person, device, project or place. This answers open question 1 in memory.md for topics. `Page` in the contract has no `kind`, so no contract change.
- **A new source kind, `signal`.** A fact about an interest cites a group of signals, like photos already do.
- **Made by a worker job, `taste`,** that reads new signals in batches of 20 and tags each with up to three topics, choosing from the topic pages that exist or naming a new one. Local model only, no tools.
- **A topic title is one to four words, letters and spaces only.** It is the only thing from signals that can ever leave the house (in a search, [section 3](#3-ideas)), so it has no room to carry anything else.
- **A new topic needs five signals over at least seven days** before it gets a page. One like is not an interest. Until then the tags wait in `<data_dir>/signals/pending.json`.
- **Creators get named in facts, never a person page.** Person pages are for the people in your life, and 400 channels would bury them.

### One fact per topic, month and kind

Not one fact per like. Same pattern as photos (`_places` in `importer.py`): one fact per group, rewritten only when its count changes.

```markdown
- **2026-11-28** Liked 14 posts about sourdough on X in November. [signal: X likes, November 2026](src:src_7a1e0c) ^fact_51c2
- **2026-11-30** Watched 3 baking films on the media server in November. [signal: Media server, November 2026](src:src_c09d44) ^fact_51d9
```

The fact's date is the last signal in the group. The source points at the group, whose members are the signal ids, so forgetting a source takes its facts with it.

### Weight

- **Computed from the monthly facts, never stored.** The index stays disposable (memory.md's main rule): it can be rebuilt from the pages.
- **weight = sum of (count × kind weight × 0.5^(age in days ÷ 60))**, age from each fact's date. Kind weights: saved, followed 3; watched, read 2; searched 1; liked 1; listened 0.5; visited 0.25. Listening and visiting are cheap acts, saving is a choice.
- **Three states:** *active* (weight 3 or more), *fading* (under 1 and nothing for 90 days), *past* (fading for 180 days). June rewrites the summary as it moves: "Into sourdough since March 2025, most in November 2026." then "Was into sourdough from 2025 to 2026." The page stays forever; who you were is history too.

### "Not into that anymore"

- **Said in chat** ("i'm done with sourdough"), June writes a `(you)` fact on the topic page: "Not into this anymore." It's your fact, so nothing June does removes it. From then on no ideas come from that topic, whatever the weight. Signals still count, for the history.
- **From the stream:** three Not now on one topic in 30 days, and June asks once with a card: "Stop bringing up sourdough?" Yes writes the same fact.
- **In the app:** adding the fact on the page (`PATCH /wiki/pages`, `add_facts`) does the same. No contract change.
- **Taking it back** is removing the fact. June never asks "still not into it?".

## 3. Ideas

A worker job, `ideas`, after `ahead` in the worker's order (memory and your day come first). One run makes at most one idea, which goes to the outbox ([section 5](#5-when-june-texts)) in the interesting lane.

### Pick

1. Active topics, minus any with "Not into this anymore", an idea in the last 7 days, or a Not now in the last 30.
2. Pick at random among the top five by weight, weighted. The top one every day gets old.
3. Pick a way to look, by what the topic is: **outward** (a place, an event, a release, a read), **at home** (on the media server, in your notebook's lists), or **your people** (a person page that shares the topic, a friend in town).

### Look

- **Outward uses Research (0.11):** a task with no memory, no accounts and its own throwaway browser. If Research isn't served yet, the job fetches one results page from a search address in config and reads the top three results through the browser's public egress, signed in nowhere.
- **The search words are built by code, not by a model:** the topic title and your home town (`[you] town`), as in "sourdough bakery Riverton". Nothing a liked post says can steer what leaves the house, so the gate can treat the question as June's own words from your data (`research.run`, `browsing`, Just do it by default). If the gate (#140) can't classify it that way, the job asks once for a 30-day `research.run` grant and asks again with one card when it ends.
- **Capped:** one look a day, 10 minutes and 30 pages (tighter than Research's 30 minutes and 100 pages).
- **At home and your people need no web.** The media server's API, the notebook and the wiki are enough.

### Check

A find becomes an idea only if all of these hold:

- **It is specific:** a named thing with a place and time, or a link to one thing. "Lots of bakeries nearby" is not an idea.
- **It's new to you:** not in your own signals (you liked the post about it, so you know), not already in your notebook, and not brought up before (same link or same name in `<data_dir>/ideas.jsonl` in 90 days).
- **It fits your days:** if it has a time, your calendar is free then, it's outside work hours, and it isn't in quiet hours. If it's somewhere, it's within `[ideas] most_km` (default 15) of home, or of where your calendar says you'll be that day.
- **It's still on:** the page was read today and the date is ahead.
- **It's checked (0.11 `checked`):** every name, number and date in the card's text appears in its sources (the page June read, the topic page, the calendar event). **An idea that fails is dropped, not sent with `checked: false`.** A friend doesn't text you a rumor.
- **The model at home says it's worth it:** asked "would they thank you for this?", with the topic page, the find and the day. Only a clear yes passes. This is the last gate, after the hard ones.

### Write

One stream card. The title is the find, the body is why you (one line), `sources` are the page (`web`, with `url`) and the event or person page it rests on. Its `stale_at` is when it starts, or three days for something with no date. Until 0.11's stream is served, it goes out as a check-in card (in the app, never a push) with Keep and Not now as `server` actions, which apps already draw as buttons. Later `from` gets its own value, `idea` ([section 16](#16-build-plan)). With a time, it can also go on June's calendar ([section 9](#9-calendar-reminders-and-the-notebook)).

### How many

- **One a day at first** (`[ideas] most_per_day = 1`), inside the interesting lane's daily limit.
- **Up to two a day** once 30 ideas have a Keep or reply rate over 50%. **Down to three a week** when it is under 20%. The rate decides, not the calendar.
- **No idea on a day with nothing good.** Zero is a fine answer, as with check-ins.

## 4. Like a friend texting

### Voice

On top of SOUL.md. Her voice beyond these texting rules, and how it grows over time, is `docs/personality.md`'s.

- **The thing first, then why you, in one line.** The card is normal case (SOUL.md, "Where the voice stops"); a reply in the side thread is lowercase chat.
- **Name the interest, never the evidence.** "you liked 14 posts about it" reads like being watched. A friend says "thought of you".
- **One thing.** Never a list, never "a few options".
- **A question only when June can act on the answer** ("want me to hold two?").
- **Exact where it counts:** the time, the price, the place. No "might be fun", no exclamation marks, none of the "Never like a bot" words.

Good:

1. *The ramen counter from that video opens on Alder St Friday.* Six seats, walk-in only, and you're free after 7.
2. *New season of the show you finished in March is on the media server.* Eight episodes, all there.
3. *Jazz trio at the Granary Thursday, $18.* Sam's into them too. Want me to put it on both calendars?

Bad:

1. "Hey! 👋 I noticed you've liked 14 posts about ramen lately, so here are some ramen spots you might enjoy!" A greeting, an emoji, the evidence quoted back, and a list.
2. "There's a food festival this weekend, could be fun!" Not tied to them, no place or time, "could be fun".
3. "Based on your interests, I've curated 5 articles about urban gardening." Bot words and a feed dump.

### A reply opens a side thread

Reply on the card starts a side thread (0.11, `from` `card`). June has the card's text and sources there, not the rest of main. "yes, two" goes on in that thread: the calendar proposal, the draft to Sam. Main stays clean.

### What she learns

Each idea's outcome goes in `<data_dir>/ideas.jsonl` with its topic and way of looking. When it's sent and whether you answered also go into the answer hours ([section 5](#5-when-june-texts)).

| What you did | Means | What changes |
|---|---|---|
| Keep | Useful | Topic up. That way of looking up. Counts toward two a day |
| Not now | No | The same thing never again in 90 days (0.11). That topic's ideas half as often for 30 days. Three in 30 days: "Stop bringing up …?" |
| Ignored (stale, no tap) | A soft no | A third of a Not now. Counts toward the back-off in [section 5](#5-when-june-texts) |
| Replied | The strongest yes | Topic up twice as much as Keep. What you said is chat, so it can become facts like any chat |
| Went (a visit or event later matches the idea) | Done | A fact on the topic page, "Went to the ramen counter on Alder St.", with the visit as source |

## 5. When June texts

The owner's rule: texts that always land at the same minutes ("always 5:30, always 5:46") read like a machine. June texts because something happened or she found something, at a time a person might.

Today a check-in looks 60 seconds after the server starts and then every `every_minutes` (30) on a fixed sleep (`await asyncio.sleep(self.interval)` in `checkins.py`), so every text lands on the same grid of minutes.

### Triggered, not timed

- **Things that happen make a candidate:** a Desk task you started finished, an approval is about to expire, an event moved or was cancelled by someone else, mail the inbox marks as needing you, it's time to leave for an event with a place, a wake-up of hers found news, an idea is ready. Each candidate has a lane ([section 6](#6-important-and-interesting)), its text, its sources, `earliest` and `stale_at`, and goes to one outbox, `outbox.py`.
- **The look stays as a net** for what no trigger catches, but its gap is drawn at random each time, between 20 and 70 minutes (`every_minutes` becomes the mean, 40), and the first look after a start comes 2 to 12 minutes in. Random numbers come through the clock module, so tests can seed them.

### Picking the minute

The outbox decides when an unprompted text goes out:

- **Never on a minute divisible by 5.** Round minutes look scheduled.
- **Never the same minute of the hour as another unprompted text that day.**
- **Never within 5 minutes of the time of day of an unprompted text on any of the last 6 days.**
- **An interesting text** is held for a good hour (below) and sent at a random minute in it that keeps these rules.
- **An important text** goes at once, moved at most 2 minutes earlier, never later, to keep the rules. If it can't, it goes on time anyway: on time beats pattern.
- **Times you set stay exact.** A reminder you set for 9:00, an alarm on the phone, a job you scheduled at a time: all fire on their minute. A time June picked herself ("I'll look Thursday") gets a random minute in the hour she picked.

### Learning when you answer

- **Per hour of the week** (168 buckets), June counts her unprompted texts: sent, opened, replied, ignored. *Opened:* an app device read Today or the chat, or opened the notification, while the text was there. *Replied:* a message in its thread, or in main within 2 hours. *Ignored:* neither before it went stale. Counts halve every 8 weeks, so a new job or a summer changes the table.
- **A bucket's score** is (replied + half of opened + 1) ÷ (sent + 2). While a bucket has fewer than 4 sends, it borrows from the hour before and after and the same hour on similar days (weekdays, weekends).
- **Interesting texts wait** for the best bucket before their `stale_at`, among those scoring at least your median.
- **Hours you never answer close.** A bucket with 4 or more sends and no open or reply gets no interesting text. One interesting text in ten may go to a bucket with fewer than 4 sends, inside waking hours, so the table keeps learning. Never to a closed one.
- **Back off.** Five unprompted texts ignored in a row: the interesting lane pauses for 3 days, then sends half its daily limit until you reply to one. One reply resets it. The important lane keeps going.
- **No piles.** At most two interesting texts wait at once; a third replaces the weaker. A text past its `stale_at` is dropped and logged as stale, never delivered late. After a night or a busy day you get the best one, not all of them.
- **Stored in `<data_dir>/answer-hours.json`.** It shows when you sleep and work, so it always stays home: never in a prompt to a cloud model, never in an export.

**Tests.**

- *No grid* (`server/tests/test_outbox.py`): a simulated week with a fake clock, a seeded random source and a model that always has something to say. No two unprompted texts in one day share a minute of the hour, none lands on a minute divisible by 5, none is within 5 minutes of the time of day of one on the 6 days before, and reminders you set fire on their exact minute.
- *Answer hours* (same file): a simulated owner who answers only 19:00 to 22:00 on weekdays. After 4 simulated weeks at least 80% of interesting texts land in those hours, none goes to a closed bucket, nothing interesting is sent in the 3 days after five ignored in a row, and no text is ever delivered after its `stale_at`.

## 6. Important and interesting

Two lanes, each with its own bar and its own rights.

**Important** is time-bound *and* costs something if missed: money (a bill, a fine, a fee), a commitment to a person (they're waiting, it's tonight), travel (leave now, the gate moved), health (an appointment), or access (an approval that expires, a package that needs a signature). **Interesting** is everything else: ideas, things she noticed, a follow-up that can wait.

### How she tells them apart

- **Rules first.** Important by rule: an approval expiring within 24 hours, time to leave for an event with a place, an event someone else moved or cancelled in the next 24 hours, a Desk task you started that finished, a wake-up whose look found what you asked her to watch for.
- **Then the model, with proof.** The model may mark anything else important only by naming a deadline within 48 hours and a cost, and the code checks both appear in its sources (a mail saying "due Friday, $45 late fee"). No deadline in the sources, no important.
- **Unsure is interesting.** A wrong important text interrupts you; a wrong interesting one waits a few hours.
- **You correct it.** Not now on an important text, or "that wasn't urgent" in its thread, makes that rule or that sender interesting from then on.

### What each lane may do

| | Important | Interesting |
|---|---|---|
| Bar | A deadline and a cost, from a rule or in its sources | Specific, new, fits your days, and the model at home says you'd thank her ([section 3](#3-ideas) for ideas) |
| When | At once, minute rules allowing | Held for a good hour, at an uneven minute |
| Push | Yes (`high`). In quiet hours only what 0.9 lets through: reminders you set, and `needs_you` that expires before quiet hours end | No, with one exception: once a day at most, in one of your best hours, when it would be stale before you'd likely open the app |
| Card | Yes | Yes (`normal`). A weak one (`low`) gets no card and waits for the next chat or the evening recap, and drops at `stale_at` |
| Daily limit | None, but each thing once. Again only if the deadline is closer and nothing happened | 3 a day in all, ideas included |
| Back-off | Never paused | Pauses after five ignored in a row ([section 5](#5-when-june-texts)) |

The lanes map onto the 0.11 stream: important is `priority` `high`, interesting `normal` or `low`.

**Test** (`server/tests/test_lanes.py`, table-driven): an approval expiring in 2 hours is important and pushes; a bill due tomorrow from a mail that names the amount is important; a newsletter with an event date is interesting; an idea for Saturday is interesting, held and never pushed at 3am; a candidate the model marks important without a deadline in its sources comes out interesting; the fourth interesting text in a day is not sent.

## 7. Nothing obvious, nothing stale

The owner's examples of what not to send: a reminder that your own birthday is next month, and a reminder to take an allergy shot when you plainly haven't touched that reminder in months. Both happen in today's code: `_birthday_cards` in `life.py` makes a card for every contact, your own card included, and `_due_reminders` passes overdue reminders of any age into the check-in prompt ("due 40 days ago").

### When it was last touched

Every fact and every reminder knows when you last confirmed it or acted on it:

- **Reminders from the phone:** the importer already compares each item with the version it kept, so it stamps `touched_at` whenever one changes (completed, edited, moved). Completing a repeating reminder moves its due date, which counts. No contract change; a `modified_at` from the phone in `data` would make it exact.
- **Facts:** a fact's date is already when its sources last said it. Confirming it (Confirm in Profile, saying it again in chat, a new source saying the same) writes it again with today's date and moves the old line to History, by memory.md's rule 2. No new field.
- **June's own reminders** (`schedule.py`): when you made it, and when you last replied to or acted on one of its firings.

### Trust fades

- **Freshness = 0.5^(days since touched ÷ half-life).** Half-lives: a reminder 30 days; a repeating reminder three of its periods; a fact about a routine (a habit, a treatment, an appointment) 90 days; a lasting fact (a birthday, family, where someone grew up) never fades.
- **A stale fact never starts a text.** Under 0.25 freshness it can still answer a question, with its date ("as of March, …").
- **A reminder goes dormant** when it is overdue and untouched for 30 days, or repeating and not done for three periods. A dormant reminder is out of check-ins, Today and the stream.
- **She asks once, then retires it.** When a reminder turns dormant, one card: "Still want the allergy shot reminder?" Keep touches it (30 more days). Drop marks it done in your Reminders app (`reminder_done`, with Undo; completing can be undone on the phone, removing can't). No answer in 7 days: it retires in June quietly and stays as it is on your phone. She never asks about the same reminder twice, and at most one such card a day. Touch it yourself later and it's live again.

### Never what you plainly know

- **Your own facts are never news.** Your own contact card (matched by `[you] name` or the phone's own card) makes no birthday card, and nothing on your own page or pinned profile is the subject of an unprompted text. The one exception is a deadline with a cost, in the important lane: a passport that expires before a trip you booked.
- **Other people's birthdays:** within 7 days (today's `BIRTHDAYS_AHEAD`), only for people you called family or a friend, or were in touch with in the last 90 days. Texted once, the day before or that morning.
- **What you just did isn't news:** an event you made in the last 24 hours, a reminder you wrote today, a post you liked. Unless something changed since (it moved, it sold out, Sam cancelled).
- **What the phone already says isn't repeated:** a reminder with an alarm, an event with an alert, at that time. June adds only what the phone can't: how long it takes to get there, a change, a clash.
- **Code filters first.** All of the above is taken out before the model sees the context, not left to a prompt line.

**Test** (`server/tests/test_stale.py`): with a fake clock, a reminder overdue and untouched for 90 days is not in the check-in context and makes no card; it made exactly one "Still want …?" card in its life; the owner's own contact never appears in birthday cards or the check-in context; a friend's birthday 30 days out does not appear; an event the owner made an hour ago is not in "worth telling".

## 8. Like a secretary: her own wake-ups

June says "I'll check Thursday whether it shipped" and does.

- **The tool:** `follow_up(when, why, look)`. `why` is one line you'll see ("Check whether the order shipped"); `look` is what she'll check when it fires. A wake-up can only look (read-only tools) and tell. Anything that acts is a scheduled task (`schedule_task`), as today.
- **The gate sees it as `reminder.write`, a reminder to herself,** so it falls under Reminders in autonomy, Just do it by default. It changes nothing outside June and can be cancelled. A wake-up that acts would be `job.create`, which asks.
- **When it fires,** June wakes in the thread where she promised it, with the `why` and what was said, does the look, and speaks only if there's news, through the outbox. No news: she drops it, or moves it once ("still not shipped, I'll look Monday") and then asks you.
- **Limits:** 20 of hers waiting (`MOST_BY_JUNE`, as today), 5 new a day, 60 days ahead at most, quiet hours respected, and one move each before she asks.
- **Where you see them:** Jobs (0.11), `by` `june`, `acts` `tells`, with the `why` as title, pause and delete. The message where she promised has a link to the job (`june://jobs/<id>`). Making one is in What June Did as `scheduled`, with Undo that cancels it.

### What this needs from `docs/sub-chats.md`

That doc is not up yet, and it owns the one wake queue (approvals, finished work, timers). Proactive June adds no second queue. It needs:

1. **A timer wake** with: id, time, the thread to wake in, a one-line `why`, who made it, and whether it was made after reading outside text.
2. **Waking in that thread**, with the `why` and the turn that made it, not in main.
3. **Kept across restarts**, with schedule.py's late rule (fires once when the server is back, up to a day late).
4. **Listed through Jobs** (0.11), so there is one list of everything June will do later.
5. **Cancel by id**, and at most one timer wake per thread per hour.

If the queue takes over `schedule.py`'s timers, `follow_up` is a thin tool over it.

## 9. Calendar, Reminders and the notebook

June has your calendar and your Reminders, and she should be able to put things on them without getting in the way. Today she only reads both. Contract 0.9 defines Reminders writes through phone tasks (`reminder_add`, `reminder_done`, `reminder_remove`), #142 and `ios/reminders` build them, and 0.11 defines calendar writes (`event_add`, `event_change`, `event_remove`), not built yet. `remind_me` stays June nudging you inside the app (`schedule.py`).

### Three kinds

| Kind | What it is | The test |
|---|---|---|
| **Event** | A time and a commitment | It has a date and time, *and* someone expects you there, you booked or paid, or you said you'll go ("dinner with Sam Thursday 8", "I'm going Friday") |
| **Reminder** | Something that must get done | You must do it, and something goes wrong if you don't: "pay the parking fine by Friday", "call the dentist", or you said "remind me", "I need to", "don't let me forget" |
| **Idea** | Optional, and hers | Anything June found herself, and anything you said as a wish: "want to see", "maybe", "sometime", "should check out" |

- **Who decided comes first.** Anything June found is an idea until you say yes. Only your own words or a booking make an event or a reminder.
- **Unsure is an idea.** A wrong idea costs you one tap to make it real. A wrong event on your real calendar costs a plan you trusted.

### Where each goes

- **Events go on your real calendar,** through the phone (`event_add`, 0.11): a proposal, or at once when the Calendar group is Just do it and nothing outside was read (#114).
- **Reminders go in your real Reminders,** through the phone (`reminder_add`, 0.9): Just do it by default, since it stays home and has Undo.
- **Ideas never go in your own calendars or lists.** A wish in your calendar reads like a promise. An idea gets a stream card, and if it has a time, an event on **June's own calendar**, "June", which you can show or hide in the Calendar app like any other. If it has no time, it goes in the notebook (below).
- **Ideas on June's calendar look tentative:** their own color, marked free so they don't block your time, no alerts ever, and in the notes only the find and its link, never why she thinks you'd like it.
- **They expire by themselves.** When an idea's date passes, June removes it from her calendar (`event_remove`).
- **Keep makes it real.** Keep on the card moves it to your calendar (`event_add` to yours, `event_remove` from hers) under the Calendar group's setting. An idea with no time becomes a reminder if you say when.

### Not in the way

- **At most 3 ideas a week on June's calendar** (`[ideas] most_on_calendar_per_week`), and at most one a day.
- **Never over an existing event**, with 30 minutes clear before and after, never in work hours (`[you] work_hours`, weekdays 09:00 to 18:00 by default, plus any event in the work space), never in quiet hours, and only in the next 14 days.
- **Ignored is Not now.** An idea whose date passes without Keep is removed and counts as Not now: the same thing never again in 90 days, its topic down.
- **Off until you turn it on.** June's calendar is made only when you switch on "Ideas on my calendar" in the app's settings. June offers it once, after five Keeps.
- **Her own events aren't yours.** Events from the "June" calendar come back through `/ingest` like any other, so the importer must skip them: they aren't your plans, aren't busy time, and are never mentioned as things you're doing.

### The notebook

The place for things: lists June keeps, like films to see, places to try, things for a free evening, books, gift ideas for Sam. The owner has been toying with June as a notebook; this is that.

- **The lists are wiki pages.** A new page kind, `list`, where each fact is one item: its date, the item, and where it came from. Done or removed items move to History with the date ("Watched 2026-12-05"). Reason: the wiki already has git, Undo, search, recall and the export, so a list is searchable in chat, cited in ideas, and readable in fifty years, with no new store.
- **Shown as an app.** A built-in app, Lists, draws the list pages with 0.9's blocks: a `list` block per list, an `action_id` per item for done, and a `form` to add one. Reason: Apps (#120) already give the phone a screen with no contract change. A `Page.kind` in the contract (memory.md already wants one) would let the wiki screen draw them later.
- **Jotting down:** in chat ("film: The Long Field", "try the dumpling place on 4th"), through Siri and Shortcuts (0.11 sends to chat in main, so "Tell June …" works), from the share sheet once the app has one, or in an Apple Notes folder named June, which the Mac reader already reads.
- **June files it with the same test as above.** An event goes to the calendar, a reminder to Reminders, a fact about a person to their page ("Sam is allergic to nuts"), a wish to the list it fits, and anything else to Inbox, a list that is also a page. She answers in one short line with where it went ("on films to see") and Undo, and making a new list is a fact you can see. Your own jots are `(you)` facts, so June never rewrites them.
- **The notebook feeds ideas.** A film on your list showing near you on a free evening is an idea at home, with no web search needed.

### What the contract and the phone need

For a later `contract` PR, not an edit here:

1. **A calendar of June's own.** 0.11 says June never makes a calendar. Add a phone task `calendar_add` (`{ "calendar": { "title": "June", "color" } }`, answered with the calendar's `external_id`), sent once when you switch ideas on, and a setting for the switch (`/settings/ideas`, or a field in an existing settings object).
2. **`availability` on `event_add`** (`"free"` for ideas), so they don't show you as busy.
3. **The calendar's name on ingested events** (`IngestItem.data.calendar`), so the server can skip June's own events.
4. **Stream cards that point at an event:** `stream.event_id` on an idea that's on her calendar, so Keep and Not now on either act on both.
5. **On the phone:** create the calendar on the account you pick, honor `availability`, and keep reporting `external_id` as 0.11 says.

It lands in [step 6](#16-build-plan).

## 10. Doing, not only telling

The rule: **June prepares what changes nothing outside before the card goes out. What changes something follows its autonomy group (#114). Keep on the card is how you take it** (0.11: Keep is the `approve` action when the card offers something).

| Idea | Arrives with | Gate kind, group, default | You tap |
|---|---|---|---|
| An event with a time | The event, tentative on June's calendar if it's on, ready for yours | `calendar.write`, Calendar, Ask me | Keep approves it. Under Just do it it's on your calendar at once, in What June Did with Undo |
| Goes better with a friend | A draft to them | `mail.draft`, Drafts, Just do it (stays home) | Keep opens the draft. Sending always asks (`sending` floor) |
| Tickets open later | A reminder for when they open | `reminder.write`, Reminders, Just do it (stays home) | Nothing, it's set. Undo in What June Did |
| A table or tickets | Nothing held yet. The card offers Book | `browser.submit`, Forms, Ask me; money: `purchase`, Ask me with Face ID | Book starts it in the side thread and ends in an approval card |
| On the media server | A link to play it | Nothing changes | Play |

- **No speculative bookings.** Holding a table and cancelling is rude to the restaurant, and keeping a browser session open for hours for each idea wastes the machine. Booking starts when you tap.
- **Nothing an idea prepares is sent, bought or booked without you,** unless a group is Just do it and it stays home. Money always asks (0.10 floor).

## 11. The wiki as who you are

### The article

A readable article about you, built from the facts, in the wiki's own git repository under `data/wiki/about/`, one markdown file per section:

| Section | Built from |
|---|---|
| Life | Facts that are life events (born, moved, studied, started a job), in order |
| People | The person pages with the most facts and the most recent ones, with what they are to you (your answers to June's questions) |
| Places | Home, the places you go most, trips |
| Work | Projects and work pages |
| Tastes | Topic pages, with the years each was active: "Into sourdough from 2025 to 2026", and the notebook's lists |
| Timeline | Year by year, one to three lines each, from day lines and dated facts |

- **Every sentence cites its facts** with a footnote (`[^fact_51c2]`), and each fact has its sources. Before a sentence is saved, every name, number and date in it must appear in the facts it cites (the summary check in memory.md). A sentence that fails is left out.
- **Your edits always win.** Each section has `by: june` or `by: you` in its header, like `summary_by`. June never rewrites a section you edited. When its facts change she offers the new sentences as a card; you take them or not.
- **Rebuilt by the worker in idle time,** on the model at home: a section when the facts it cites or covers change, at most once a week each. A year in the timeline is frozen 90 days after it ends, unless a fact from that year changes. Each rewrite is a commit with Undo in Learned.
- **A cloud model never sees the article whole.** Sentences carry the categories of their facts, and `shielded` drops them like page facts.

### The export

`june-server export <folder> [--preset everything|who-i-was]`, later a button in Setup. A plain folder:

```
june-2026-12-02/
  README.txt         what this is and how to read it, no software needed
  index.html         the article: plain HTML, no scripts, links work offline
  about/*.md         the article as markdown
  pages/**/*.md      every wiki page as it is, lists included (opens in any editor, or Obsidian)
  pages/**/*.html    the same pages as HTML, linked to each other
  timeline.csv       date, text, page, source
  facts.jsonl        every fact with its source, one per line
  sources/           what the facts cite: .txt notes, .eml mail, .ics events (preset "everything" only)
  photos/            the photos facts point at, as JPEG
  SHA256SUMS.txt     a checksum for every file
```

- **Formats that need no June in fifty years:** UTF-8 text, markdown, HTML without scripts, CSV, JSON lines, JPEG, `.eml`, `.ics`. Each has many readers today and is simple enough to read by hand.
- **Two presets.** *Everything* is your own backup. *Who I was* is the article, pages, facts, lists, your own writing and photos, without the raw mail and messages from other people. Their private words weren't given to you to pass on.
- **Built from the current pages only.** The export never ships the wiki's git history, chat logs or the indexes. Forgetting a fact today is a new commit, so its words stay in `git log -p` and in other stores; the export reads none of them.
- **Forgotten stays forgotten,** in the export and for whoever opens it after you die. So the export depends on the real erase (a server PR offered separately, which removes forgotten words from git history and the other stores) landing first.

### After you die

Under [Open questions](#open-questions). June designs no cryptography here.

## 12. Coming back after months away

If you don't touch June for months, the next time you do she should understand you, not hand you a backlog.

- **Away** means no message and no app open for 14 days.
- **While you're away the wiki keeps growing.** Signal readers keep polling, the worker keeps importing, tagging topics and rebuilding article sections, and weights keep fading by date, so what you were into before you left fades and what you're into now rises. Stale reminders retire quietly by the rules in [section 7](#7-nothing-obvious-nothing-stale), with no cards piling up.
- **Texts stop piling up.** From day 14 the interesting lane makes nothing: no ideas, no check-in cards. The important lane keeps only reminders you set and approvals about to expire. No "you've been away" push, ever.
- **Your return gets one message.** On the first open or message after 14 days away, June rebuilds the "about you" digest ([section 13](#13-answers-that-use-what-she-knows)) before she answers anything, then sends one short message with at most two things that changed in your life while you were gone, from the wiki: a topic that rose, a place you went a lot, a person who came up. If you wrote first, she answers you first, and adds it as its own short message only if your message didn't already cover it.
- **No recap.** No "long time no see", no count of days, no list of what she did (What June Did is there if you look), no backlog of ideas.

Good: *"you got into bouldering while i wasn't looking. the gym on 3rd does a beginners' night thursdays"*

Bad: "Welcome back! It's been 97 days. While you were away I filed 412 emails, made 3 apps and found 26 ideas for you."

**Test** (`server/tests/test_return.py`): 90 simulated days with no opens while signals keep coming. During the absence no interesting card is made after day 14; on return exactly one unprompted message goes out, no card older than its `stale_at` is shown, and the digest's top topics are the ones from the last 30 days of signals.

## 13. Answers that use what she knows

Today chat recalls four pages by keyword (`RECALL_PAGES = 4`, `recall` in `brain.py`). "what should we do saturday" names no page, so June answers like anyone would. Four changes, each measured:

1. **A short "about you" digest, always in the prompt,** after the pinned profile (0.11): your home town, the five most active topics with one line each, the people you see most, and the notebook's lists by name. At most 1,500 characters, rebuilt daily, so the start of the prompt stays the same and can be cached. The profile wins where they differ: it's yours.
2. **Recall by meaning:** the vector search memory.md already designs (full text plus vectors, merged by rank). It finds the sourdough page for "anything good to bake this weekend".
3. **A budget, not a count:** recall fills up to 6,000 characters of notes instead of four pages, and a page found brings its most linked page's summary along.
4. **A line in the prompt:** when they ask for a suggestion, pick from what you know about them, and say what it rests on in a few words.

### What to measure

With the memory test set and runner (#135, merged, `evals/memory_eval.py`):

- **A new kind, `taste`:** an open question ("what should I watch tonight?") whose `accept` lists your interests and notebook items, and whose `reject` lists the ones you said you're done with. It is the `change` kind for tastes: holding on to an old taste fails.
- **"Found without the name":** for questions that don't name their page, was the page in the top results? This is the number the digest and vectors should move.
- **Gates for shipping a recall change:** right answers up, invented not up, `taste` right up, and time to first word on the GPU box no more than 10% slower.
- **A `--no-digest` flag**, so the digest's part can be told apart from the search's.

## 14. Trust

- **Nothing leaves home but three things:** the polls to your own accounts (the service has that data already), an idea's search words (a topic title and your town), and what you choose to put on a synced calendar or list (iCloud syncs June's calendar like any other; its events carry only the find and its link). Raw signals, topic and list pages, the outbox, the answer hours, the ideas log and the article stay in `data_dir`. Pushes go through Apple and say the title only, or "June has something for you" with private notifications on.
- **What a cloud brain may see (`privacy.py`).** Each signal source is a source id that `never_send` takes, and every one starts in it. Browser history and searches always stay home and can't be taken out of `never_send`, like recordings: they show health, money and private worries more than any other source. Topic facts carry their source's category, so `shielded` drops them for a cloud model and a topic page with nothing left disappears. The digest is built twice, one for home and one from what may go. The answer hours never go.
- **Until signal sources are in Setup ([step 5](#16-build-plan)),** signals never go to a cloud model at all, and the taste and ideas jobs run only on the model at home.
- **Rate limits:** X polled every 3 hours with a monthly read cap in config. One idea look a day. Interesting texts 3 a day, one push at most. Three ideas a week on June's calendar. Five new wake-ups a day, 20 waiting. One article section rewrite a week each. Taste and ideas run below the worker's other jobs and keep its GPU rules (backing off, quiet hours, chat first).
- **In What June Did:** only changes. A wake-up set (`scheduled`, Undo cancels), an event or reminder added (`made`), an idea put on or taken off June's calendar (`made`, `removed`), a draft saved (`made`), a jot filed (`remembered`, Undo removes it), "not into this anymore" written from chat (`remembered`). Reads (polls, searches) are not listed; they're in the gate's log. New topic and list pages are in Learned, with Undo, like other pages the worker makes.
- **Injection:** signal titles are fenced and never reach a prompt with tools. Topic titles are four words of letters at most. Search words are built by code. A card's text is checked against its sources.
- **Off switches:** `[signals] enabled`, each source off and forgotten (`DELETE /sources/{id}?forget=true` takes its raw signals and facts), the ideas job paused in Jobs, and "Ideas on my calendar" off, which removes June's calendar's events.

### What this needs from the memory security review

That review is read-only and covers how what June knows could leave the machine. This design adds new kinds of data, and needs it to say:

1. **Every way out** for signals, topic and list pages, the digest, the article, the export and the answer hours, including any path this doc doesn't name: June's own MCP server (`docs/mcp.md`), the web client, backups, logs and crash reports.
2. **Whether `shielded` and `never_send` reach the new kinds:** page kinds `topic` and `list`, source kind `signal`, the digest and the article, in every place a cloud model or an outside client can read the wiki.
3. **That the answer-hours table can't be read** through any route, tool or export. It's a map of when you sleep and work.
4. **Where an export may be written.** It's plain text. Whether to refuse synced folders by default, and whether *Who I was* should be locked (open question 6).
5. **That logs never hold** signal titles, notebook items or idea text, only counts and ids.
6. **That search words can't carry wiki text:** the code-built template is the only path from a topic title to the web, and Research's question path takes nothing else.

## 15. How we know it works

One check for each of the owner's requirements, each runnable in `server/tests` with a fake clock and a seeded random source (no model needed: the rules run before any model call).

| Requirement | Check |
|---|---|
| No clock-shaped texts | In a simulated week no two unprompted texts in a day share a minute of the hour, none is on a minute divisible by 5, none repeats a time of day within 5 minutes across 6 days, and set reminders fire on their exact minute |
| Learn when you answer | An owner who answers only on weekday evenings gets at least 80% of interesting texts then after 4 weeks; nothing goes to a closed hour; nothing interesting for 3 days after five ignored; nothing delivered past `stale_at` |
| Interesting and important | The table of cases in [section 6](#6-important-and-interesting) lands in the right lane, and an interesting text never pushes outside its one exception |
| Nothing obvious, nothing stale | A reminder untouched for 90 days is never sent again and asked about once; your own birthday never appears |
| Coming back | After 90 days away, one message on return, nothing older than its `stale_at`, and the digest reflects the last 30 days |

The memory test set (#135) covers what the model says: `taste` questions in [section 13](#13-answers-that-use-what-she-knows).

## What only June can do

A cloud feed sees one company's app and is paid by the hour you spend in it. June is at home and sees more:

- **Across services.** Your likes on X, what you watched at home and what you saved to read, as one picture.
- **Your days.** She only brings up what fits your calendar and where you'll be, and texts when you tend to answer.
- **Your people.** "Sam's into them too" comes from your messages and contacts, which no feed has.
- **No reason to keep you scrolling.** One idea a day, judged by Keep, not time spent. No ads.
- **She acts.** The calendar event, the draft to a friend, the booking, with your OK.
- **You can read why.** Every interest is a page with dated facts and sources, which you can edit or end.
- **Nothing about you is sold** or trains anyone else's model.

## 16. Build plan

Server work is pond's, app work is work's. Each step is one PR into `main` with tests against a fake service. Seven steps rather than six, because the owner's requirements on timing, lanes and staleness are a PR of their own.

| # | Step | Files | Contract |
|---|---|---|---|
| 1 | **The smallest loop: X likes, topics, one idea a day.** X reader with your key, polled every 3 hours; `topic` pages and monthly facts; weight; the ideas job looking outward once a day (Research if served, else one search page through the browser); one check-in-style card with Keep and Not now as `server` actions, in the app only. Signals never go to a cloud model | `server/src/june_server/signals/__init__.py`, `signals/x.py`, `ideas.py`, `worker.py` (jobs `taste`, `ideas`), `memory/pagefile.py` (`topic`, `signal`), `config.py` (`[signals.x]`, `[ideas]`, `[you] town`), `server/docs/signals.md`, `server/tests/fake_x.py`, tests | None |
| 2 | **When and what.** The outbox: triggered candidates, uneven looks, minute rules, answer hours, back-off, no piles; the two lanes; idea feedback (Keep, Not now, ignored, replied, went); "Stop bringing up …?"; reply opens a side thread | `outbox.py`, `checkins.py`, `ideas.py`, `clock.py` (seeded random), `routes/today.py`, `server/tests/test_outbox.py`, `test_lanes.py` | Small `contract` PR: `stream.from` `idea` and `stream.topic` (a page id) |
| 3 | **Nothing stale, and her own wake-ups.** `touched_at` on reminders, fact confirmation, dormant reminders and the one question, your own card out of birthdays, "what you just did" and "what the phone says" filters; `follow_up` on the sub-chats wake queue, listed in Jobs | `importer.py`, `life.py`, `checkins.py`, `agent_tools.py`, the wake queue's module, `server/tests/test_stale.py` | None |
| 4 | **Answers that use what she knows, and coming back.** The digest, vector recall, the character budget, the prompt line, away and return; `taste` questions and "found without the name" in the runner | `brain.py`, `state.py`, `memory/index.py`, `outbox.py`, `evals/memory_eval.py`, `server/docs/evals.md`, `server/docs/memory.md`, `server/tests/test_return.py` | None |
| 5 | **More sources, in Setup.** Media server, YouTube likes, export-file drop folder (X archive, Takeout, Meta, TikTok), browser history from the Mac; each a source you connect, forget and keep home | `signals/media.py`, `signals/youtube.py`, `signals/files.py`, `signals/browser.py`, `routes/setup.py`, `privacy.py`; `ios/` Setup rows | `contract` PR: signal sources in `Setup.sources` and `never_send`, and browser history as always home |
| 6 | **Calendar, Reminders and the notebook.** The three kinds and the filing test; June's calendar with its limits; `list` pages and the Lists app; jotting from chat, Siri, share and Apple Notes; ideas that arrive with the action ready | `filing.py`, `ideas.py`, `memory/pagefile.py` (`list`), `apps/lists` (built-in app), `importer.py` (skip June's calendar), `phone.py`, `proposals.py`; `ios/` calendar writes and June's calendar | `contract` PR: `calendar_add`, `availability`, the calendar's name on ingest, `stream.event_id`, the ideas setting |
| 7 | **The article and the export.** `about/` sections with footnotes and the grounding check, `by: you` sections, rebuild rules; `june-server export` with both presets, from current pages only. **Depends on the real erase landing first** | `memory/article.py`, `worker.py` (job `article`), `cli.py`, `export.py`, `server/docs/memory.md` | None for the export. A `contract` PR later for reading the article in the app |

## Open questions

1. **How does X get in?** Recommended: the official API with your own key (owned reads, cents a month), so likes keep coming without you. Or: the archive export by hand every few months (free, always behind). Or: the browser (not recommended, it can get the account locked).
2. **Second source?** Recommended: the home media server (free, never leaves the house, real times). Then YouTube likes, then music.
3. **Browser history at all?** Recommended: yes, in step 5, always home, with a skip list (banks, health, mail, adult sites), searches and pages only, and raw entries kept 90 days instead of a year.
4. **Pushes for interesting things?** Recommended: none for the first month, cards only. Then the one-a-day exception in [section 6](#6-important-and-interesting), once you keep at least half of what she sends.
5. **How long are raw signals kept?** Recommended: one year; the monthly facts keep the history.
6. **Who may open the wiki after you die, and how?** Recommended: name one or two people, ahead of time, in June's settings. Each month June writes a *Who I was* export, locked to those people, kept on a backup disk at home with one copy where your executor can find it. Your executor, not June, decides when they get it. Nobody gets live access to June or your accounts.
7. **Does June ever speak as you after you die?** Recommended: no. The article is who you were; a June that answers in your voice is a different thing, and only you could choose it, explicitly, in writing.
8. **Should an idea say what it's based on?** Recommended: name the interest ("the ramen place from that video"), never the count ("you liked 14 posts").
9. **Ideas on the calendar from the start?** Recommended: off until you switch it on; June offers it once, after five Keeps.
10. **Where does June's calendar live?** Recommended: your iCloud account, so it shows on the Mac and the watch too. Its events carry only the find and its link, so syncing them shows Apple nothing about your signals. The other choice is on the phone only.
11. **Work hours: set or learned?** Recommended: set in config (weekdays 09:00 to 18:00 by default), plus any event in the work space counts as busy. Learning them from the calendar can come later.
12. **Facts that are "mine only"?** Should you be able to mark a fact "mine only, never in the export" without forgetting it? Recommended: yes, as a mark only you can set on a fact, next to `(you)`. June still uses it while you're alive; every export preset leaves it out.

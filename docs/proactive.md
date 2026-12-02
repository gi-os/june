# Proactive June

**Status:** design only. Nothing here is built. It builds on check-ins (`checkins.py`), the schedule (`schedule.py`), the background worker (`worker.py`, [worker.md](../server/docs/worker.md)), the wiki ([memory.md](../server/docs/memory.md)), and three things in flight: the stream, jobs and notifications in contract 0.11 (#139), autonomy settings (#114, contract 0.10), and the wake queue in `docs/sub-chats.md` (not merged yet, see [section 5](#5-like-a-secretary-her-own-wake-ups)). All names, places and samples here are invented.

June should wake up on her own and tell you things, like a secretary who keeps your days and a friend who texts "want to go do this?". To do the second she has to know what you like, look outward for it, and learn from what you do with what she sends.

## The vision against what exists

| Part of the vision | What already does it | What's missing |
|---|---|---|
| Wakes up on her own and tells you things | Check-ins every 30 minutes (`checkins.py`), in the app only. Look-ahead notes from the worker | Push (#119, #133, open). One stream with Keep and Not now (0.11, #115) |
| Like a secretary | Reminders and Desk tasks at a time or on a repeat (`schedule.py`). Check-ins see calendar, reminders, approvals, finished tasks | June setting her own follow-ups ("I'll check Thursday") with a reason, and a place to see them (Jobs, 0.11) |
| Like a friend who texts | Nothing | Ideas: looking outward for things you'd like, checked against your days |
| Sees what you do online | Nothing reads likes, saves, watch, listen or search history | Signals in: one item type, a reader per source |
| Bases what she brings up on it | Check-ins look only at the calendar side of life | Interests in the wiki, weighted and dated. An ideas job that uses them |
| Knows everything about you | Wiki pages with sourced facts in git. Importer (contacts, calendar, reminders, photos, visits). Mail and Messages | Pages for interests (`topic`). Signals as a source |
| A Wikipedia of one person that outlasts you | Pages, facts, history, links, all in git | A readable article built from the facts. An export anyone can open without June |
| Better than a cloud feed | Nothing | See [What only June can do](#what-only-june-can-do) |
| No generic answers | Chat recalls 4 pages by keyword (`recall` in `brain.py`). The pinned profile (0.11) | Recall that finds pages without their name, and an always-there summary of you. Measured with the memory test set |
| Does things, not only informs | Proposals, drafts, the gate (#140), autonomy (#114) | Ideas that arrive with the action ready |

## The loop

```
 signals in ──► into the wiki ──► ideas out ──► the stream ──► feedback back in
 likes, saves,   topic pages,     one a day,     a card with     Keep, Not now,
 watched,        monthly counts,  checked        Keep and        ignored, replied
 listened...     weight           against your   Not now         └─► weight, pace,
                                  days                               topics
```

Every arrow runs at home on the model at home. Only search words for an idea, and the requests that read your own accounts, leave the house.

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
- **Searches and visits from the browser are signals too, but always stay home.** See [Trust](#9-trust).

### Sources, and how each gets in

Ways in: a **connector** June signs in to as you (#121), **the browser** she drives, an **export file** you download from the service, an **MCP server** (`mcp_client.py`), **the phone** (`POST /ingest`), or a **local API** at home.

| Source | Kinds | Way in | Today (check again before building) | Step |
|---|---|---|---|---|
| X likes | liked | Official API with your own developer key: `liked_tweets` is an "owned read" on pay-per-use pricing, polled every 3 hours. The archive's `like.js` through the drop folder, for the past | Realistic. Costs cents a month at one person's volume. No time on likes | 1 (archive: 4) |
| Home media server (Jellyfin or Plex) | watched | Its API on the home network, with a token | Realistic, free, never leaves the house | 4 |
| YouTube likes | liked | YouTube Data API, read-only scope, signed in as you | Realistic. A Google app left in "testing" signs out every 7 days, so publish it unverified | 4 |
| YouTube watch history | watched | Google Takeout export (can repeat every 2 months) | Blocked by the service: no API since 2016. Export only | 4 |
| Apple Music, Podcasts | listened | The phone (MusicKit recently played), through `/ingest` | Realistic, needs an app change and a contract change | later |
| Spotify | listened, saved | Web API: recently played (last 50) polled hourly, saved tracks | Realistic with Premium. Development mode now caps users and may shrink the endpoints it gives new apps | later |
| Last.fm | listened | Its API with a free key | Realistic if you already scrobble | later |
| Browser history (Safari, Chrome on the Mac) | visited, searched | The Mac reader reads the history database. It already has Full Disk Access for Messages and Notes | Realistic. The most sensitive source of all | 4 |
| Reading (Readwise Reader, Apple Books highlights) | saved, read | Readwise API key; Apple Books from the Mac | Realistic | later |
| Letterboxd | watched, liked | Your public diary feed (RSS) | Realistic | later |
| Instagram, Threads, Facebook, TikTok | liked, saved, watched | Export file ("Download your information"), dropped in a folder | Blocked by the service: no API for your own likes. Export only | 4 |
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

A worker job, `ideas`, after `ahead` in the worker's order (memory and your day come first). One run makes at most one card.

### Pick

1. Active topics, minus any with "Not into this anymore", an idea in the last 7 days, or a Not now in the last 30.
2. Pick at random among the top five by weight, weighted. The top one every day gets old.
3. Pick a way to look, by what the topic is: **outward** (a place, an event, a release, a read), **at home** (on the media server, in your reading list), or **your people** (a person page that shares the topic, a friend in town).

### Look

- **Outward uses Research (0.11):** a task with no memory, no accounts and its own throwaway browser. If Research isn't served yet, the job fetches one results page from a search address in config and reads the top three results through the browser's public egress, signed in nowhere.
- **The search words are built by code, not by a model:** the topic title and your home town (`[you] town`), as in "sourdough bakery Riverton". Nothing a liked post says can steer what leaves the house, so the gate can treat the question as June's own words from your data (`research.run`, `browsing`, Just do it by default). If the gate (#140) can't classify it that way, the job asks once for a 30-day `research.run` grant and asks again with one card when it ends.
- **Capped:** one look a day, 10 minutes and 30 pages (tighter than Research's 30 minutes and 100 pages).
- **At home and your people need no web.** The media server's API, the reading list, and the wiki are enough.

### Check

A find becomes a card only if all of these hold:

- **It is specific:** a named thing with a place and time, or a link to one thing. "Lots of bakeries nearby" is not an idea.
- **It's new to you:** not in your own signals (you liked the post about it, so you know), and not brought up before (same link or same name in `<data_dir>/ideas.jsonl` in 90 days).
- **It fits your days:** if it has a time, your calendar is free then and it isn't in quiet hours. If it's somewhere, it's within `[ideas] most_km` (default 15) of home, or of where your calendar says you'll be that day.
- **It's still on:** the page was read today and the date is ahead.
- **It's checked (0.11 `checked`):** every name, number and date in the card's text appears in its sources (the page June read, the topic page, the calendar event). **An idea that fails is dropped, not sent with `checked: false`.** A friend doesn't text you a rumor.
- **The model at home says it's worth it:** asked "would they thank you for this?", with the topic page, the find and the day. Only a clear yes passes. This is the last gate, after the hard ones.

### Write

One stream card. The title is the find, the body is why you (one line), `sources` are the page (`web`, with `url`) and the event or person page it rests on. `priority` `normal`. Until 0.11's stream is served, it goes out as a check-in card (in the app, never a push) with Keep and Not now as `server` actions, which apps already draw as buttons. Later `from` gets its own value, `idea` ([section 10](#10-build-plan)).

### How many

- **One a day at first** (`[ideas] most_per_day = 1`), inside the stream's pace (quiet hours, three at a time).
- **Up to two a day** once 30 ideas have a Keep or reply rate over 50%. **Down to three a week** when it is under 20%. The rate decides, not the calendar.
- **No idea on a day with nothing good.** Zero is a fine answer, as with check-ins.

## 4. Like a friend texting

### Voice

On top of SOUL.md:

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

### When it pushes and when it waits

- **Waits by default.** An idea is `normal`: a card, no notification. You see it when you open Today.
- **Pushes only when it would be gone otherwise:** it ends or sells out within 48 hours, your calendar is free for it, and you kept at least half of this topic's ideas. Then `high`, under the `suggestions` kind. At most one idea push a day.
- **Never** in quiet hours, during an event on your calendar, or within 15 minutes of you writing to June (the check-in rule, `CHAT_QUIET`).
- **Timed for the thing:** a weekend idea goes out Thursday or Friday, between 11:00 and 20:00. An evening idea never after it starts.

### A reply opens a side thread

Reply on the card starts a side thread (0.11, `from` `card`). June has the card's text and sources there, not the rest of main. "yes, two" goes on in that thread: the calendar proposal, the draft to Sam. Main stays clean.

### What she learns

Each idea's outcome goes in `<data_dir>/ideas.jsonl` with its topic and way of looking.

| What you did | Means | What changes |
|---|---|---|
| Keep | Useful | Topic up. That way of looking up. Counts toward two a day |
| Not now | No | The same thing never again in 90 days (0.11). That topic's ideas half as often for 30 days. Three in 30 days: "Stop bringing up …?" |
| Ignored (gone at the end of the day, no tap) | A soft no | A third of a Not now. Five ignored in a row, of any topic: ideas pause for a week, and June says so once |
| Replied | The strongest yes | Topic up twice as much as Keep. What you said is chat, so it can become facts like any chat |
| Went (a visit or event later matches the idea) | Done | A fact on the topic page, "Went to the ramen counter on Alder St.", with the visit as source |

## 5. Like a secretary: her own wake-ups

June says "I'll check Thursday whether it shipped" and does.

- **The tool:** `follow_up(when, why, look)`. `why` is one line you'll see ("Check whether the order shipped"); `look` is what she'll check when it fires. A wake-up can only look (read-only tools) and tell. Anything that acts is a scheduled task (`schedule_task`), as today.
- **The gate sees it as `reminder.write`, a reminder to herself,** so it falls under Reminders in autonomy, Just do it by default. It changes nothing outside June and can be cancelled. A wake-up that acts would be `job.create`, which asks.
- **When it fires,** June wakes in the thread where she promised it, with the `why` and what was said, does the look, and speaks only if there's news. No news: she drops it, or moves it once ("still not shipped, I'll look Monday") and then asks you.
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

## 6. Doing, not only telling

The rule: **June prepares what changes nothing outside before the card goes out. What changes something follows its autonomy group (#114). Keep on the card is how you take it** (0.11: Keep is the `approve` action when the card offers something).

| Idea | Arrives with | Gate kind, group, default | You tap |
|---|---|---|---|
| An event with a time | The event, ready for your calendar | `calendar.write`, Calendar, Ask me | Keep approves it. Under Just do it it's already there, in What June Did with Undo |
| Goes better with a friend | A draft to them, in your words and theirs | `mail.draft`, Drafts, Just do it (stays home) | Keep opens the draft. Sending always asks (`sending` floor) |
| Tickets open later | A reminder for when they open | `reminder.write`, Reminders, Just do it (stays home) | Nothing, it's set. Undo in What June Did |
| A table or tickets | Nothing held yet. The card offers Book | `browser.submit`, Forms, Ask me; money: `purchase`, Ask me with Face ID | Book starts it in the side thread and ends in an approval card |
| On the media server | A link to play it | Nothing changes | Play |

- **No speculative bookings.** Holding a table and cancelling is rude to the restaurant, and keeping a browser session open for hours for each idea wastes the machine. Booking starts when you tap.
- **Nothing an idea prepares is sent, bought or booked without you,** unless a group is Just do it and it stays home. Money always asks (0.10 floor).

## 7. The wiki as who you are

### The article

A readable article about you, built from the facts, in the wiki's own git repository under `data/wiki/about/`, one markdown file per section:

| Section | Built from |
|---|---|
| Life | Facts that are life events (born, moved, studied, started a job), in order |
| People | The person pages with the most facts and the most recent ones, with what they are to you (your answers to June's questions) |
| Places | Home, the places you go most, trips |
| Work | Projects and work pages |
| Tastes | Topic pages, with the years each was active: "Into sourdough from 2025 to 2026" |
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
  pages/**/*.md      every wiki page as it is (opens in any editor, or Obsidian)
  pages/**/*.html    the same pages as HTML, linked to each other
  timeline.csv       date, text, page, source
  facts.jsonl        every fact with its source, one per line
  sources/           what the facts cite: .txt notes, .eml mail, .ics events (preset "everything" only)
  photos/            the photos facts point at, as JPEG
  SHA256SUMS.txt     a checksum for every file
```

- **Formats that need no June in fifty years:** UTF-8 text, markdown, HTML without scripts, CSV, JSON lines, JPEG, `.eml`, `.ics`. Each has many readers today and is simple enough to read by hand.
- **Two presets.** *Everything* is your own backup. *Who I was* is the article, pages, facts, your own writing and photos, without the raw mail and messages from other people. Their private words weren't given to you to pass on.

### After you die

Under [Open questions](#open-questions). June designs no cryptography here.

## 8. Answers that use what she knows

Today chat recalls four pages by keyword (`RECALL_PAGES = 4`, `recall` in `brain.py`). "what should we do saturday" names no page, so June answers like anyone would. Four changes, each measured:

1. **A short "about you" digest, always in the prompt,** after the pinned profile (0.11): your home town, the five most active topics with one line each, the people you see most. At most 1,500 characters, rebuilt daily, so the start of the prompt stays the same and can be cached. The profile wins where they differ: it's yours.
2. **Recall by meaning:** the vector search memory.md already designs (full text plus vectors, merged by rank). It finds the sourdough page for "anything good to bake this weekend".
3. **A budget, not a count:** recall fills up to 6,000 characters of notes instead of four pages, and a page found brings its most linked page's summary along.
4. **A line in the prompt:** when they ask for a suggestion, pick from what you know about them, and say what it rests on in a few words.

### What to measure

With the memory test set and runner (#135, merged, `evals/memory_eval.py`):

- **A new kind, `taste`:** an open question ("what should I watch tonight?") whose `accept` lists your interests, and whose `reject` lists the ones you said you're done with. It is the `change` kind for tastes: holding on to an old taste fails.
- **"Found without the name":** for questions that don't name their page, was the page in the top results? This is the number the digest and vectors should move.
- **Gates for shipping a recall change:** right answers up, invented not up, `taste` right up, and time to first word on the GPU box no more than 10% slower.
- **A `--no-digest` flag**, so the digest's part can be told apart from the search's.

## 9. Trust

- **Nothing leaves home but two things:** the polls to your own accounts (the service has that data already) and an idea's search words (a topic title and your town). Raw signals, topic pages, the ideas log and the article stay in `data_dir`. Pushes go through Apple and say the title only, or "June has something for you" with private notifications on.
- **What a cloud brain may see (`privacy.py`).** Each signal source is a source id that `never_send` takes, and every one starts in it. Browser history and searches always stay home and can't be taken out of `never_send`, like recordings: they show health, money and private worries more than any other source. Topic facts carry their source's category, so `shielded` drops them for a cloud model and a topic page with nothing left disappears. The digest is built twice, one for home and one from what may go.
- **Until signal sources are in Setup ([step 4](#10-build-plan)),** signals never go to a cloud model at all, and the taste and ideas jobs run only on the model at home.
- **Rate limits:** X polled every 3 hours with a monthly read cap in config. One idea look a day. At most one idea push a day. Five new wake-ups a day, 20 waiting. One article section rewrite a week each. Taste and ideas run below the worker's other jobs and keep its GPU rules (backing off, quiet hours, chat first).
- **In What June Did:** only changes. A wake-up set (`scheduled`, Undo cancels), an event or reminder added under Just do it (`made`), a draft saved (`made`), "not into this anymore" written from chat (`remembered`, Undo removes it). Reads (polls, searches) are not listed; they're in the gate's log. New topic pages are in Learned, with Undo, like other pages the worker makes.
- **Injection:** signal titles are fenced and never reach a prompt with tools. Topic titles are four words of letters at most. Search words are built by code. A card's text is checked against its sources.
- **Off switches:** `[signals] enabled`, each source off and forgotten (`DELETE /sources/{id}?forget=true` takes its raw signals and facts), and the ideas job paused in Jobs.

## What only June can do

A cloud feed sees one company's app and is paid by the hour you spend in it. June is at home and sees more:

- **Across services.** Your likes on X, what you watched at home and what you saved to read, as one picture.
- **Your days.** She only brings up what fits your calendar and where you'll be.
- **Your people.** "Sam's into them too" comes from your messages and contacts, which no feed has.
- **No reason to keep you scrolling.** One idea a day, judged by Keep, not time spent. No ads.
- **She acts.** The calendar event, the draft to a friend, the booking, with your OK.
- **You can read why.** Every interest is a page with dated facts and sources, which you can edit or end.
- **Nothing about you is sold** or trains anyone else's model.

## 10. Build plan

Server work is pond's, app work is work's. Each step is one PR into `main` with tests against a fake service.

| # | Step | Files | Contract |
|---|---|---|---|
| 1 | **The smallest loop: X likes, topics, one idea a day.** X reader with your key, polled every 3 hours; `topic` pages and monthly facts; weight; the ideas job looking outward once a day (Research if served, else one search page through the browser); one check-in-style card with Keep and Not now as `server` actions, in the app only. Signals never go to a cloud model | `server/src/june_server/signals/__init__.py`, `signals/x.py`, `ideas.py`, `worker.py` (jobs `taste`, `ideas`), `memory/pagefile.py` (`topic`, `signal`), `config.py` (`[signals.x]`, `[ideas]`, `[you] town`), `server/docs/signals.md`, `server/tests/fake_x.py`, tests | None |
| 2 | **Feedback and pace.** Keep, Not now, ignored, replied and went into `ideas.jsonl` and weight; pace up and down; "Stop bringing up …?"; "not into this anymore" from chat; push rules; reply opens a side thread | `ideas.py`, `agent_tools.py`, `routes/today.py`, `checkins.py` (quiet rules shared), tests | Small `contract` PR: `stream.from` `idea` and `stream.topic` (a page id) |
| 3 | **Answers that use what she knows.** The digest, vector recall, the character budget, the prompt line; `taste` questions and "found without the name" in the runner | `brain.py`, `state.py`, `memory/index.py`, `evals/memory_eval.py`, `server/docs/evals.md`, `server/docs/memory.md` | None |
| 4 | **More sources, in Setup.** Media server, YouTube likes, export-file drop folder (X archive, Takeout, Meta, TikTok), browser history from the Mac; each a source you connect, forget and keep home | `signals/media.py`, `signals/youtube.py`, `signals/files.py`, `signals/browser.py`, `routes/setup.py`, `privacy.py`; `ios/` Setup rows | `contract` PR: signal sources in `Setup.sources` and `never_send`, and browser history as always home |
| 5 | **Her own wake-ups, and ideas with the action ready.** `follow_up` on the sub-chats wake queue, listed in Jobs; ideas that arrive with a calendar proposal, a draft or a reminder; Book in the side thread | `agent_tools.py`, the wake queue's module, `ideas.py`, `proposals.py` | None if 0.10 and 0.11 are in (Jobs, autonomy, proposals) |
| 6 | **The article and the export.** `about/` sections with footnotes and the grounding check, `by: you` sections, rebuild rules; `june-server export` with both presets | `memory/article.py`, `worker.py` (job `article`), `cli.py`, `export.py`, `server/docs/memory.md` | None for the export. A `contract` PR later for reading the article in the app |

## Open questions

1. **How does X get in?** Recommended: the official API with your own key (owned reads, cents a month), so likes keep coming without you. Or: the archive export by hand every few months (free, always behind). Or: the browser (not recommended, it can get the account locked).
2. **Second source?** Recommended: the home media server (free, never leaves the house, real times). Then YouTube likes, then music.
3. **Browser history at all?** Recommended: yes, in step 4, always home, with a skip list (banks, health, mail, adult sites), searches and pages only, and raw entries kept 90 days instead of a year.
4. **Pushes for ideas from the start?** Recommended: none for the first month, cards only. Turn on the "would be gone otherwise" push once you keep at least half of what she sends.
5. **How long are raw signals kept?** Recommended: one year; the monthly facts keep the history.
6. **Who may open the wiki after you die, and how?** Recommended: name one or two people, ahead of time, in June's settings. Each month June writes a *Who I was* export, locked to those people, kept on a backup disk at home with one copy where your executor can find it. Your executor, not June, decides when they get it. Nobody gets live access to June or your accounts.
7. **Does June ever speak as you after you die?** Recommended: no. The article is who you were; a June that answers in your voice is a different thing, and only you could choose it, explicitly, in writing.
8. **Should an idea say what it's based on?** Recommended: name the interest ("the ramen place from that video"), never the count ("you liked 14 posts").

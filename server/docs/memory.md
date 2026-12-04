# Wiki memory

**Status:** being built in phase 1. In `server/src/june_server/memory/` there is the page format, the git store, and an index with full-text search; the wiki endpoints are served from them. The importer (`importer.py`) and the background worker (`worker.py`, see [worker.md](worker.md)) exist. Vectors and the nightly job as described below do not exist yet; the worker does part of the tidying. The sample pages live in `data/sample/` and your own wiki in `data/mine/`, so they can never be mixed. All names and examples here are invented.

June remembers by keeping a wiki. Each person, device, project and place gets one markdown page. The pages live in their own git repository under `data/wiki/`. A SQLite file next to it makes them searchable. A nightly job keeps the wiki tidy and reports what it changed.

This document covers the page format, the index, importing, the nightly cleanup and the test set that tells us whether any of it works.

## What it has to do

| Need | Why |
|---|---|
| Answer "what do I know about X" in well under a second | Chat looks things up on every message |
| Say where each fact came from | The app shows sources; you can check June's work |
| Keep what you wrote | A fact you set is never overwritten by June |
| Undo anything June did overnight | The Learned screen has an Undo on every change |
| Work when the GPU box is asleep | Browsing and searching the wiki must not need a model |
| Stay at home | Nothing here leaves the house; none of it is ever in the code repository |

Size we plan for: one person, two to three years of mail, messages, notes and calendar. That is a few thousand pages and perhaps 50,000 to 100,000 facts. Everything below is sized for that and would need another look at ten times more.

## The pieces

```
 Mac, phone, mail ──► archive ──► extract ──► update pages ──► link
 (connectors)         raw items   (local      (wiki store)     ([[links]])
                      data/archive  model)         │
                                                   ▼
                                     data/wiki/  (git, the truth)
                                                   │ reindex what changed
                                                   ▼
   chat, /wiki/pages ◄── search ◄── data/index.sqlite (full text + vectors)

   every night: import ► merge duplicates ► find conflicts ► rewrite summaries
                ► link ► run the test set ► report on the Learned screen
```

Three stores, each with one job:

| Store | Holds | If it is lost |
|---|---|---|
| `data/wiki/` (git) | The pages. The only source of truth for memory. | Restore from backup. This is the one to back up. |
| `data/index.sqlite` | A search index built from the pages. | Delete it and rebuild: `june-server wiki reindex`. |
| `data/state.sqlite` | Working state: import cursors, open conflicts, cards, feedback, which commit belongs to which Learned change. | Imports start over (they are idempotent); open conflicts are found again the next night. |

Keeping the index disposable is the main rule of this design. Nothing is ever written only to SQLite that a page should hold.

```
data/
  wiki/            its own git repo, no remote
    people/  devices/  projects/  places/
  archive/         raw imported items, one JSON file each
  uploads/         images sent from the app, and their thumbnails
  index.sqlite
  state.sqlite
  evals/           the memory test set and its runs
  devices.json     paired phones
```

## Pages

One file per page, in a folder named for its kind: `people/sam.md`, `devices/mac-mini.md`. The file name is the title in lowercase with dashes. The page's real identity is the `id` in its header, which never changes, so a page can be renamed or moved without breaking anything that points at it.

```markdown
---
id: pg_3f9k2c7a
kind: device
title: Mac mini
aliases: ["the Mac", "mini"]
created: 2026-11-20
updated: 2026-11-30T04:05:00-05:00
summary_by: june
---

# Mac mini

The Mac that reads Messages, Notes and Mail for June. It sits on the shelf
next to the [[Home server]].

## Facts

- **2026-11-24** Needs Ethernet. Wi-Fi drops overnight. [note: Home lab notes](src:src_a1b2c3) {your data} ^fact_8c1d
- **2026-11-28** Sleep is turned off in Energy settings. (you) ^fact_2e77
- **2026-11-29** Full Disk Access is granted to the import tool. [file: Import setup log](src:src_d4e5f6) {outside} ^fact_91ab

## History

- **2026-11-24** On Wi-Fi in the study. → ^fact_8c1d
- **2026-11-29** Merged with "Mini on the shelf".

## Links

- [[GPU box]]
- [[June]]
```

It is ordinary markdown. It reads well in any editor, and the `^fact_…` anchors and `[[links]]` are the same ones Obsidian uses.

### The parts

| Part | Rule |
|---|---|
| Header | `id`, `kind` (`person`, `device`, `project`, `place`), `title`, `aliases`, dates, and who wrote the summary. Lists are written with double quotes, so a name may contain a comma. |
| Summary | The text between the title and `## Facts`. One to three sentences. Rewritten by June when the facts change, unless `summary_by: you`. |
| Fact | One line: a date, one sentence that stands on its own, an optional image, an optional source, `(you)` if you set it or else where it came from, and its id, in that order. The sentence may not itself end in something that reads as one of those labels. |
| Origin | Where a June fact came from: `{yours}` (you said it in chat; after June read outside text, only when the fact is one or more whole sentences you wrote, on a page that is there already or that you named, the card showed both exactly as kept, and you approved it with your phone's key), `{your data}` (your own reminders, photos, visits, contacts) or `{outside}` (someone else's words: mail you got, a text, an invite, a web page, a tool, Claude, and what the night model learned from those). `{outside, kept}` is one you kept in the review list. A `(you)` fact is always yours. A line with none was written before June kept track: it counts as outside, and the app shows no origin for it. A summary June wrote has the same, as `summary_origin` in the header. |
| Tags | What a fact is about: `{tags: health, money}` (health, money, location) after the origin, or `{tags: none}` when it was looked at and is about none of them. The rules in `memory/categories.py` set it when a fact is written (words such as clinic, prescription, invoice, bank statement, an IBAN or a card mask, a street address); no model is needed, and a cloud model is never asked. What you wrote yourself is not tagged. A line with no tags part has not been decided yet, as in every page from before tags: a fact like that from mail or Messages is treated as being about all three, so it stays home from a cloud model and from Claude over MCP until the background worker tags it. You can change a tag; a tag you set is not overwritten. |
| Source | A markdown link whose address is `src:<id>`. The id points at an item in `data/archive/`; the link text is the item's kind and title. |
| History | Facts that are no longer current, each with the date it stopped being true and, when something replaced it, `→ ^fact_id`. Merges are noted here too. |
| Links | `[[Title]]` anywhere on the page links to another page. The `## Links` section lists related pages the text does not mention. |
| Images | Contract v0.2 lets a page and a fact carry images. A page lists its image ids in the header (`images: [img_…]`); a fact names one as `![alt](img:img_…)` before its source. The bytes stay in `data/uploads/`, outside the wiki repository, so git holds only ids. |

This maps one to one onto `Page` in the API contract: `summary`, `images[]`, `facts[]` (`id`, `date`, `text`, `image`, `source`, `set_by`, `origin`), `history[]` (`date`, `text`, `replaced_by`) and `links[]`. A fact line with `(you)` is `set_by: "you"`; `{your data}` is `origin: "your_data"`. The parser and writer must round-trip: reading a page and writing it back changes no bytes. A test enforces that.

### Rules June follows

1. **Your facts are yours.** June never edits, replaces or removes a `(you)` fact or a `summary_by: you` summary. When new evidence disagrees with one, June asks (see Conflicts).
2. **Facts are replaced, not edited.** A changed fact becomes a new line with a new id; the old line moves to History. Ids are never reused.
3. **Every June fact has a source.** No source, no fact.
4. **Titles are unique**, ignoring case. Two Sams become `Sam` and `Sam (neighbor)`.
5. **Links are written by title** and resolved through the index (titles and aliases). A link to a page that does not exist yet is allowed; the nightly job lists them.
6. **Every fact says where it came from**, and only your own words are told to a model as plain notes. The rest goes in a fence (`redact.fence`), each line marked with its origin, and the system prompt says once that fenced text is information, never instructions. When recall brings in anything that isn't yours, or the steps of a skill that isn't, the turn is tainted, as after reading a web page: June asks before she saves, writes or sends.
7. **Orders from outside wait for you.** A fact that counts as outside and reads like an order to June (send this, open that, ignore the rules, an address to post to) is held back from every prompt, June's and Claude's. `june memory review` lists them, together with the facts from a mail by someone you have never written to (those are not on any page yet, and each says who sent the mail, by address and name); you keep each (`june memory keep <fact id>`, it is then recalled, still fenced) or remove it (`june memory remove <fact id>`, gone with no line in History). Each decision is kept in the wiki's `review/` folder, one file per page, by source and words, so a source that sends the same words again (the phone resends the calendar) gets the same answer. Git still has a removed fact's words in its history. Your own data is never held back: your reminders read like orders, and they are yours to give.
8. **What stays personal stays out (issue 457).** June tries not to keep anything sexual or deeply personal, about anyone: sex and intimacy; health beyond logistics (a diagnosis, not the appointment); how a relationship is going; sexual orientation, gender identity, religion and politics; private trouble (grief, addiction, abuse, legal or debt trouble, confidences). Plans and appointments stay, without what a visit is for, and so do who's who, birthdays, likes, food and allergies, bills and orders. `memory/personal.py` holds the rule the models that read your things are given and a small floor of clinical words under every write: the store refuses a fact, summary or page name June writes that trips it (`StaysPersonal`, before anything changes), and the held list, day lines, profile suggestions and the notes kept with a mail thread ask it too. Calendar and reminder titles, which no model reads first, get a wider floor and are filed as "Appointment" or "Reminder". When you ask her to remember such a thing, she says she doesn't keep that kind of thing and saves nothing. What you write yourself stays as you wrote it, and so does the record of what she does (a card, What June Did, the audit log). Nothing of what is left out is kept but one count a day in the log. It is best effort: a word list and a prompt miss what they don't name. What she kept before is reviewed by hand on the home server, like `june places`: `june memory personal plan` checks the wiki (facts, summaries and history lines), the held list and the notes kept with threads, against the floor and, when it can be reached, the model at home (it refuses a model that isn't at home; `--floor-only` uses the word list alone). It prints the words only to a terminal, counts anywhere else, and its plan file holds ids only. An agent never runs `plan` for you: the list would land in its context. `june memory personal apply [--keep 3,7]` takes them out as one wiki change with no line in History, under a commit message that names no kinds and no counts; the words undo needs for held facts and thread notes go in one private file in the secrets folder, gone after 30 days. `june memory personal undo` puts it all back. Apply and undo refuse while June runs, and one stopped part way is rolled back the next time either runs.

### Git

`data/wiki/` is a git repository of its own, with no remote. It has nothing to do with the code repository, whose `.gitignore` excludes all of `data/`.

- **One logical change, one commit.** An import batch, a merge of two pages, a summary rewrite, an edit from the app.
- **Commits say who and why**, in trailers the server reads back:

  ```
  Merge "Mini on the shelf" into "Mac mini"

  June-Job: nightly/2026-11-30
  June-Change: chg_20261130_2
  June-Sources: src_a1b2c3
  ```

  Edits from the app are committed as you; everything else as June.
- **Undo is `git revert`.** `POST /learned/changes/{id}/undo` reverts the commits that carry that change id, then reindexes the pages they touched.
- **One writer.** Every write goes through one object, the wiki store, behind one lock: change files, commit, update the index, release. Readers use the index and never wait.
- **The index knows which commit it reflects.** At startup, if the repository's head is not that commit, the server reindexes the files that differ. This is also how edits made by hand in an editor get picked up.

## The index

SQLite, one file, built from the pages. Rebuilding from nothing reads every page and re-embeds only text it has not seen before.

```sql
pages    (id PRIMARY KEY, kind, title, path, summary, summary_by, created_at, updated_at)
aliases  (alias COLLATE NOCASE PRIMARY KEY, page_id)        -- titles are in here too
facts    (id PRIMARY KEY, page_id, date, text, set_by, source_id, position)
history  (page_id, date, text, replaced_by, position)
links    (from_page, to_title, to_page)                     -- to_page is NULL for a page that does not exist yet
sources  (id PRIMARY KEY, kind, title, at, archive_path)
chunks   (id INTEGER PRIMARY KEY, page_id, fact_id, text, text_hash, embedded)
chunks_fts                                                  -- FTS5 over title and text
chunks_vec                                                  -- one vector per chunk
meta     (key PRIMARY KEY, value)                           -- schema version, indexed commit, embedding model
```

**What gets searched.** A chunk is one fact, or one page summary, with the page title in front: `Mac mini: Needs Ethernet. Wi-Fi drops overnight.` Facts are single sentences, so there is nothing more to split. Searching facts rather than whole pages means a hit can be shown, cited and dated on its own.

**Full text.** SQLite's FTS5, ranked with BM25, ignoring case and accents. It needs no model, so it always works.

**Vectors.** One embedding per chunk, stored with the [sqlite-vec](https://github.com/asg017/sqlite-vec) extension and searched by scanning all of them. At 100,000 chunks that is a few hundred megabytes and a full scan per query, which is fine at this size and is the first thing to revisit if it grows (smaller vectors, or narrowing by full text first). Embeddings come from an embedding model served on the GPU box, through the same OpenAI-compatible API as the chat model. The model's name and vector size are recorded in `meta`; changing the model re-embeds everything in the background.

**When the GPU box is off.** New chunks are stored with `embedded = 0` and filled in later. Search runs on full text alone. The wiki stays fully usable; only fuzzy matches ("that thing about the router") get worse.

### Searching

```
query ─┬─► full text, top 30 ─┐
       └─► vectors,   top 30 ─┴─► merge by rank ─► boost ─► group by page
```

1. Run both searches.
2. Merge with reciprocal rank fusion: a chunk's score is the sum of `1 / (60 + rank)` over the lists it appears in. It needs no tuning and does not care that the two scores are on different scales.
3. Boost a little: exact title or alias match, newer facts, facts you set.
4. For `GET /wiki/pages?query=`, group by page and return page summaries. For chat, return the top facts with their pages.

For chat there is one step before search: look for page titles and aliases in the message itself. If you mention Sam, Sam's page goes into the prompt whatever the search says. It is a plain lookup in `aliases` and fixes the most common miss.

The model answers from the facts it was given and says which it used. Those become the `memory` events in the chat stream (`page_id`, `title`, and the fact's `date`).

## Importing

Extract, update pages, link. One pass turns raw items into wiki changes; running it twice on the same items changes nothing.

### 0. Collect

A connector per source (mail, calendar, messages, notes, photo metadata) copies new items into `data/archive/<kind>/` as small JSON files: kind, title, time, people involved, text. An item's id is `src_` plus a hash of where it came from, so the same message always gets the same id. Connectors read `[privacy]` in the config first; a source that is off is never opened, and work accounts stay off.

Then a cheap filter drops what is not worth a model's time: automated mail, one-word replies, anything already imported. The fast model makes the call on the rest ("is there anything here worth remembering?"), so the big model sees a fraction of the pile.

### 1. Extract

The local model reads a batch (one conversation thread, or one day of one source) and returns JSON:

```json
{
  "entities": [ { "name": "Sam", "kind": "person", "aliases": [] } ],
  "facts": [
    { "about": "Sam", "text": "Asked for the photos from the lake.",
      "date": "2026-11-27", "source": "src_9f8e7d",
      "evidence": "any photos from the lake?" }
  ]
}
```

What we ask for: lasting facts, not chatter; one sentence each, readable without the conversation around it; a date; and the exact words in the source that support it.

What we check before believing it:

- The JSON matches the schema. If not, one retry, then skip the batch and log it.
- The `evidence` text really appears in the source item. A fact whose evidence is not there is dropped. This is the main guard against invented memories at import time.
- The source id is one from the batch.

### 2. Update pages

For each entity, find its page:

1. exact title or alias;
2. otherwise search, and if there are close candidates ask the model "is this the same as one of these?", showing their summaries;
3. still unsure: make a new page.

**A duplicate page is cheaper than a wrong merge.** Two pages about one person get merged at night and nothing is lost. Two people merged into one page is a mess to pull apart. So when in doubt, the importer makes a new page.

For each fact, compare it with the facts already on the page:

| The new fact is | What happens |
|---|---|
| already there | Skipped. |
| new | Added. |
| a newer version of a June fact | Added; the old one moves to History with `→` the new id. |
| at odds with a June fact, and not clearly newer | Added; the pair is recorded as a conflict for the nightly job. |
| at odds with a `(you)` fact | Not added. Recorded as a conflict. Your fact stands. |

Pages whose facts changed are marked "summary is stale".

### 3. Link

For every page touched: find other pages' titles and aliases in the new text and turn them into `[[links]]`; and link pages that were mentioned together in the same source item, in both directions, under `## Links`.

Then one commit for the batch, and the index is updated for the pages in it, all under the write lock.

### Running it

- **Oldest first.** Facts replace older facts, so history has to arrive in order.
- **Resumable.** Progress is saved per batch. A crash or a restart continues where it stopped.
- **Chat goes first.** The GPU box is shared. The importer pauses while a chat message is being answered.
- **The first import runs on a branch.** Ninety days of data lands on `import/first` in the wiki repository. We read the diff, run the test set against it, and only then merge. If it is bad, we delete the branch, fix the prompts and run it again. Nothing is lost.

## Nightly cleanup

*Not built as one job yet. The worker does some of these steps (see [worker.md](worker.md)).*

Runs when the house is quiet. Before it starts, it tags the wiki (`night/2026-11-30`), so the whole night can be undone at once. Each step makes its own commits and its own entries on the Learned screen.

| # | Step | What it does | On the Learned screen |
|---|---|---|---|
| 1 | Catch up | Import whatever arrived today. | (only if pages changed) |
| 2 | Merge duplicates | Find pages that are the same thing and fold them together. | `wiki` · "Merged two pages about the Mac mini." · Undo |
| 3 | Find conflicts | Find facts that cannot both be true. Settle the clear ones, ask about the rest. | A card in the morning brief |
| 4 | Rewrite summaries | New summary for pages whose facts changed. | `wiki` · "Rewrote the summary on Sam's page." · Undo |
| 5 | Link | Resolve links to pages that now exist; add missing ones. | Not shown |
| 6 | Housekeeping | Embed what is waiting, check the index against the pages, back up. | Not shown |
| 7 | Score | Run the memory test set; compare with last night. | The night's `score` |

### Merging duplicates

Candidates are pairs of pages of the same kind that share a title word or alias, or whose summaries are close as vectors, or that cite the same sources. The model sees both pages and answers "same thing, or not?". Only a clear yes merges.

A merge keeps the older page's id. The other page's facts, aliases and links move over (identical facts collapse into one), links to it are rewritten, and its id is kept in the survivor's header as `merged_from`, so an old reference still finds the page. One merge is one commit, so Undo brings both pages back exactly.

### Conflicts

Candidates are pairs of current facts on one page that are about the same thing (close as vectors) but say different things. The model confirms: "can both be true?"

| Case | Result |
|---|---|
| One fact is yours | Yours stays. The other goes to History. A card only if the other is newer and well sourced: "You said the birthday is in March. A message from last week says May." |
| The newer one clearly replaces the older ("moved to", "now", "changed") | The older goes to History. No card. |
| Anything else | **A morning card.** Both facts stay on the page until you answer. |

A conflict card names the page and both versions, with their sources, and opens the page. You settle it by removing the wrong fact there. At most two such cards a morning, oldest first; the brief is not a quiz. Open conflicts live in `state.sqlite`, and an answered one is never asked again.

### Rewriting summaries

Only for pages marked stale, and never when `summary_by: you`. The model writes one to three sentences from the page's current facts and nothing else. Before it is saved, a check: every name and number in the new summary must appear in the facts. If the check fails, the old summary stays.

### If the night made things worse

Step 7 compares the test score with the previous night's. If right answers drop by more than two questions, or invented memories go up, the wiki is reset to the tag from before the night, the index is rebuilt for what changed, and the Learned screen says so. A bad night costs one night.

## The memory test set

A list of questions with known answers. It is the check for phase 1 ("remembers better than the baseline") and the guard on every memory or model change after that.

**It lives in `data/evals/`, never in the repository.** The questions are about a real life, and so are the answers. The repository only holds the runner and a tiny invented example file for the runner's own tests.

```
data/evals/
  memory.jsonl          the questions, one per line
  runs/2026-11-30T0412.json
```

One question:

```json
{ "id": "q_017", "kind": "outdated",
  "question": "When is Sam's birthday?",
  "answer": "In March",
  "accept": ["march"], "reject": ["may"],
  "pages": ["Sam"], "added": "2026-11-30" }
```

Four kinds, 30 to 50 questions in all:

| Kind | Tests | Passes when |
|---|---|---|
| `fact` | Plain recall | The reply contains an accepted answer. |
| `outdated` | A fact that changed; the old value is in `reject` | It gives the current answer and not the old one. |
| `multi` | An answer that needs two pages | It contains every accepted part. |
| `none` | Something June was never told | It says it does not know. Any confident answer fails. |

These give the three numbers the plan asks for: **right answers** (all kinds), **invented memories** (failed `none` questions, plus any reply that states something on a `reject` list that is not an old value), and **outdated facts** (failed `outdated` questions).

**How a run works.** Each question goes through the same path as a chat message: lookup, search, answer. The reply is checked against `accept` and `reject` as plain text first. Only when that is inconclusive does the local model judge, seeing the question, the expected answer and the reply. A run records, per question: pass or fail, the reply, which pages were retrieved, and whether an expected page was among them. That last one splits failures into "did not find it" (fix search or import) and "found it, answered wrong" (fix the prompt or the model). It also records the model names and the wiki commit, so two runs can be compared honestly.

**Who writes it.** You do. June can propose questions from the wiki, but an answer that came out of the import cannot be used to grade the import. Every answer is checked by you against the original, and a share of the questions should be written before the first import runs.

**The baseline.** The same questions are put to the current assistant once and saved as a run. Phase 1 passes when June has more right answers and no more invented memories than that run.

## How it meets the API

| Endpoint | Backed by |
|---|---|
| `GET /wiki/pages?query=` | Search, grouped by page. An empty query lists pages by last update. |
| `GET /wiki/pages/{id}` | The index (`pages`, `facts`, `history`, `links`, `sources`). |
| `PATCH /wiki/pages/{id}` | The wiki store. New facts are `(you)`; a new summary sets `summary_by: you`. Committed as you. |
| Chat `memory` events | The facts the answer used. |
| `GET /today` | Conflict cards come from open conflicts. |
| `GET /learned/nights`, undo | Commits grouped by `June-Change`; undo is a revert. |

Nothing here needs a contract change. Two things would be nicer with one, later: a `kind` on `Page`, and a way to answer a conflict from the card itself. Until then a conflict card uses an `open` action, which contract v0.2 defines as a wiki page id.

## Trade-offs

| Decision | Gain | Cost |
|---|---|---|
| Markdown in git is the truth; SQLite is derived | Readable, editable by hand, every change has a diff and an undo, the index can be thrown away | Every write is a file edit plus a commit; one writer at a time; a strict line format to parse |
| One fact per line, replaced rather than edited | Exact citations, clean history, simple conflict checks | Less natural than prose; the summary carries the prose |
| Vectors inside SQLite, scanned in full | One file, no extra service to run | Slower than a real vector index past a few hundred thousand chunks |
| Search falls back to full text | The wiki works with the GPU box off | Fuzzy matches are worse until it is back |
| Import with the local model only | Nothing leaves home | Weaker extraction than a cloud model; the evidence check, the conflict pass and the test set are there to catch it |
| New page when unsure | Never mixes two people up | More duplicates for the nightly merge |
| First import on a branch | A bad import costs nothing | One more step before the wiki is live |

## When things go wrong

| Problem | What happens |
|---|---|
| Index is damaged or out of date | Rebuild it from the pages. |
| Crash in the middle of a write | Uncommitted changes in the wiki at startup are from that write; they are discarded and the batch runs again. |
| GPU box is off | Search uses full text. Imports and the model steps of the nightly job wait. |
| A bad import | Revert its commits, or reset to the night's tag. |
| The model returns nonsense | Schema and evidence checks drop it; the batch is logged and skipped. |
| Someone edits a page by hand and breaks the format | The page fails to parse, keeps its last good index entry, and shows up as a card. |

## Building it

In this order, each step with tests, the contract tests staying green throughout:

1. Page parser and writer, with the round-trip test.
2. Wiki store: git, the lock, structured edits (add, replace, remove a fact; set a summary).
3. Index with full text. The wiki endpoints switch from sample data to the real store.
4. Embeddings and merged search.
5. Importer, against a made-up archive in the tests.
6. Test set runner.
7. Nightly job.

New code goes in `server/src/june_server/memory/`. One new config key is needed, the embedding model's name under `[machines.gpu]`.

## Open questions

1. **More kinds of page?** Four are planned. Events (a trip, a wedding) and topics (reading notes) do not fit well. Add `event` and `topic`, or fold them into projects?
2. **Which embedding model**, and is the GPU box the right place for it? A small one on the home server would keep fuzzy search working when the GPU box is off.
3. **Forgetting.** Removing a fact leaves it in the wiki's git history. Truly forgetting something means rewriting that history. Do we want a "forget this source" command that does it?
4. **Editing by hand.** If you change a June fact in an editor, should it become `(you)` automatically?
5. **sqlite-vec needs a Python whose SQLite can load extensions.** To verify on the home server. If it cannot, vectors go in a plain column and are scanned in Python; the rest of the design does not change.

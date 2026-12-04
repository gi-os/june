# June server

June's backend: the API the app talks to, and later the wiki memory, the data import and the nightly jobs.

Right now it is a skeleton. Every endpoint in [docs/api.md](../docs/api.md) v0.3 answers with invented sample data, so the app can show every screen before the home machines are on.

## Run it

You need [uv](https://docs.astral.sh/uv/). Nothing else: no config file, no home machines.

```bash
cd server
uv run june-server
```

It listens on `http://127.0.0.1:8787/v1`. Pairing is closed: in another window run `uv run june pair` (from the same folder, with or without a config) to open it for ten minutes and get a six-digit code. Interactive docs are at `/docs`.

Pair once to get a token, then send it with every request:

```bash
curl -s -X POST localhost:8787/v1/pair -H 'content-type: application/json' -d '{"code":"<code from june pair>","device_name":"laptop"}'
```

```bash
curl -s localhost:8787/v1/today -H 'authorization: Bearer <token>'
```

Options:

| Flag | Environment | What |
|---|---|---|
| `--config PATH` | `JUNE_CONFIG` | Config file. Default: `config/june.local.toml`, looked for in this folder and its parents. Without one, built-in defaults. |
| `--host`, `--port` | | Where to listen. Default: from config, else `127.0.0.1:8787`. Use `--host 0.0.0.0` to reach it from a phone over Tailscale: it is plain http, and a phone pairs and approves only over Tailscale, https or from this machine, not on a home network alone. |
| `--pair-code 123456` | `JUNE_PAIR_CODE` | Keeps pairing open with this code, for development only. Without it pairing is closed until `june pair` opens a window with a random code that works once. |

## On the home machines

[docs/deploy.md](docs/deploy.md) has the steps: a container for the always-on home server (`Dockerfile`, `deploy/compose.example.yaml`), and

```bash
uv run june-server check
```

which reads the config, looks at each machine, and says what to fix. With a config file in place `GET /v1/status` reports the real machines: whether the model server on the GPU box answers and which of the configured models it has, whether the Mac answers, and whether the cloud agent has a key. Without a config file it shows sample machines.

## Test it

```bash
cd server
uv run pytest
```

The tests check every response against the contract with their own description of it ([tests/contract.py](tests/contract.py)), not with the server's models, so a mistake in the models cannot hide. They also read `docs/api.md` to make sure every endpoint in it exists, and fail if the contract version changes without the server following.

## Layout

| Path | What |
|---|---|
| `src/june_server/app.py` | Builds the FastAPI app |
| `src/june_server/cli.py` | The `june-server` command |
| `src/june_server/config.py` | Reads `config/june.local.toml` |
| `src/june_server/models.py` | The contract's shapes as Pydantic models |
| `src/june_server/routes/` | One module per section of the contract |
| `src/june_server/sample.py`, `sample_life.py` | The invented sample data |
| `src/june_server/state.py`, `tasks.py` | What the skeleton keeps in memory |
| `src/june_server/today.py` | Today's cards, live, and the stream of their changes |
| `src/june_server/proposals.py` | Proposals (things June does only after you approve) and drafts |
| `src/june_server/onboarding.py` | Setup: sources, items from the phone, questions, profile review |
| `src/june_server/privacy.py` | Privacy settings, and the choice between local and cloud |
| `src/june_server/meetings.py` | Meetings and recordings |
| `src/june_server/memory/` | The wiki: page files, the git store, the search index |
| `src/june_server/voice.py` | June's voice: loads `SOUL.md`, checks what goes out for bot habits |
| `src/june_server/checkins.py` | June looks at your day by herself and speaks up when it's worth it |
| `src/june_server/worker.py` | June keeps working while nobody is using the model: tidying memory, getting ready for the day |
| `src/june_server/agent_tools.py`, `schedule.py` | June's tools for mail and Messages, the calendar, drafts and things for later ([docs/agent-tools.md](docs/agent-tools.md)) |
| `src/june_server/phone.py` | Things only the phone can do, queued for it: add to Reminders, tick one off ([docs/reminders-app.md](docs/reminders-app.md)) |
| `src/june_server/devices.py` | Pairing and device tokens |
| `src/june_server/connect/` | June as an MCP server at `/mcp`, with the Claude app's sign-in under `/oauth` ([docs/mcp.md](../docs/mcp.md)) |
| `src/june_server/apps.py` | Apps June makes, run in her sandbox and drawn on the phone from blocks ([docs/apps.md](docs/apps.md)) |
| `src/june_server/web/`, `routes/web.py` | The web client at `/web/`: a browser pairs, signs in with a passkey and approves with it ([docs/web-client.md](docs/web-client.md)) |
| `src/june_server/probe.py` | Looks at the home machines for `/status` and `check` |
| `src/june_server/uploads.py` | Uploaded images and their thumbnails |
| `docs/memory.md` | Design of the wiki memory (phase 1) |
| `docs/notifications.md` | Push notifications (APNs setup, categories, privacy) and What June Did (the activity log, Undo) |

## What the skeleton does

- Most state lives in memory and starts from the sample data on every launch. Undoing a change, sending a chat message or answering an approval works until the server stops.
- **The wiki is real.** Its pages are markdown files in a git repository under `<data_dir>/sample/wiki/`, with a search index beside them, filled with the sample pages the first time it is used. An edit from the app is a commit signed "You", and it is still there after a restart. Search is full text: every word must be on the page, the last word may be unfinished, case and accents do not matter. The design is in [docs/memory.md](docs/memory.md). It needs the `git` command.
- Three things are written to disk, all under `<data_dir>` (`data/` is gitignored):
  - `sample/`: the wiki and its index, as above.
  - `devices.json`: one hash per paired device, with its id, name and last-seen time, so a phone stays paired across restarts.
  - `pairing.json`: the open pairing window, only while there is one.
  - `uploads/`: each uploaded image as it arrived, a small note with its size and type, and its thumbnail once someone asks for it.
- The sample pictures are painted in code the first time one is fetched. No photo files are in the repository.
- Chat replies are three canned answers, streamed a few words at a time. One of them comes with a picture.
- A new task runs a scripted agent: three steps, then an approval. Approve or deny and it finishes. The sample tasks cover all four statuses.
- `/call` accepts audio and ignores it. After every three seconds of sound it plays one scripted turn. Send it an image and June "looks" at it and shows it back on a card.
- Today has nine cards: three plain ones and one for each kind of view. Between them they carry one action of every kind, each pointing at something that exists.

### Your data or nothing (phase 2)

With a config file loaded (a real home server), nothing sample is shown: no sample cards, proposals, tasks, meetings, money, nights, chat or wiki pages. [`life.py`](src/june_server/life.py) builds the screens from what June has:

- **Today:** what's waiting for your OK, the next event within three hours, what's left on today's calendar, reminders due today or overdue (and a card for the undated ones), birthdays in the next week, and what June learned since yesterday.
- **Days:** each day's events, finished reminders, photos taken (by place), places visited, chats with June and facts it noted, with today's upcoming events under `next`. The day's note is June's own line, written by the model in the background the first time the page is opened and kept in `data/days/`; until then, and if the line fails the voice check, a plain one.
- **Places:** photos and visits come with a place name the phone looked up, and become one fact per place and day on that place's page ("Took 12 photos", "Visited").
- **Map:** one board per kind of page in your wiki.

Chat history (`data/chat.jsonl`) and card ratings (`data/ratings.jsonl`, the phase 2 check) are kept across restarts. Chat without a model configured says so instead of answering with sample replies.

### Check-ins

On a real server with a model, June looks at your day by herself and speaks up only when something is worth it, in the app only: a chat message and a Today card, never a push notification (see [docs/notifications.md](docs/notifications.md) for what is pushed) ([`checkins.py`](src/june_server/checkins.py)). Every `[checkins] every_minutes` (30) she gathers what's current (now, your next events today and early tomorrow, reminders due or overdue, birthdays soon, proposals waiting, Desk tasks that finished or failed since she last looked, the browser, the last 10 chat messages and what she already said today) and asks the local GPU model (the fast Claude model on a server that runs on Claude, see [docs/claude.md](docs/claude.md)), with no tools: is there one thing worth telling them right now? The answer is `NOTHING` or the words to send. The words go through the voice check like a chat reply, without links, are kept as a June chat message, and put a "From June" card on Today (`card_checkin_<n>`, with a Reply link to `june://chat`).

She skips a look when it's outside `start`–`end` (08:00–22:00, the server's timezone), when `most_per_day` (4 posts) or `most_looks_per_day` (48 model looks, even if nothing is posted) is reached, when the last check-in was less than `min_gap_minutes` (120) ago, or when you wrote in chat in the last 15 minutes. If the model can't be reached she logs one line and waits for the next look. The day's look count and each check-in (`data/checkins.jsonl`) are kept across restarts: today's cards come back, nothing is said twice, and older days' cards stay gone. Set `[checkins] enabled = false` to turn it off.

### Background work

The model on the GPU box costs only electricity, so June uses it when nobody else is: she reads newly imported items into the wiki, writes the day's line before you open the app, tidies memory (merges duplicate pages, writes summaries, makes pages for names that have none, asks one profile question when it would help), looks ahead for check-ins, and starts a Desk task again that failed only because the model was down ([`worker.py`](src/june_server/worker.py), details in [docs/worker.md](docs/worker.md)). Chat, calls and Desk tasks always go first, and she backs off when the GPU box slows down or stops answering. What she learns shows in Learned, each with an undo. `[worker] enabled = false` turns it off; `quiet_hours = "23:00-07:00"` keeps it still at night.

### The local model and your memory (phase 1)

With `[machines.gpu] base_url` set, chat answers with the model on the GPU box ([`brain.py`](src/june_server/brain.py)): it recalls the wiki pages the message is about, builds the prompt from `SOUL.md`, today's date, your name, those pages and the last 20 messages, and checks the reply for bot habits before sending it.

**Who June is talking to.** The prompt says it once, first: you're the person she works for and the one reading her replies. Wherever her notes, your instructions and profile, tool results or the server's notes say "they" or "the owner", that's you, and she talks to you as "you". The texts the model reads don't say "owner" (the profile and instructions are marked `<<<their words: …>>>`). The voice check also catches a reply or a card that talks about you in the third person ("the owner approved it", "their calendar", your name used as "Sam's flight") and has a reply rewritten once; "the owner of the shop" and drafts to other people are left alone. Your name is `[you] name` in the config. Tell her "call me Sam" in chat and she offers a "Call me Sam" line for your profile as a card; a profile that says what to call you wins, since she reads it in every prompt. Without it, chat keeps the canned sample replies.

Items from the phone (`POST /ingest`) are kept in `data/import/` and become your own wiki in `data/mine/` ([`importer.py`](src/june_server/importer.py)): contacts are people, calendar events are dated facts on the people and places in them, reminders are facts on a Reminders page. Once that wiki has a page, the app's wiki and June's memory use it instead of the sample pages. Photos and visits wait for place names.

### Building on itself: tools and skills

Chat with the local model is a tool loop, as in OpenClaw: the model can look things up in the wiki (`search_memory`), save a fact you told it (`remember`), open one of its skills (`read_skill`) and write or fix one (`save_skill`). Up to ten rounds of tools, then the reply; a message with several asks gets a few more (up to 16) and a list of its asks to work through and report on, one line each. Asks are told apart at a sentence end, a new line, a semicolon, "also" and the like, a numbered item (`1)`, `2.`), and at a comma or a plain "and" when something to do comes next ("add milk, tell me the date and remind me to call"). Three asks count, or two in a long message.

**Working the problem** ([`hustle.py`](src/june_server/hustle.py), [`capabilities.py`](src/june_server/capabilities.py)): the prompt says a bare "I can't" is never an answer. June names what's missing, checks what she has, tries the next-best route, and only then asks for the one thing she needs. `what_i_can_do` answers "what can you do" and "why can't you reach X" from live state: the tools offered, connectors and tool servers (and why one is down), the commands that run at once, the home machines in the config, the workspace folders, which models are ready, and what privacy keeps from the cloud (a cloud model is never told an address). When the model at home gets stuck (a garbled reply after the retry, no rounds left, or the same tool failing twice), the turn goes to Claude, but only for a message sent with `agent: "auto"` (only `auto` lets the server choose; `local` and no agent never leave home), only if a key is set and privacy allows it for that message (the cloud allowed or a remembered yes, and nothing in it that is never sent), and only if nothing in the turn changed anything yet (a reminder set, a file written, a card opened, a command that isn't a read): Claude would do those again. Claude starts afresh from your message, so nothing the model at home read in that turn goes with it, and the reply says Claude took it. When privacy stands in the way, the reply names the setting.

**Facts come with sources.** June looks before she answers anything factual (her wiki, mail and calendar, a command, the web) and says where it came from. What her tools read goes on the reply for the app to show: wiki pages in `memory`, files, mail and Messages threads, the calendar and web pages in `sources` (a command's or a tool server's evidence is its tool line). When she couldn't check, she says what she didn't check and what she'd need, and gives no guess as an answer. This holds without the model's help too: a reply that states facts, to a message that asks for them, in a turn that used no tool and recalled no page, is asked for again once with "look it up first". Small talk, an opinion she's asked for, an instruction to do something, working something out from numbers the message sets itself (numbers joined by a sum word or sign, like "12 times 4" or "15% of 80", or an "if" that gives its own numbers; two numbers alone, or numbers in a link, are not a sum), and a reply that already says what it didn't check are left alone. A tool's failure is judged from what June knows (the file isn't there, her own "exit 1" line), never from a file's or a page's text. To a cloud model `what_i_can_do` gives no counts, connector details or tool server errors, and a source kept home is only "kept home". `what_i_can_do` also says which offered tools won't work right now and why (no Chromium, the password manager locked, nothing connected for mail, Messages or the calendar). `evals/hustle_tasks.json` holds ten asks where June used to give up, for the bake-off (`--tasks evals/hustle_tasks.json`).

Skills ([`skills.py`](src/june_server/skills.py)) are folders with a `SKILL.md` (AgentSkills format: `name`, `description`, then the steps) in `data/skills/`, a git repository of their own. Their list is in every prompt, so a new skill counts from the next message, with no restart. June saves one after working out something that will come up again, or when you say "learn this". The app shows it in chat (`skill` events) and in Learned, where **Remove** archives a new skill and **Undo** puts a changed one back. A skill that looks like it holds a key or a password isn't saved.

**Commands** ([`commands.py`](src/june_server/commands.py)), like OpenClaw's exec tool: `run_command` runs in `data/workspace/` on the home server. Read-only basics (`df`, `du`, `uptime`, `ps`, `ls`, `cat`, `ping -c`, inside the workspace for anything that reads files) run at once and without a shell. Anything else is an approval card in chat (a proposal of kind `other`, with the exact command) and runs only after you approve it; the card then shows `done` or `failed` with the last line of output. Each command has a 60 s limit, and only the end of a long output is kept.

**Its own code**: `read_file`, `write_file` and `list_files` work inside the workspace, `run_command` takes a `folder` in it, and local git (`status`, `diff`, `log`, a new branch, `add`, `commit`) runs without asking, as June (`June <june>`). Cloning, pulling, pushing and opening a pull request always ask. The bundled skill [`change-my-code`](src/june_server/bundled_skills/change-my-code/SKILL.md) walks it through a change: a copy of the repository in the workspace, a branch, the change, the tests, the public-repo check, a pull request. The owner merges, and the home server picks it up within ten minutes. Pushing needs GitHub access on the home server (`gh auth login` with a token for this repository only).

### Desk (phase 3)

On a real server, a Desk task runs June's tool loop with room for 30 rounds. Each tool use is a `step`, a file June writes is a `change`, and the outcome is a `message`, then `done` (or `failed`, with a message, if the model can't be reached). A command that needs your OK pauses the task (`approval`, status `needs_you`) until you decide. The agents are `local` and `local_fast` (the GPU box's main and fast models) and `claude` and `claude_hard` (Claude through the API, see [docs/claude.md](docs/claude.md)); each says whether it is ready. Tasks are kept in `data/tasks/`; one still running when June restarts is marked failed.

Chat replies stream as the model writes them; the checked reply (voice fixes, a rewrite if needed) comes in `done`, and the app swaps it in.

### June's voice

`SOUL.md` at the top of the repository says who June is and how June sounds. The server ([`voice.py`](src/june_server/voice.py)):

- **Loads it** to be the system prompt for every model, and reads it again when the file changes. It looks in the folder it starts in and the folders above, or at `[server] soul_file` in the config, or `$JUNE_SOUL`. No model is connected yet, so nothing uses the prompt today.
- **Checks what goes out** against the "Never like a bot" section: assistant filler, brochure words, stock shapes, em dashes, bold headers, emoji bullets, more than one emoji. The lists are in that one file.
- **Has a failing line rewritten once**, naming what was wrong. If the rewrite still fails it is sent anyway and logged. The canned replies have no model to rewrite them, so today a hit is only counted and logged.

Chat replies, card titles and bodies, and the sample drafts go through the check. The sample chat replies are written in June's voice: lowercase, short, names spelled as they are, no full stop at the end. A test crawls everything the server sends and fails if any of it sounds like a bot.

What the check cannot see (restating your question, a last line that only sums up, lowercase with names kept) is left to the prompt.

### Learning how you write

Connect **Chats with June** in Setup to learn from your side of the chat. To use exported sent mail, notes, or documents, put a private JSON Lines copy in the configured data folder under `style/mail.jsonl`, `style/notes.jsonl`, or `style/docs.jsonl`, then connect that source in Setup. Export only your own unquoted writing; nothing connects to a mail or notes provider automatically. Each line needs a stable `id`, `authored_by_you: true`, and `text`. Optional `person` (a stable recipient address or id), `person_label`, `thread` and `place` let June match your style to that person, conversation or setting. Keep the copy readable only by the server account; don't use your original files as the staging copies.

June redacts the samples it keeps and skips samples containing card numbers, API keys, private keys, or passwords. It does not rewrite your staging exports. Keep the entire `style/` directory out of backups and synced folders.

June fits a small style-instruction add-on using the configured home GPU model at startup, on initial connection and at 2 a.m. server time. It doesn't change the base model's weights. The Setup answer is held out from training. Forgetting removes the staging copy, the learned samples and any style based on them; the original files and your chat history remain where you wrote them.

### Nothing real happens

Contract v0.3 added things that act in the world. In this skeleton all of it is pretend:

- **Approving a proposal** orders, books, sends and pays nothing. The proposal waits a moment and says it is done.
- **Sources** are not read. Connecting one changes its status; items sent from the phone are kept in memory and counted.
- **Money** is invented accounts and transactions. No bank is connected.
- **A recording** is counted and thrown away. No audio is stored or transcribed; a moment later the meeting shows invented notes.
- **"The cloud"** is never called. A cloud answer is the same canned reply with a different label and a sample web source.
- **Deciding local or cloud** is a few words in the message: asking to search the web "needs the cloud", and words like bank or health "touch" a never-send category.

What you can do with the samples: approve the latte and watch its card move through Ordered, Making, Ready on `/today/stream`; press Pause and Next on the music card; say "Sounds good" to dinner and approve the booking; ask June in chat to order or book something; ask it with `"agent": "auto"` to search the web and answer the consent question.

## Pairing

Pairing is closed unless you open it.

- **Open it:** `june pair` opens a window of ten minutes and shows a six-digit code, a link and a QR code on that terminal. `june setup` does the same as its last step. The code works once: the first phone that uses it pairs, and the window closes with it. Run `june pair` again for the next phone. Without a running server, `june pair` says so and opens nothing.
- **How the server knows:** `june pair` writes `<data_dir>/pairing.json` (the end time and a hash of the code) and the code itself to `<data_dir>/secrets/pairing_code`, both readable by you only. The server reads `pairing.json` when a phone tries to pair, so it needs no restart. When the window closes or runs out, both files are removed.
- **The code is never logged.** It is not printed when the server starts either, since a server in the background writes that to a log. It is shown on the terminal of `june pair` and kept in the file above only while a window is open.
- Outside a window, `POST /v1/pair` answers `401` with `invalid_code` and a message that says pairing is closed.
- **Wrong codes** are counted for each address: five from one address pause that address for a minute, twice as long each time it happens again, up to an hour. They are also counted overall: twenty close the window, and you open a new one. So a stranger can't keep you out. Behind `tailscale serve` or a tunnel every request comes from the same address, so there the per-address count is the overall count.
- **Devices:** each paired phone has an id (`dev_…`), its name, when it paired and when it was last seen (written at most every five minutes). `june devices` lists them. `june devices revoke <id>` removes one, and its token stops working at once. Both read `devices.json`, so they work with or without the server running. A relative `data_dir` is the folder with `config/` in it, as for the background service. A server started by hand keeps relative data in the folder it was started from and prints it (`Data: …`); give that to `june pair` or `june devices` with `--data-dir`. `DELETE /v1/pair` still forgets the token that calls it.
- **A new device waits** (issue 651): while a phone that signs is paired, a device that pairs, of any kind, opens nothing but `GET /v1/pair` (its own status: waiting, approved, denied or expired, when that ends, its name and a check code) until the owner approves it on a phone that signs. The request on the phone has fixed words and the same check code. At most three devices wait at once, and an hour at most. [`waiting.py`](src/june_server/waiting.py) turns it away on every route, stream and socket, whatever is added later, and `tests/test_device_waits.py` walks them all. `june devices` says which devices wait and for how long, `june devices approve <id>` approves one at the terminal, and `june devices revoke <id>` removes one. A device that waits may also remove itself (`DELETE /pair`, as a denial removes it).
- With a fixed code (`--pair-code`, development only) the window is always open, and twenty wrong codes in all turn pairing off until the server restarts.
- **Pairing link** (contract 0.3.2, [`pair_page.py`](src/june_server/pair_page.py)): with `[server] public_url` set, `june pair` shows `<public_url>/pair#code=<code>`. `GET /pair` (outside `/v1`, no token) is a small page that reads the code after `#` in the browser and opens the app with `june://pair`. The code never reaches the server or its logs. Without `public_url`, a server listening on a specific address gives a `june://pair` link instead. See [deploy.md](docs/deploy.md) for `tailscale serve`.
- **Who can reach the server:** `june setup` writes `host = "127.0.0.1"` when the phone comes through `tailscale serve` or a tunnel. In Docker, the compose example publishes the port on `127.0.0.1` only (its comments say how to widen it; the setup wizard in Docker says so too if you pick the home network), drops all capabilities and sets `no-new-privileges`, and the Dockerfile's base image is pinned by digest.
- A damaged `devices.json` stops the server at startup with one line saying so.

## Choices the contract leaves to the server

| Topic | What the server does |
|---|---|
| "Over Tailscale or https", for approving a cost | Allowed when the request used `https`, came from this machine, or came from an address in the ranges Tailscale gives out. Anything else is `403 forbidden`. Denying, and approving something free, work from anywhere. |
| The same, inside a container | A container with a published port sees every request as coming from its gateway, so it would refuse every cost. Run it on the host's network (`network_mode: host`) to let it see who is asking. |
| The spending cap | `[actions] daily_spending_cap` in the config: the most that approvals may add up to in one day, as a decimal string. Empty or absent means no cap. |
| `revision` in `POST /proposals/{id}` | Required, for approve and deny alike. Without it: `422`. |
| An edit that changes nothing | Returns the proposal with the same `revision`. |
| What can be edited in the samples | Quantity and pickup on the latte; people and time on the table. Changing the quantity (1 to 20) changes the cost. |
| An ingest item that is `too_big` | More than 64,000 bytes as JSON. |
| `DELETE /sources/{id}?forget=true` | Immediate here, because nothing was really learned. The `forgetting` phase is shown for a moment so the app has something to draw. |
| `remember` on a consent | One entry per yes, kept until you delete it or change `cloud`. A remembered no is not kept. |
| While pairing is paused or off | `401` with `invalid_code`, and a message that says why. |
| A bad upload or recording (wrong type, empty, too big) | `422` with `invalid_request`. |
| What an uploaded image is | Decided from the bytes, not from the `Content-Type` header. |
| `width` and `height` | As the image is shown: a photo stored sideways with a "turn me" note is measured upright. |
| Thumbnails | JPEG, or PNG when the original is PNG. Never bigger than the original. |
| An image id that does not exist, in a request body | `422` with `invalid_request`. In the call, an unknown image is ignored; in an ingest batch, that one item is refused. |
| Stream payloads | ASCII only: other characters are `\uXXXX` escapes, so no line separator can split an event. |
| `today.summary` | A short phrase without a capital or a full stop; the app shows it after the date. |
| A status outside the contract's list | The error code is `error`. Nothing sends one today. |

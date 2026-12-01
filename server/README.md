# June server

June's backend: the API the app talks to, and later the wiki memory, the data import and the nightly jobs.

Right now it is a skeleton. Every endpoint in [docs/api.md](../docs/api.md) v0.3 answers with invented sample data, so the app can show every screen before the home machines are on.

## Run it

You need [uv](https://docs.astral.sh/uv/). Nothing else: no config file, no home machines.

```bash
cd server
uv run june-server
```

It prints a six-digit pairing code and listens on `http://127.0.0.1:8787/v1`. Interactive docs are at `/docs`.

Pair once to get a token, then send it with every request:

```bash
curl -s -X POST localhost:8787/v1/pair -H 'content-type: application/json' -d '{"code":"<code from the console>","device_name":"laptop"}'
```

```bash
curl -s localhost:8787/v1/today -H 'authorization: Bearer <token>'
```

Options:

| Flag | Environment | What |
|---|---|---|
| `--config PATH` | `JUNE_CONFIG` | Config file. Default: `config/june.local.toml`, looked for in this folder and its parents. Without one, built-in defaults. |
| `--host`, `--port` | | Where to listen. Default: from config, else `127.0.0.1:8787`. Use `--host 0.0.0.0` to reach it from a phone, on Tailscale or a home network you trust: it is plain http. |
| `--pair-code 123456` | `JUNE_PAIR_CODE` | A fixed pairing code, for development only. Without it the code is random, works once, and a new one is printed after each pairing. |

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
| `src/june_server/devices.py` | Pairing and device tokens |
| `src/june_server/uploads.py` | Uploaded images and their thumbnails |
| `docs/memory.md` | Design of the wiki memory (phase 1) |

## What the skeleton does

- State lives in memory and starts from the sample data on every launch. Editing a wiki page, undoing a change, sending a chat message or answering an approval works until the server stops.
- Two things are written to disk, both under `<data_dir>` (`data/` is gitignored):
  - `devices.json`: one hash per paired device, so a phone stays paired across restarts.
  - `uploads/`: each uploaded image as it arrived, a small note with its size and type, and its thumbnail once someone asks for it.
- The sample pictures are painted in code the first time one is fetched. No photo files are in the repository.
- Chat replies are three canned answers, streamed a few words at a time. One of them comes with a picture.
- A new task runs a scripted agent: three steps, then an approval. Approve or deny and it finishes. The sample tasks cover all four statuses.
- `/call` accepts audio and ignores it. After every three seconds of sound it plays one scripted turn. Send it an image and June "looks" at it and shows it back on a card.
- Today has nine cards: three plain ones and one for each kind of view. Between them they carry one action of every kind, each pointing at something that exists.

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

- The code is six digits, works once, and is replaced after each pairing.
- After five wrong codes the server shows a new code and pauses pairing: a minute the first time, twice as long each time it happens again, up to an hour. A good pairing resets that.
- With a fixed code there is no new code to show, so after five wrong codes pairing stays off until the server restarts.
- `DELETE /v1/pair` forgets the token that calls it.
- A damaged `devices.json` stops the server at startup with one line saying so.

## Choices the contract leaves to the server

Contract v0.3 is still in review (pull request 14). Where it is silent, or where the review asked for a change, the server does the following; rows marked **(review)** follow what the server-side review proposed and will move with the contract.

| Topic | What the server does |
|---|---|
| Leaving `agent` out of a chat message **(review)** | Means `local`, as before `auto` existed. Only `"agent": "auto"` lets the server choose. |
| Privacy defaults **(review)** | `cloud` is `ask`. `never_send` is `messages`, `health`, `money`, `location`. |
| `never_send` categories **(review)** | The nine source ids and `money`. Anything else is `422`. |
| Answering a proposal **(review)** | Once. The same answer again returns the proposal and runs nothing; a different one, or any answer after it expired, is `409 conflict`. |
| When `POST /proposals/{id}` returns | At once, with status `approved`. `done` follows; read it with `GET /proposals/{id}` or see the card change on `/today/stream`. |
| `edits` | Matched to a detail by its `label`. An unknown label is `422` and nothing changes. |
| `/today/stream` **(review)** | Sends every current card on connect, then changes. It never ends by itself. |
| No to a consent question, or two minutes of silence **(review)** | June answers with the local model. |
| `remember` on a consent **(review)** | Stops the asking for the cloud agent until the `cloud` setting changes. |
| `"agent": "claude"` while `cloud` is `never` | `409 conflict`, and the message is not stored. |
| A draft that is edited after `send` **(review)** | The waiting proposal to send it expires. `send` twice without an edit returns the same proposal. |
| Connecting a source the config turned off | `409 conflict`. Its `detail` says why it is off. |
| `POST /ingest` for a source that is not connected | `409 conflict`. |
| `DELETE /sources/{id}?forget=true` | Immediate here, because nothing was really learned. The real one will take time. |
| `ticket.when`, `order.eta` | Times in the usual format. |
| `Transaction.amount` | Negative is money out. |
| New id prefixes | `prop_`, `drf_`, `mtg_`, `acct_`, `txn_`, `cns_`, `prf_`. |
| While pairing is paused or off | `401` with `invalid_code`, and a message that says why. |
| A bad upload or recording (wrong type, empty, too big) | `422` with `invalid_request`. |
| What an uploaded image is | Decided from the bytes, not from the `Content-Type` header. |
| `width` and `height` | As the image is shown: a photo stored sideways with a "turn me" note is measured upright. |
| Thumbnails | JPEG, or PNG when the original is PNG. Never bigger than the original. |
| An image id that does not exist, in a request body | `422` with `invalid_request`. In the call, an unknown image is ignored. |
| Stream payloads | ASCII only: other characters are `\uXXXX` escapes, so no line separator can split an event. |
| `today.summary` | A short phrase without a capital or a full stop; the app shows it after the date. |
| A status outside the contract's list | The error code is `error`. Nothing sends one today. |

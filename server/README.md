# June server

June's backend: the API the app talks to, and later the wiki memory, the data import and the nightly jobs.

Right now it is a skeleton. Every endpoint in [docs/api.md](../docs/api.md) v0.2 answers with invented sample data, so the app can show every screen before the home machines are on.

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
| `src/june_server/sample.py` | The invented sample data |
| `src/june_server/state.py`, `tasks.py` | What the skeleton keeps in memory |
| `src/june_server/memory/` | The wiki: page files, the git store, the search index |
| `src/june_server/devices.py` | Pairing and device tokens |
| `src/june_server/probe.py` | Looks at the home machines for `/status` and `check` |
| `src/june_server/uploads.py` | Uploaded images and their thumbnails |
| `docs/memory.md` | Design of the wiki memory (phase 1) |

## What the skeleton does

- Most state lives in memory and starts from the sample data on every launch. Undoing a change, sending a chat message or answering an approval works until the server stops.
- **The wiki is real.** Its pages are markdown files in a git repository under `<data_dir>/sample/wiki/`, with a search index beside them, filled with the sample pages the first time it is used. An edit from the app is a commit signed "You", and it is still there after a restart. Search is full text: every word must be on the page, the last word may be unfinished, case and accents do not matter. The design is in [docs/memory.md](docs/memory.md). It needs the `git` command.
- Three things are written to disk, all under `<data_dir>` (`data/` is gitignored):
  - `sample/`: the wiki and its index, as above.
  - `devices.json`: one hash per paired device, so a phone stays paired across restarts.
  - `uploads/`: each uploaded image as it arrived, a small note with its size and type, and its thumbnail once someone asks for it.
- The sample pictures are painted in code the first time one is fetched. No photo files are in the repository.
- Chat replies are three canned answers, streamed a few words at a time. One of them comes with a picture.
- A new task runs a scripted agent: three steps, then an approval. Approve or deny and it finishes. The sample tasks cover all four statuses.
- `/call` accepts audio and ignores it. After every three seconds of sound it plays one scripted turn. Send it an image and June "looks" at it and shows it back on a card.
- Today's three cards carry one action of each kind (`open`, `draft`, `run`, `link`), each pointing at something that exists.

## Pairing

- The code is six digits, works once, and is replaced after each pairing.
- After five wrong codes the server shows a new code and pauses pairing: a minute the first time, twice as long each time it happens again, up to an hour. A good pairing resets that.
- With a fixed code there is no new code to show, so after five wrong codes pairing stays off until the server restarts.
- `DELETE /v1/pair` forgets the token that calls it.
- A damaged `devices.json` stops the server at startup with one line saying so.

## Choices the contract leaves to the server

| Topic | What the server does |
|---|---|
| While pairing is paused or off | `401` with `invalid_code`, and a message that says why. |
| A bad upload (wrong type, not an image, empty, over 15 MB, too many pixels) | `422` with `invalid_request`. |
| What an uploaded image is | Decided from the bytes, not from the `Content-Type` header. |
| `width` and `height` | As the image is shown: a photo stored sideways with a "turn me" note is measured upright. |
| Thumbnails | JPEG, or PNG when the original is PNG. Never bigger than the original. |
| An image id that does not exist, in a request body | `422` with `invalid_request`. In the call, an unknown image is ignored. |
| Stream payloads | ASCII only: other characters are `\uXXXX` escapes, so no line separator can split an event. |
| `today.summary` | A short phrase without a capital or a full stop; the app shows it after the date. |
| A status outside the contract's list | The error code is `error`. Nothing sends one today. |

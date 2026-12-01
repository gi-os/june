# June server

June's backend: the API the app talks to, and later the wiki memory, the data import and the nightly jobs.

Right now it is a skeleton. Every endpoint in [docs/api.md](../docs/api.md) v0.1 answers with invented sample data, so the app can show every screen before the home machines are on.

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
| `--host`, `--port` | | Where to listen. Default: from config, else `127.0.0.1:8787`. Use `--host 0.0.0.0` to reach it from a phone. |
| `--pair-code 123456` | `JUNE_PAIR_CODE` | A fixed pairing code, for development. Without it the code is random, works once, and a new one is printed after each pairing. |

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
| `src/june_server/devices.py` | Pairing and device tokens |
| `docs/memory.md` | Design of the wiki memory (phase 1) |

## What the skeleton does

- State lives in memory and starts from the sample data on every launch. Editing a wiki page, undoing a change, sending a chat message or answering an approval works until the server stops.
- The only thing written to disk is `<data_dir>/devices.json`: one hash per paired device, so a phone stays paired across restarts. `data/` is gitignored.
- Chat replies are three canned answers, streamed a few words at a time.
- A new task runs a scripted agent: three steps, then an approval. Approve or deny and it finishes. The sample tasks cover all four statuses.
- `/call` accepts audio and ignores it. After every three seconds of sound it plays one scripted turn.

## Where the contract is silent

Choices made here, to settle in a later contract version:

| Topic | What the server does |
|---|---|
| Optional fields (`?`) | Left out when empty, never `null`. |
| Times | ISO 8601, numeric offset, no fractional seconds: `2026-11-30T07:45:00-05:00`. |
| Status codes | `200` for anything with a body, `204` where the contract says so. |
| Error codes | `not_found` (404), `unauthorized` (401), `invalid_code` (401, wrong pairing code), `invalid_request` (422), `conflict` (409), `method_not_allowed` (405). |
| `status.version` | The server's version (`0.1.0`), not the contract's. |
| `Message.model` on your own messages | An empty string. |
| `weekday` | The English name: `Monday`. |
| `history[].replaced_by` | The id of the fact that replaced the old text. |
| `Action.target` | `open`: a tab name (`today`, `days`, `chat`, `map`, `learned`) or a page id (`pg_…`). `draft`: a draft id. |
| `today.summary` | A short phrase without a capital or a full stop; the app shows it after the date. |
| Stream payloads | ASCII only: other characters are `\uXXXX` escapes, so no line separator can split an event. |
| Boards inside boards | Not in the sample data: the contract does not say how one appears in `items`. |
| `/map` | Each board comes with its items, same as `/map/boards/{id}`. |
| `/call` auth | The same `Authorization` header, sent with the WebSocket handshake. |

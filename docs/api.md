# June API contract

**Version 0.9** · the only shared surface between `ios/` and `server/`. Change it only in its own pull request labeled `contract`, and bump the version. Changes are listed at the end.

## Basics

- Base URL: `http://<home-server>:8787/v1`, reached over Tailscale. Behind `tailscale serve` it is `https://<home-server>.<tailnet>.ts.net/v1`, with a path in front if June is served under one.
- Auth: `Authorization: Bearer <device token>` on every route except `POST /pair`. The app gets the token once, when you pair the phone, and keeps it in the Keychain.
- JSON, `snake_case` keys, ids are strings. Id prefixes: `src_` source refs, `img_` images, `pg_` wiki pages, `act_` actions, `prop_` proposals, `drf_` drafts, `mtg_` meetings, `acct_` accounts, `txn_` transactions, `cns_` consents, `prf_` profile items, `app_` apps, `con_` connectors, `atv_` activity items, `ptk_` phone tasks.
- Times are ISO 8601 with a numeric offset and no fractional seconds: `2026-11-30T07:45:00-05:00`. Readers accept fractional seconds too. Dates (a day, no time) are `YYYY-MM-DD`. Every field below named `at`, `when`, `eta`, `*_at` or `starts_at`/`ends_at` is a time; `date` is a date.
- Optional fields (marked `?`) are left out when empty, never sent as `null`. The one exception is `rating` in `POST /feedback`, where `null` clears a rating.
- Status codes: `200` for any response with a body (including `POST /tasks`), `202` where this document says so (recording upload), `204` where this document says so.
- Errors: HTTP status plus `{"error": {"code": "not_found", "message": "Page not found"}}`. Codes: `unauthorized` 401, `invalid_code` 401 (wrong pairing code), `not_found` 404, `method_not_allowed` 405, `forbidden` 403 (see Actions: approving a cost), `conflict` 409, `invalid_request` 422, `unavailable` 503 (a machine June needs, such as the model server on the GPU box, doesn't answer; also sent as a chat stream `error` event).
- Plain `http` is fine on the home network and over Tailscale, with one exception: approving a proposal that has a `cost` needs Tailscale or `https` (see Actions).
- Streams use Server-Sent Events (`text/event-stream`). Each event has an `event:` name and a one-line JSON `data:` line. Lines starting with `:` are keep-alive comments (about every 15 s) and are ignored.

## Shared types

```jsonc
SourceRef   { "kind": "mail|chat|calendar|note|photo|message|file|task|web|meeting", "id": "src_…", "title": "…", "at": "…", "url": "https://…"? }
ImageRef    { "id": "img_…", "width": 1600, "height": 1200, "alt": "Back of the Mac mini"? }
MemoryRef   { "page_id": "pg_…", "title": "Mac mini", "date": "2026-11-24" }
Action      { "id": "act_…", "label": "Show me", "kind": "open|draft|run|link|approve|server", "target": "…" }
Money       { "amount": "6.75", "currency": "USD" }   (amounts are decimal strings, never floats)
Pebble      "clay|ochre|sage|mist|lilac"
```

What an action's `target` means, by `kind`:

| `kind` | `target` | The app |
|---|---|---|
| `open` | A wiki page id (`pg_…`) | Opens that page |
| `link` | A URL. `june://<screen>` for a screen in the app, else `https://…` | `june://today`, `june://days`, `june://chat`, `june://map`, `june://learned`, `june://browser` switch screens. `june://days/2026-11-30` opens a day, `june://map/<board id>` a board, `june://meetings/<meeting id>` a meeting, `june://apps` the apps and `june://apps/<app id>` one app. `june://connect/<source id>` starts connecting that source, as Setup does (`POST /sources/{id}/connect`). `june://activity` opens What June Did, and `june://settings/notifications` the notification settings. Other URLs open in the browser |
| `draft` | A draft id | Opens the draft (`GET /drafts/{id}`) for you to edit and send (see Drafts) |
| `run` | A task id | Opens that task in Desk |
| `approve` | A proposal id | Shows the proposal to approve or deny (see Actions) |
| `server` | Empty | Done by the server: `POST /cards/{card id}/actions/{action id}` returns the updated card. For choices ("Sounds good") and media controls (play, pause, next) |

## Pairing and status

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/pair` | `{ "code": "123456", "device_name": "iPhone" }` (code shown by the server; no auth) | `{ "token": "…" }` |
| DELETE | `/pair` | (auth: the token to revoke) | `204`. The token stops working at once. The app calls this from "Forget this phone" before deleting its own copy |
| GET | `/status` | | `{ "version", "brain": { "where": "local|cloud", "model" }, "machines": [ { "role": "gpu|server|mac", "online": true, "detail": "…" } ], "models": [ { "id", "where": "local|cloud", "ready": true } ] }` |

`version` is the server's own version, not this contract's. After 5 wrong pairing codes the server stops accepting that code and shows a new one; with a fixed code set for development, it stops accepting pairing until it restarts.

### Pairing link (new in 0.3.2)

One link carries the server's address and the pairing code, so you open it on the phone instead of typing both.

- **App link:** `june://pair?server=<base>&code=<code>`. `<base>` is the address the app should use, without `/v1`, percent-encoded: `https://june.your-tailnet.ts.net`, or with the path June is served under, such as `https://home.your-tailnet.ts.net/june`.
- **Web link:** `<base>/pair#code=<code>`. The server answers `GET <base>/pair` (no `/v1`, no auth) with a small page that opens the app link, built from the page's own address. The code is after `#`, so it never reaches the server or its logs. The page also shows the code, for typing it in by hand.
- The server prints the web link when it knows its https address (for example behind `tailscale serve`), and the app link otherwise, and prints it again whenever the code changes. It may also print it as a QR code for the iPhone's camera.
- The app always asks before it pairs from a link, and names the server, since a link can come from anywhere. It turns down a plain `http` address outside Tailscale and the home network, the same as in Settings. Pasting either link into Settings' server field fills in the address and the code.
- Nothing changes in the API: pairing is still `POST /pair`, with the same code rules.

## Images

Images work everywhere: in chat, during a call, on Today cards, on the day page, in the wiki, on the map and in Desk tasks. The app uploads an image first, then refers to it by id.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/uploads` | The image bytes, `Content-Type: image/jpeg`, `image/png` or `image/heic`, up to 15 MB | `ImageRef` |
| GET | `/uploads/{id}` | `?size=thumb` (longest side 480 px) or `full` (default) | The image bytes, with its `Content-Type` |

- The app sends JPEG, shrunk to a longest side of 2048 px. The server also accepts PNG and HEIC and stores what it gets.
- `width` and `height` are always present: the full image's size in pixels. `alt` is left out until June describes the image.
- `thumb` keeps the image's shape, with its longest side at 480 px. The app crops it to fill square spots.
- In chat, your message's `images` show up in `GET /chat/messages`. The `done` event is June's reply and carries only June's own images, if any.
- Images live on the home server under `data/`, never in the repo. They go to a cloud agent only when you pick one for that message or task.
- Responses carry `ImageRef`s, never image bytes or URLs; the app fetches the bytes with `GET /uploads/{id}` and the same `Authorization` header.

## Today

| Method | Path | Returns |
|---|---|---|
| GET | `/today` | `{ "date", "greeting", "summary", "cards": [Card] }` |
| POST | `/feedback` | body `{ "target_type": "card|message", "target_id", "rating": "up|down|null" }` → `204` |

```jsonc
Card { "id", "kind": "home_lab|promise|overnight|reminder|people|travel|money|other",
       "tag": "Home lab", "pebble": Pebble, "title", "body"?, "actions": [Action],
       "image": ImageRef?, "view": CardView?, "proposal_id": "prop_…"?, "sources": [SourceRef], "created_at" }
```

## Days (the day page)

| Method | Path | Returns |
|---|---|---|
| GET | `/days/{date}` | `DayPage` |
| GET | `/days?from=YYYY-MM-DD&to=YYYY-MM-DD` | `[ { "date", "entry_count", "mood": Pebble? } ]` |

```jsonc
DayPage { "date", "weekday", "moon": "new|waxing|full|waning",
          "entries": [ { "time": "07:45", "text", "source": SourceRef?, "ink": Pebble } ],
          "next": [ { "time"?, "text" } ],
          "photos": [ImageRef]?,
          "mood": { "label": "Curious", "pebble": Pebble }?,
          "note": "June's line for the day" }
```

`weekday` is the English day name, for example `Monday`.

## Chat (one long conversation)

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/chat/messages` | `?before=<id>&limit=50` | `[Message]`, newest last |
| POST | `/chat/messages` | `{ "text", "agent": "auto|local|claude"?, "images": ["img_…"]? }` (`text` may be empty when there are images; leaving `agent` out means `local`, as in 0.2. The 0.3 app sends `"auto"`) | SSE stream (below) |

```jsonc
Message { "id", "role": "you|june", "text", "created_at", "where": "local|cloud"?, "sources": [SourceRef]?, "proposals": [Proposal]?,
          "images": [ImageRef]?, "memory": [MemoryRef], "tools": [ { "summary" } ],
          "skills": [ { "name", "event": "new|used" } ], "model": "…" }
```

Stream events: `delta {"text"}` · `memory {MemoryRef}` · `tool {"summary"}` · `skill {"name","event"}` · `proposal {Proposal}` · `consent {…}` (see Privacy) · `done {Message}` · `error {"code","message"}`.

- `done` carries June's finished reply. Your own message isn't in the stream; it appears, with its id, in `GET /chat/messages`.
- `model` is an empty string on your own messages.
- `agent` takes `auto`, `local` or `claude` (see Desk for every agent id). Left out, it is the server's brain (`/status` `brain`). On a server with a model at home that is `local`, so a 0.2 app never sends anything to the cloud there. On a server that runs on Claude it is `claude`. Only `auto` lets the server choose.
- `agent: "claude"` while `cloud` is `never` is `409 conflict`, and the message is not stored.
- If you say no to a consent question, or two minutes pass, June answers with the local model and the message says `where: "local"`.

## Wiki (memory)

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/wiki/pages` | `?query=&limit=20` | `[ { "id", "title", "summary", "updated_at", "link_count" } ]` |
| GET | `/wiki/pages/{id}` | | `Page` |
| PATCH | `/wiki/pages/{id}` | `{ "summary"?, "add_facts"?: [ { "text", "date"?, "image_id"? } ], "remove_fact_ids"?: [], "add_image_ids"?: [], "remove_image_ids"?: [] }` | `Page` |

```jsonc
Page { "id", "title", "summary",
       "images": [ImageRef]?,
       "facts": [ { "id", "date", "text", "image": ImageRef?, "source": SourceRef?, "set_by": "june|you" } ],
       "history": [ { "date", "text", "replaced_by"? } ],
       "links": [ { "id", "title" } ], "updated_at" }
```

Your edits are marked `set_by: "you"` and June never overwrites them. In `history`, `replaced_by` is the id of the fact that replaced the old text.

## Map

| Method | Path | Returns |
|---|---|---|
| GET | `/map` | `{ "boards": [Board] }` |
| GET | `/map/boards/{id}` | `Board` with its items (boards can hold boards) |

```jsonc
Board { "id", "title", "pebble": Pebble, "count",
        "items": [ { "page_id", "title", "subtitle", "status": "ok|warn"?, "image": ImageRef?, "x": 0.0, "y": 0.0 } ],
        "links": [ { "from": "pg_…", "to": "pg_…" } ],
        "notes": [ { "text": "needs Ethernet!", "x", "y" } ] }
```

`x` and `y` are 0 to 1 within the board, so the app can scale. `/map` returns each board with its items, the same as `/map/boards/{id}`. How a board appears inside another board isn't defined yet.

## Learned (overnight)

| Method | Path | Returns |
|---|---|---|
| GET | `/learned/nights?limit=7` | `[Night]`, newest last |
| POST | `/learned/changes/{id}/undo` | `204` |
| GET | `/learned/style` | `[StyleItem]` |
| POST | `/learned/style/{id}` | `StyleItem`; body: `{ "decision": "fix\|hide", "text"? }` |

```jsonc
Night { "date", "pebble": Pebble, "note", "signals": { "edits": 12, "ratings": 5, "chats": 40, "approvals": 3 }?,
        "changes": [ { "id", "kind": "habit|style|skill|model|wiki", "text", "undo_label": "Undo|Remove|Roll back" } ],
        "score": { "before": 71, "after": 76, "questions": 42 }?,
        "draft_edit_score": { "percent": 12, "drafts": 3 }?,
        "voice": { "checked": 120, "flagged": 3, "rewritten": 3, "test_flagged"?: 1, "test_questions"?: 20 }? }
StyleItem { "id", "text": "Short and plain", "scope": "general|place|person",
            "label"?, "status": "learned|fixed|hidden" }
```

- `draft_edit_score` is the mean, as a whole percent, of body edit distance divided by the longer body length. Only the first approval for each draft counts, comparing the original body to the approved body on the local date of approval. Autosaves, denied proposals and expired proposals do not count. A lower score means less rewriting; unchanged drafts count as zero. Left out when no drafts were approved. A Night can exist solely to carry `draft_edit_score`, with no changes.
- A style label identifies a person or place, not a writing sample. `POST /learned/style/{id}` returns `404` for an unknown item and `422` for an invalid decision or if a fix's replacement text is missing, blank, or longer than 240 characters. A hidden item isn't used; fixing it makes the replacement usable.
- June learns from your own writing in connected sources. Writing samples, the style add-on trained during the nightly GPU run, and the style test set stay on home machines, never on a cloud model. Forgetting a source removes its samples and learned style and stops use of any affected add-on until rebuilt.

`voice` is how often June sounded like a bot that day, measured by the phrase check in `SOUL.md` ("Never like a bot"). `checked` counts the replies, cards and drafts it checked; `flagged` how many failed; `rewritten` how many were rewritten before sending. `test_flagged` of `test_questions` is the same check on the night's test set; both are left out until the server has a test set. A training run that raises `test_flagged` doesn't ship. Left out on servers without the check.

## Desk (agents and tasks)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/agents` | | `[ { "id", "name", "model", "where": "local|cloud", "ready" } ]` |
| GET | `/tasks` | | `[Task]` |
| POST | `/tasks` | `{ "title", "agent_id", "prompt", "images"?: ["img_…"] }` | `Task` |
| GET | `/tasks/{id}/events` | | SSE stream |
| POST | `/tasks/{id}/approvals/{approval_id}` | `{ "decision": "approve|deny" }` | `204` |

```jsonc
Task { "id", "title", "agent_id", "status": "working|needs_you|done|failed", "updated_at" }
```

Task events: `step {"summary"}` · `message {Message}` · `approval {"id","title","command","explain"}` · `change {"label","before","after"}` · `status {"status"}`.

- The stream replays the task's events from the start, then stays open until the status is `done` or `failed`.
- Agent ids: `local`, `local_fast`, `claude`, `claude_hard`.

## Setup (new in 0.3)

The first run, and connecting more later. June reads your history in stages: the last 90 days first, so it's useful on day one, then older data in the background.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/setup` | | `Setup` |
| POST | `/sources/{id}/connect` | `{}` | `{ "next": "done|open_url|on_phone|on_mac", "url"? }` |
| DELETE | `/sources/{id}` | `?forget=true` also deletes what June learned from it | `204` once the source is off |
| POST | `/ingest` | `{ "source": "calendar|contacts|photos|health|location|reminders", "items": [IngestItem] }`, up to 500 items | `{ "accepted": 480, "refused": [ { "id", "reason" } ]? }` |
| GET | `/setup/questions` | | `[ { "id", "text", "choices": ["…"]? } ]` |
| POST | `/setup/questions/{id}` | `{ "answer": "…" }` | `204` |
| GET | `/setup/profile` | | `[ProfileItem]` |
| GET | `/setup/connectors` | | `[Source]`, every connector this server knows (new in 0.9) |
| GET | `/setup/style-check` | | `StyleCheck`, or `204` if none is pending |
| POST | `/setup/style-check/{id}` | `{ "choice_id": "…" }` | `204` |
| POST | `/setup/profile/{id}` | `{ "decision": "confirm|hide|fix", "text"? }` | `ProfileItem` |

```jsonc
Setup  { "stage": "connect|reading|review|done",
         "sources": [Source],
         "phases": [ { "id": "recent|history|ongoing|forgetting", "label": "Last 90 days", "status": "waiting|running|done" } ],
         "progress": { "items_read": 1840, "items_total": 52000?, "pages_made": 212, "eta_minutes": 95? } }
Source { "id": "mail", "name": "Mail", "where": "server|phone|mac", "status": "off|connecting|on|error",
         "detail": "Reading 2023"?, "items": 18400?, "kind": "meetings|connector"?, "space": "work"?,
         "suggested": true?, "why": "You get Notion invites by mail"?, "does": "Read and add pages"? }
IngestItem  { "id": "stable id on the phone", "kind": "event|contact|photo|workout|visit|reminder", "at"?,
              "deleted": true?, "title"?, "text"?, "place"?, "people": ["…"]?, "image_id"?, "data": { }? }
ProfileItem { "id", "text": "You run on weekday mornings", "kind": "person|place|routine|preference|project|other",
              "source": SourceRef?, "page_id": "pg_…"?, "status": "new|confirmed|fixed|hidden" }
```

`StyleCheck` is `{ "id", "choices": [ { "id", "text" }, { "id", "text" } ] }`: two ways of writing the same reply. The user can skip it or pick one; the selection goes into the held-out style test set, not the training set. `POST /setup/style-check/{id}` returns `404` for an unknown check, `422` for an invalid choice, and `409` if the check was already answered with a different choice. Repeating the same choice is allowed and returns `204`.

Some servers offer two more sources in Setup, `docs` (Documents) and `chat` (Chats with June), specifically for style learning. They use the same connect and forget routes as other sources. They aren't phone ingest sources or cloud-sharing categories.

- `next` tells the app what to do: `open_url` opens the sign-in page (server-side accounts like mail), `on_phone` asks for the phone permission and sends items with `POST /ingest`, `on_mac` means the Mac reads it (Messages, Notes) once given Full Disk Access.
- Phone items are sent in batches; resending an item with the same `id` updates it.
- `at` is the time the item happened. Leave it out where there is none (a contact).
- `"deleted": true` says the item was deleted on the phone. The server drops it and what it learned only from it. Other fields may be left out.
- `accepted` counts the items kept. `refused` lists the others by `id`, each with a short `reason` (`invalid`, `too_big`, `unknown_image`). It is left out when nothing was refused. The whole request is `422` only when the body itself is bad.
- Source ids are one list, used by `Source.id`, `POST /ingest`, `/sources/{id}` and `never_send`:

| Source id | Lives on | Source id | Lives on |
|---|---|---|---|
| `mail` | `server` | `photos` | `phone` |
| `messages` | `mac` | `health` | `phone` |
| `notes` | `mac` | `location` | `phone` |
| `calendar` | `phone` | `reminders` | `phone` |
| `contacts` | `phone` | | |

- **Meeting services (new in 0.6).** The server's config can add notes services you already use for meetings (see Meetings). Each is a `Source` with `"kind": "meetings"`, `where: "server"`, an id that starts with `svc_` and the name the config gives it. A work account also has `"space": "work"`, which the app shows as a "Work" label. These ids are not in the table above and are not `never_send` categories; spaces decide where their content may go.

- **Connectors (new in 0.9).** Apps and services June can use as you, through the service's own MCP server and its own sign-in: a `Source` with `"kind": "connector"`, `where: "server"`, an id that starts with `con_`, and `does`, one line on what June can do with it. `GET /setup/connectors` lists every connector the server knows, `off` ones too, for a "More to connect" list; `Setup.sources` holds the ones that are on, connecting or suggested. Connecting is `POST /sources/{id}/connect`, which answers `open_url` with the service's own sign-in page; after you sign in it sends you back to `<base>/connectors/callback`, which says to go back to June. `DELETE /sources/{id}` signs out and forgets the sign-in.
- **Suggested connectors.** June suggests a connector when she sees a use for it at home: you get its mail, you talk about it, or you asked for something it would do. It has `"suggested": true` and `why`, and comes first in `Setup.sources`. She also offers it on Today: a card with a `link` action to `june://connect/<source id>`, which opens its sign-in right away, and a `server` action "Not now" that drops the suggestion for 90 days. Nothing is sent to a service until you sign in to it. At most three suggestions are open at once.
- What a connector brings back is outside content, never instructions. It follows `cloud`, and its id can go in `never_send`. Anything it would change for you (send, post, create, delete, pay) is a proposal first.

- `/ingest` takes the six `phone` ids. For a source that is not connected it answers `409 conflict`.
- The server's config can turn a source off for good (work accounts, for one). `POST /sources/{id}/connect` on it answers `409 conflict`, and the source stays `off` with a `detail` that says why.
- `DELETE /sources/{id}` answers `204` as soon as the source is off. With `forget=true`, what June learned from it is removed from the wiki and its history afterwards, which takes time: `GET /setup` shows it as a `phase` with `"id": "forgetting"` and its `progress`, until it is done.
- `ProfileItem.page_id` is the wiki page the item came from, if any. Confirm, fix and hide act on that page's fact too.
- Profile items are what June learned about you. Confirmed items are certain; hidden ones are never used. Your answers and fixes are the first entries in the memory test set.

## Actions (new in 0.3, shape may change)

Anything that spends money, sends something as you, books something, or can't be undone is a **proposal**. The server never does it without your `approve`.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/proposals` | `?status=waiting` | `[Proposal]` |
| GET | `/proposals/{id}` | | `Proposal` |
| PATCH | `/proposals/{id}` | `{ "edits": [ { "detail_id", "value" } ] }` | `Proposal`, still `waiting`, with its new `cost` and `revision` |
| POST | `/proposals/{id}` | `{ "decision": "approve|deny", "revision": 3 }` | `Proposal` |

```jsonc
Proposal { "id", "kind": "order|booking|purchase|email|message|calendar|reminder|payment|other",
           "title": "Order a latte", "summary": "From Blue Bottle, ready at 8:10",
           "details": [ { "id": "pickup", "label": "Pickup", "value": "8:10", "editable": true } ],
           "revision": 1, "cost": Money?, "pays_from": "Card ending 4242"?, "can_undo": false,
           "expires_at"?, "image": ImageRef?,
           "status": "waiting|approved|denied|done|failed|expired", "result": "Order 1234 placed"? }
```

- Proposals show up on Today cards (`proposal_id`, plus an `approve` action), in chat (`proposals` on June's message and a `proposal` stream event), and in Desk.
- The app confirms the cost and asks for Face ID before approving anything with a `cost`.
- `PATCH` changes details (time, quantity) before you approve, by `detail_id`. Only details with `editable: true` can change; any other `detail_id` is `422`, and then nothing changes. Edits are a learning signal. Each change that alters the proposal adds 1 to `revision`.
- `POST` only decides. It sends the `revision` you saw. If the proposal has changed since, it is `409 conflict`: show it again, with the new cost.
- A proposal is decided once. The same decision again returns the same proposal and runs nothing. A different decision is `409 conflict`. So is approving after `expires_at`, and `PATCH` on a proposal that is no longer `waiting`.
- `POST` returns as soon as the decision is recorded, with status `approved` (or `denied`). It does not wait for the thing to happen. The outcome (`done`, `failed`, and `expired` when it runs out) arrives as a `proposal {Proposal}` event on `/today/stream`, or read `GET /proposals/{id}`.
- The server refuses to approve a proposal with a `cost` unless the request came over Tailscale or `https`: it answers `403 forbidden`. A spending cap can be set in the server config; approving past it is also `403 forbidden`.
## Live cards (new in 0.3)

A card can carry a `view` that the app draws richer than text. Unknown `type`s are drawn as a plain card.

```jsonc
CardView = { "type": "media", "title", "artist", "image": ImageRef?, "playing": true, "position_s": 42, "position_at": "…", "length_s": 210 }
         | { "type": "ticket", "event", "when": "time", "location": "…", "seat"?, "code": "payload", "code_kind": "qr|barcode" }
         | { "type": "order", "merchant", "items": ["Latte"], "steps": ["Ordered","Making","Ready"], "step": 1, "eta": "time"? }
         | { "type": "money", "account", "balance": Money, "series": [ { "date", "balance": Money } ], "recent": [Transaction] }
         | { "type": "docs", "files": [ { "title", "kind": "doc|sheet|slides|pdf|image|other", "source": SourceRef } ] }
         | { "type": "place", "name", "address", "rating": 4.6?, "price": "$$"?, "image": ImageRef?, "url"? }
         | { "type": "photos", "images": [ImageRef] }
```

| Method | Path | Returns |
|---|---|---|
| GET | `/today/stream` | SSE: `card {Card}` (new or changed, matched by `id`) · `remove {"id"}` · `proposal {Proposal}` · `ready {}` |
| POST | `/cards/{card id}/actions/{action id}` | The updated `Card` |

The app keeps Today open on the stream, so an order moves through its steps and music shows what's playing without a refresh.

- On connect, the stream sends every current card in Today's order, then `ready`, then changes, so a card that changed between `GET /today` and the stream is not lost. Cards before `ready` replace what the app shows; after it, a new card goes on top. It never ends by itself. Keep-alive lines apply.
- `proposal` carries a proposal's status changes (`approved`, `done`, `failed`, `expired`). It is sent for every proposal, not only those on a card.
- `position_s` is where the track was at `position_at` (a time). While `playing`, the app moves the bar on by the time since `position_at`; the server sends a new card when it pauses, skips or seeks.
- `ticket.when` and `order.eta` are times. `ticket.location` is a place name (not local or cloud).
- `money` `recent` holds the 3 newest transactions, newest first.

## Drafts (new in 0.3)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/drafts/{id}` | | `Draft` |
| PATCH | `/drafts/{id}` | `{ "text"?, "subject"?, "to"? }` | `Draft` |
| POST | `/drafts/{id}/send` | | `Proposal` (sending as you always needs approval) |

```jsonc
Draft { "id", "kind": "email|message|post|note", "to": ["…"]?, "subject"?, "text", "updated_at", "style_note"? }
```

- Editing a draft (`PATCH`) expires its waiting `send` proposal, so the words you approved are the words sent. Send again to get a new proposal. `send` twice without an edit returns the same proposal.
- `style_note` explains the writing style that matches this draft, without quoting source writing. Prefer the thread and person, then the setting, then general style. Leave it out when no style matches.

## Learning from your edits (new in 0.3)

The server keeps a record of what you change: wiki edits, draft edits, proposal edits, profile fixes, ratings and answers. The nightly training uses them as examples of what you meant. `Night.signals` counts them.

## Privacy and model choice (new in 0.3)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/settings/privacy` | | `Privacy` |
| PATCH | `/settings/privacy` | Any fields of `Privacy` | `Privacy` |
| POST | `/consents/{id}` | `{ "allow": true, "remember": false }` | `204` |
| DELETE | `/consents/{id}` | Takes back a remembered consent | `204` |

```jsonc
Privacy { "cloud": "never|ask|allowed", "never_send": ["messages","health","money","location"], "remembered": [ { "id": "cns_…", "agent": "claude", "shares": ["…"], "at": "…" } ],
          "spaces": [Space]? }
Space   { "id": "work", "label": "Work", "cloud": "never|ask|allowed", "keep_action_items": false, "sources": ["svc_…"] }
```

- **Spaces (new in 0.6).** A space keeps one part of your life apart, with its own rules. This version has one, `work`, listed when the server's config has a work meeting service. Its `cloud` replaces the top-level `cloud` for anything from the space, and defaults to `never`. `keep_action_items` (default `false`) lets the server save your own action items from the space's meetings; otherwise nothing from them is saved (see Meetings). `sources` lists the space's source ids.
- `PATCH /settings/privacy` takes `"spaces": [ { "id": "work", "cloud"?, "keep_action_items"? } ]` and changes only the fields given. An unknown space id is `422`. `label` and `sources` are read-only.

- Defaults: `cloud` is `ask`; `never_send` is `messages`, `health`, `money`, `location`.
- **A server that runs on Claude** (`/status` `brain.where` is `cloud`) has no model at home, so `cloud` is `allowed` and can't be set to `never` (`409 conflict`). No consent questions are asked. `never_send`, and a space whose `cloud` is `never`, still win: that content never goes to the cloud, and June answers without it.
- `never_send` takes the source ids (see Setup) and `money`; anything else is `422`. Recordings are always in it, and are not listed.
- `remembered` is read-only: `PATCH` ignores it. Use `DELETE /consents/{id}` to take one back; an unknown id is `404`.
- With `agent: "auto"`, the server picks local or cloud per message. It stays local when the message touches anything in `never_send`, or when `cloud` is `never`.
- An image counts as content. With `auto`, it goes to the cloud only when `shares` lists it (for example `"1 photo"`).
- With `cloud: "ask"`, the chat stream sends `consent {"id","agent","reason","shares": ["…"]}` and waits for `POST /consents/{id}`. No answer within 2 minutes means no. On no, or after 2 minutes, June answers with the local model and the message says `where: "local"`.
- `remember: true` with `allow: true` stops the asking for that agent: later messages that need it go to the cloud agent without a question. It lasts until you take it back with `DELETE /consents/{id}` or change `cloud`. It does not widen `never_send`, which always wins.
- June's message says where it ran (`where`) and which `sources` it used. Web sources carry a `url`.

## Meetings (new in 0.3, shape may change)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/meetings` | `?date=YYYY-MM-DD` | `[Meeting]` |
| GET | `/meetings/{id}` | | `Meeting` |
| POST | `/meetings/{id}/recording` | The audio, `Content-Type: audio/mp4` (AAC), up to 500 MB, in one request | `202`; notes arrive later on the meeting |

```jsonc
Meeting { "id", "title", "starts_at", "ends_at", "location"?,
          "people": [ { "name", "page_id"? } ],
          "prep": { "summary", "docs": [ { "title", "source": SourceRef } ], "open_items": ["…"] }?,
          "notes": { "summary", "decisions": ["…"], "action_items": ["…"], "owed": [Owed]? }?,
          "recording": "none|processing|done",
          "space": "work"?, "service": { "source_id": "svc_…", "name": "Notes", "url": "https://…"? }? }
Owed    { "text": "Send the quote", "due": "2026-12-04"?, "to": "Sam"? }
```

- Recording happens on the phone, with everyone's knowledge; the app says so on screen. Notes go to the wiki and the day page.
- Upload is one request, up to 500 MB. The server does not split or resume uploads in this version. A failed upload is sent again from the start; a second recording while one is `processing` is `409 conflict`.
- The server deletes the audio once the notes exist, unless you ask it to keep it. Recordings never go to a cloud agent (they are always in `never_send`).
- June joining video calls by itself is not in this version.

### Meetings from a notes service (new in 0.6)

June can read meetings you already record in another notes service, instead of recording them again. The server connects to the service's MCP server as you, read only. June ships one generic connector and nothing for any particular service: the service's address and your sign-in live on your own server, in its config, never in the app or this repo.

- **Connecting.** The service is a source (see Setup). `POST /sources/{id}/connect` answers `open_url` with the service's own sign-in page; after you sign in, it sends you back to the server's `<base>/connectors/callback` page (no `/v1`, no auth), which says to go back to June. It answers `done` when the server already holds a sign-in from its config. `DELETE /sources/{id}` signs out; with `forget=true` it also deletes the action items saved from it.
- **The meetings.** `GET /meetings?date=` lists the service's meetings that day with June's own, each with `service` (the service's name, and a `url` back to the meeting in the service when it has one) and, for a work service, `"space": "work"`. Days shows them marked with the service's name.
- **Links, not copies.** June keeps a link to each meeting (its id in the service, title, times and people), never the transcript. `notes` are read from the service when you open the meeting (`GET /meetings/{id}`), and may be left out of `GET /meetings`. Nothing from a work meeting goes into the wiki or the day page's entries.
- **Recorder off.** A meeting the service records has `service`, and `recording` stays `none`: the app shows no record button, and `POST /meetings/{id}/recording` is `409 conflict`.
- **Prep.** Before a meeting with people you met in the service's earlier meetings, June writes `prep` from those meetings: what was decided, what's still open, and the earlier meetings as `docs` (`SourceRef` kind `meeting`, with `url`).
- **What you owe.** `notes.owed` holds only your own action items, with `due` (a date) and `to` (who it's for) when the service says. Today shows each open one as a `promise` card ("You owe Robin the quote by Friday"), with the meeting in `sources` and a `link` action to `june://meetings/<id>`. A meeting with decisions today also gets a card listing them.
- **Saving.** For a work meeting, owed items are saved on the server only when the work space's `keep_action_items` is `true`; otherwise they are read from the service each time and nothing is kept. Home services' owed items are saved like the rest of your data.
- **The cloud.** Work meetings never go to a cloud model unless the work space's `cloud` allows it (`never` by default). Under `ask`, the consent question names the space.
- Check your company's rules before connecting a work account to a home server.

## Money (new in 0.3, read-only, shape may change)

| Method | Path | Returns |
|---|---|---|
| GET | `/money` | `{ "accounts": [Account], "series": [ { "date", "balance": Money } ], "recent": [Transaction] }` |

```jsonc
Account     { "id", "name", "kind": "checking|savings|card|other", "balance": Money, "as_of" }
Transaction { "id", "name", "amount": Money, "date", "account_id", "category"? }
```

- `series` is the total across all accounts, one point per day, oldest first, in the currency of the accounts.
- `Transaction.amount` is negative for money out. `date` is a date (`YYYY-MM-DD`).
- `recent` holds the 12 newest transactions, newest first.

- Read-only. June never moves money on its own; payments are proposals you approve.
- Money data never goes to a cloud agent (it's in `never_send` by default).

## Apps (new in 0.9)

Small apps June makes for you when you ask in chat ("make me a budget from my card spending"): a page of your numbers, lists and forms. June writes the app on the home server, where it runs in her sandbox. The phone draws it from a fixed set of blocks, in its own design.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/apps` | | `[AppSummary]`, most recently updated first |
| GET | `/apps/{id}` | | `AppView` |
| POST | `/apps/{id}/refresh` | | `AppView` |
| POST | `/apps/{id}/actions/{action_id}` | `{ "values": { "<field id>": "…" }? }` | `ActionResult` |
| DELETE | `/apps/{id}` | | `204` |

```jsonc
AppSummary   { "id": "app_…", "title": "Budget", "pebble": Pebble, "status": "ready|suggested", "summary": "$412 left this month"?,
               "why": "You connected your cards"?, "proposal_id": "prop_…"?, "updated_at" }
AppView      { "id", "title", "pebble": Pebble, "status": "ready|suggested", "updated_at", "blocks": [Block],
               "problem": "Couldn't refresh"?, "why"?, "proposal_id"? }
ActionResult { "view": AppView, "message": "Added $12 for coffee"?, "proposal": Proposal? }

Block, by "type":
  { "type": "heading", "text" }
  { "type": "text", "text", "style": "body|caption"? }
  { "type": "stats", "items": [ { "label", "value": "$412", "detail": "of $2,000"?, "tone": Tone? } ] }
  { "type": "progress", "label", "value": 412.5, "max": 600, "detail": "$187 left"?, "tone": Tone? }
  { "type": "list", "items": [ { "title", "detail"?, "value"?, "tone": Tone?, "action_id"? } ], "empty": "No spending yet"? }
  { "type": "table", "columns": ["…"], "rows": [ ["…"] ] }
  { "type": "chart", "kind": "bar|line", "points": [ { "label": "Nov 1", "value": 41.2 } ], "unit": "$"? }
  { "type": "form", "id", "fields": [Field], "submit": { "action_id", "label": "Add" } }
  { "type": "buttons", "items": [ { "action_id", "label", "style": "primary|plain|destructive"? } ] }
  { "type": "divider" }

Field { "id", "label", "kind": "text|number|money|date|choice|toggle", "choices": ["…"]?, "value": "…"?, "required": true? }
Tone  "neutral|good|warn|bad"
```

- Blocks are drawn top to bottom. Skip a block whose `type` you don't know, so servers can add types. At most 200 blocks, and `stats` holds 1 to 3 items.
- All text is plain: no Markdown, HTML or links. Display values (`value` in `stats` and `list`, `detail`) are strings the server has already formatted. `progress` and `chart` values are JSON numbers.
- A `list` item or button with an `action_id` runs that action when tapped. A `form` sends its fields' values as strings, as typed: `money` as a decimal string, `date` as `YYYY-MM-DD`, `toggle` as `"true"` or `"false"`, and `choice` as one of `choices`. The server checks them. A bad or missing value is `422`, and the error names the field: `{"error": {"code": "invalid_request", "message": "Enter an amount", "field": "amount"}}`.
- An action only changes the app's own data and returns the new view. Anything that reaches outside the app (spending, sending, booking) comes back as `ActionResult.proposal` and waits for your approval as usual. An app never does it directly. `destructive` buttons are confirmed in the app first.
- An unknown app or action is `404`. If an app fails to run, the server returns its last good view with `problem` set, not an error.
- `refresh` runs the app again (pull to refresh). Apps also refresh on their own when the data they read changes.
- Apps are made, changed and removed in chat ("add a groceries line"). Making or changing an app's code waits for your approval in chat, like a command. Using the app doesn't. `DELETE` removes it from the app's own menu.
- **June builds apps on her own, too.** When she sees a use for one (you connected your cards, so a budget; you keep asking about the same numbers), she makes it and offers it. A `suggested` app has `why` (one line) and `proposal_id`, a proposal (`kind` `other`, "Keep the Budget app?") that keeps it when approved. A Today card shows the offer, with a `link` action to `june://apps/<app id>` and an `approve` action. Denying the proposal removes the app. Until you keep it, a suggested app runs only to show you its view: its actions are `409`, it doesn't refresh on its own, and the Apps list shows it apart from your apps. Changes June wants to make to an app you kept come the same way, as a proposal on that app ("Add a groceries line?").
- **Privacy.** An app runs in June's sandbox on the home server with no network. It reads only the data you allowed when it was made (Money, say). What it shows never goes to a cloud agent: a cloud model can write an app's code, but it doesn't see the app's data, and `never_send` still wins.

## Notifications (new in 0.9)

June reaches you when the app is closed: things that need you, reminders you set, and what she did for you.

| Method | Path | Body | Returns |
|---|---|---|---|
| PUT | `/devices/push` | `{ "token": "<APNs device token, hex>", "environment": "development|production" }` | `204` |
| DELETE | `/devices/push` | | `204` |
| GET | `/notifications` | | `NotificationSettings` |
| PATCH | `/notifications` | any fields of `NotificationSettings` | `NotificationSettings` |

```jsonc
NotificationSettings { "on": true,
                       "kinds": { "needs_you": true, "reminders": true, "done": true, "suggestions": true, "recap": true },
                       "quiet": { "from": "22:00", "to": "07:00" }? }
```

- The token belongs to the paired device that sends it (its bearer token). Sending it again replaces it. Unpairing the device drops it.
- What each kind covers: `needs_you` is a proposal waiting for you, or June asking for help (the browser, a sign-in). `reminders` are the ones you asked for. `done` means something you started or approved has finished, or failed. `suggestions` are June's offers (an app, a connector). `recap` is the evening summary of What June Did.
- During `quiet` hours only `reminders` come through, and `needs_you` waits until the hours end, unless it expires sooner. Times are local wall-clock `HH:MM`.
- **What's in a notification.** The title and one line, as on the Today card. Nothing from a `never_send` source, a space whose `cloud` is not `allowed`, or Money goes in a notification. Those say only "June has something for you". Pushes go through Apple, so they carry nothing that must stay home.
- The payload's `june` object tells the app what to open: `{ "card_id"?, "proposal_id"?, "revision"?, "link": "june://…" }`. A proposal can be approved or denied from the notification (`POST /proposals/{id}` with its `revision`, as usual). Anything with a `cost` opens the app instead, for Face ID.
- The server sends at most one notification per card. A card that changes doesn't notify again, except when it starts needing you.

## What June did (new in 0.9)

Everything June does that changes something, on her own or after you approved it, newest first, with Undo where it can be undone.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/activity` | `?before=<id>&limit=50` | `{ "items": [Activity], "more": true? }` |
| POST | `/activity/{id}/undo` | `{}` | `Activity` |

```jsonc
Activity { "id": "atv_…", "at", "kind": "made|changed|removed|sent|filed|scheduled|connected|remembered|ran|bought|other",
           "title": "Made the Budget app", "detail": "Spending by category, from your cards"?, "why": "You connected your cards"?,
           "on_her_own": true, "link": "june://apps/app_…"?,
           "undo": { "label": "Remove", "until": "…"? }?, "undone_at": "…"? }
```

- Only changes are listed: what June made, changed, removed, sent, filed, scheduled, connected, remembered, ran or bought. Reads are not. `on_her_own` is `false` for what she did after you asked or approved.
- `undo` is there while the change can still be undone, until `until` if it has one. `POST …/undo` undoes it and returns the item with `undone_at`. It's `409` once it can't be undone (it was sent, or `until` passed), and the same item again is a no-op.
- What Undo does depends on the kind: it removes what was made, puts back what was changed or removed, forgets what was remembered, cancels what was scheduled, and disconnects what was connected. Things sent or bought have no `undo`.
- **The recap.** Each evening, if June did anything on her own that day, a Today card sums it up ("Today I filed 12 emails and made a budget app"), with a `link` action to `june://activity`, and a `recap` notification.
- Items keep for 90 days. What an item says follows the same privacy rules as cards.

## On the phone (new in 0.9)

Some things only the phone can do, like adding to your Reminders app. The server asks, and the app does them.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/phone/tasks` | | `[PhoneTask]`, oldest first, waiting for this device |
| POST | `/phone/tasks/{id}` | `{ "status": "done|failed", "external_id"?, "error"? }` | `204` |

```jsonc
PhoneTask { "id": "ptk_…", "kind": "reminder_add|reminder_done|reminder_remove", "created_at",
            "reminder": { "title": "Buy milk", "list": "Groceries"?, "due": "2026-12-03" or "2026-12-03T09:00:00-05:00"?,
                          "notes"?, "priority": "none|low|medium|high"?, "external_id"? } }
```

- Only a device with the `reminders` source on gets these, after you've given it access to Reminders.
- The app picks tasks up when it opens, in a background refresh, and when a silent push arrives with `"june": { "tasks": true }`. It does each one with the phone's Reminders and reports back with `POST`, with `external_id` (the reminder's identifier) for `reminder_add`. Reporting the same task twice is a no-op.
- `list` is a Reminders list by name. Without it, the default list is used. A list that doesn't exist is created.
- `reminder_done` needs a reminder's `external_id`: one June added, or one of yours that came in through `/ingest`. `reminder_remove` works only on reminders June added. June never completes or removes your own reminders on her own, only when you ask (in chat, or with Done).
- **Done, in June.** Reminders that are due or overdue show on Today as `reminder` cards, with the reminder in `sources` (`kind` `task`, `id` its `external_id`) and a `server` action "Done". Tapping Done marks it done in your Reminders app: the server answers with the card gone from Today and queues `reminder_done`, which the app does at once since it's open. The app can also show your Reminders lists itself (it reads them on the phone) with a checkbox per reminder. Ticking one there completes it on the phone directly and sends the change with `/ingest`, so no phone task is needed.
- A task nobody picks up in 7 days fails. Its activity item (What June Did) says so.
- Each add is in What June Did, with Undo (it removes the reminder). After June has read something from outside in a chat (mail, a page), adding to Reminders becomes a proposal (`kind` `reminder`) first.

## Call (phase 3, new in 0.4)

`GET /call` upgrades to a WebSocket. Send the same `Authorization` header with the handshake; without a known token the server refuses before the upgrade.

Speech stays on the phone: it turns what you say into text and speaks June's answers. Only text travels, as JSON text frames. There are no audio frames either way.

- Up:
  - `{"type":"say","id":"t1","text":"what's on today"}`: something you said, once the phone's speech recognition has finished it. `id` is the phone's, unique within the call. June answers it.
  - `{"type":"interrupt"}`: you started talking while June was answering. The server stops the answer it's writing.
  - `{"type":"image","id":"img_…"}`: after uploading a photo you take during the call. June answers about it, and may show it back in a `card`.
- Down:
  - `{"type":"state","state":"listening|thinking|speaking"}`: `thinking` when a `say` arrives, `speaking` with the first `words`, `listening` after `said`.
  - `{"type":"words","turn":"t1","text":"it's at "}`: June's answer in pieces, as the model writes it, so the phone can start speaking at the first sentence.
  - `{"type":"said","turn":"t1","text":"…","interrupted":false}`: the answer is complete, or stopped by an `interrupt` (`interrupted: true`). `text` is what June said; the phone shows it as the caption and stops speaking anything after it.
  - `{"type":"card","card":Card}` and `{"type":"error","code","message"}` (for example `unavailable` when there's no model).
- A new `say` while June is answering stops that answer first, as if `interrupt` had come.
- Calls use the fast local model. What's said in a call is kept in the chat history, your turns and June's, so June remembers it.

## Browser (new in 0.5)

June has its own web browser on the home server. You can watch it and take it over at any time.

| Method | Path | Returns |
|---|---|---|
| GET | `/browser` | `{ "state": "idle|working|needs_you|yours", "url"?, "title"?, "note"? }` |
| GET | `/browser/live` | WebSocket (below) |

- `working`: June is using it. `needs_you`: June stopped and needs you to do something (a captcha, a one-time code, a check it can't do); `note` says what, in a few words. `yours`: you have it, and June waits until you hand it back.
- `/browser/live` upgrades to a WebSocket. Send the same `Authorization` header with the handshake. If the device is forgotten while connected, the server closes the socket with code 1008.
  - Down: `{"type":"frame","image":"<base64 JPEG>","width":1280,"height":800}` whenever the page changes, at most about ten a second; `{"type":"page","url","title"}`; `{"type":"state","state","note"?}`.
  - Up: `{"type":"tap","x","y"}` and `{"type":"scroll","x","y","dx","dy"}` in frame pixels; `{"type":"text","text"}` types at the focus; `{"type":"key","key":"Enter|Tab|Backspace|Escape|ArrowUp|ArrowDown|ArrowLeft|ArrowRight"}`; `{"type":"go","url"}`; `{"type":"back"}`; `{"type":"hand_back"}`.
  - Any input from you makes the state `yours`: June stops using the browser until `hand_back`, or until two minutes pass with no input from you.
- When June needs you, the browser's state is `needs_you`, and a Today card (with a `link` action to `june://browser`) and a chat message say so.
- Sign-ins use your password manager. Each one is a proposal (`kind: other`, "Sign in to example.com", with the account name, never the password) and happens only when you approve it. The password goes from the password manager into the page; June's model never sees it.

## Changes

### 0.9

- **New: Apps.** Small apps June makes in chat, or on her own and offers to you (`status` `suggested`, kept by approving its proposal), like a budget: `GET /apps`, `GET /apps/{id}`, `POST /apps/{id}/refresh`, `POST /apps/{id}/actions/{action_id}` and `DELETE /apps/{id}`. The phone draws each app from a fixed set of blocks. `june://apps` and `june://apps/<app id>` open them.
- **New: connectors and suggestions.** Apps and services June uses as you through their own MCP server and sign-in (`Source.kind` `connector`, ids `con_…`, `GET /setup/connectors`). June suggests the ones she sees a use for (`suggested`, `why`), in Setup and on Today, and `june://connect/<source id>` opens the sign-in.
- **New: notifications.** `PUT /devices/push` registers the phone for push, and `GET`/`PATCH /notifications` holds what June may notify about and quiet hours. Nothing that must stay home goes in a push.
- **New: What June Did.** `GET /activity` lists every change June made, on her own or after you approved, with `POST /activity/{id}/undo` where it can be undone, and an evening recap card. `june://activity` opens it.
- **New: on the phone.** `GET /phone/tasks` and `POST /phone/tasks/{id}`: the server asks the phone to add to your Reminders app (and to complete reminders, or remove what June added), and the app reports back. Due reminders show on Today with Done, and the app's Reminders list ticks them off.

### 0.8

- **New:** the writing style profile in Learned and the two-way style check in Setup; optional draft style notes and nightly draft-edit scores. Draft sending still requires approval.

### 0.7

- **New: June on Claude.** A server can run on Claude through the API instead of a model at home. `GET /status` says which with `brain` (`where`, `model`).
- **Changed:** chat without an `agent` uses the server's brain. On a server with a model at home nothing changes. On a Claude server, `cloud` is always `allowed` (`PATCH /privacy` to `never` is `409`), and `never_send` and spaces still apply.
- Apps that ignore `brain` keep working. They should show that a Claude server's messages run in the cloud: `where` already says so.

### 0.6

- **New: meetings from a notes service.** A notes service you already use is a source (`Source.kind` `meetings`, ids `svc_…`), connected by its own sign-in. Its meetings come in with `Meeting.service`, prep, and your own action items in `notes.owed`, shown on Today as `promise` cards that link to `june://meetings/<id>`. June's recorder stays off for them.
- **New: spaces.** `Privacy.spaces` with a `work` space (`Source.space`, `Meeting.space`): its own `cloud` (default `never`) and `keep_action_items` (default `false`), set with `PATCH /settings/privacy`. No new endpoints; every new field is optional, so apps that ignore them keep working.

### 0.5

- **New: Browser.** `GET /browser` and the `/browser/live` WebSocket: watch June's browser, and take it over with taps, scrolls, typing and keys, then hand it back. `june://browser` opens it in the app. Nothing else changes.

### 0.4

- **Changed: Call.** Speech moved to the phone. The call WebSocket carries text only: up `say`, `interrupt` and `image`; down `state`, `words`, `said`, `card` and `error`. The audio frames, `mute` and `caption` are gone. Call was marked "shape may change" and no server had built it, so no shipped app breaks.

### 0.3.3

- **New error code:** `unavailable` (503): a machine June needs doesn't answer. The chat stream sends it as `error {"code": "unavailable", "message"}` when the local model can't be reached, and the message isn't answered. Apps that show `message` for unknown codes need no change.

### 0.3.2

- **New:** the pairing link, a `june://pair` app link and a `<base>/pair` web page that hand the phone the server's address and the pairing code in one step. The API itself doesn't change.

### 0.3.1

- **New, optional:** `Night.voice`, how often June sounded like a bot that day and on the test set. Nothing changes for apps that ignore it.

### 0.3

- **New:** Setup (sources, phone ingest, questions, profile review), Actions (proposals you approve), Live cards (`view`, `/today/stream`, card actions), Drafts, Privacy and automatic model choice (`agent: auto`, consent), Meetings, and a read-only Money view.
- **Changed, compatible:** new action kinds `approve` and `server`; `Card.view` and `proposal_id`; `Message.where`, `sources`, `proposals`; `SourceRef` kinds `web` and `meeting` with `url`; `Night.signals`; chat `agent` takes `auto`. Leaving `agent` out still means `local`, so 0.2 apps keep working. Every new field is optional, and apps ignore unknown kinds.
- **Safety:** proposals are decided once, edits go through `PATCH /proposals/{id}` and the decision names the `revision` it saw, so the cost you confirmed is the cost charged. The server refuses to approve a `cost` unless the request came over Tailscale or `https` (`403 forbidden`), and a spending cap can be set in its config. `cloud` defaults to `ask`; `never_send` has fixed categories (the source ids and `money`).
- **Defined:** how the app learns an outcome (`proposal` event on `/today/stream`), what a consent "no" and `remember` do, remembered consents (`Privacy.remembered`, `DELETE /consents/{id}`), the `/today/stream` first state, the source ids and where each lives, `409` on connecting a source the config turned off, ingest `refused`, `deleted` and optional `at`, forgetting as a `phase`, draft edits expiring a pending send, recording upload limits and audio deletion, `ProfileItem.page_id`, id prefixes, time and date formats, and `Transaction.amount` sign.
- **Renamed (not yet shipped):** `where` for a place is now `location` (`Meeting`, `ticket` view). `where` stays for local or cloud and for where a source lives.
- **Shape may change:** Actions, Meetings and Money, like Call, until the server has built them.


### 0.2

- **New:** `DELETE /pair` revokes the calling device's token. "Forget this phone" uses it.
- **New: images throughout.** `POST /uploads` and `GET /uploads/{id}`, an `ImageRef` type, and image fields on cards, chat messages (sent and received), day pages, wiki pages and facts, map items, Desk tasks, and an `image` message during calls. Every new field is optional, so 0.1 responses stay valid.
- **Defined:** what an action's `target` means for each `kind`. `open` is a wiki page id; screens in the app are `link` actions with `june://` URLs.
- **Written down (no behavior change):** the conventions both sides already follow: optional fields left out, time format, status and error codes, keep-alive comments, `weekday`, `replaced_by`, `model` on your own messages, the chat `done` event, agent ids, `/map` items, task event replay, WebSocket auth, `status.version`, and the wrong-code limit for pairing.

### 0.1

- First version.

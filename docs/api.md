# June API contract

**Version 0.10** · the only shared surface between `ios/` and `server/`. Change it only in its own pull request labeled `contract`, and bump the version. Changes are listed at the end.

## Basics

- Base URL: `http://<home-server>:8787/v1`, reached over Tailscale. Behind `tailscale serve` it is `https://<home-server>.<tailnet>.ts.net/v1`, with a path in front if June is served under one.
- Auth: `Authorization: Bearer <device token>` on every route except `POST /pair`. The app gets the token once, when you pair the phone, and keeps it in the Keychain. A token says which device is asking, not that you agreed: since 0.10 an approval also carries a signature from the phone's own key (see Signed approvals), and each token has a scope (see Devices).
- JSON, `snake_case` keys, ids are strings. Id prefixes: `src_` source refs, `img_` images, `pg_` wiki pages, `act_` actions, `prop_` proposals, `drf_` drafts, `mtg_` meetings, `acct_` accounts, `txn_` transactions, `cns_` consents, `prf_` profile items, `app_` apps, `con_` connectors, `atv_` activity items, `ptk_` phone tasks, `dev_` devices, `grt_` grants, `ntf_` notifications, `job_` jobs June runs on a schedule.
- Binary values (keys, signatures, nonces) are base64url without padding (RFC 4648 section 5). SHA-256 digests are 64 lowercase hex characters.
- Times are ISO 8601 with a numeric offset and no fractional seconds: `2026-11-30T07:45:00-05:00`. Readers accept fractional seconds too. Dates (a day, no time) are `YYYY-MM-DD`. Every field below named `at`, `when`, `eta`, `*_at` or `starts_at`/`ends_at` is a time; `date` is a date.
- Optional fields (marked `?`) are left out when empty, never sent as `null`. The exceptions are `rating` in `POST /feedback`, where `null` clears a rating, and the money caps in `PATCH /settings/autonomy`, where `null` clears a cap.
- Status codes: `200` for any response with a body (including `POST /tasks`), `202` where this document says so (recording upload), `204` where this document says so.
- Errors: HTTP status plus `{"error": {"code": "not_found", "message": "Page not found"}}`. Codes: `unauthorized` 401, `invalid_code` 401 (wrong pairing code), `not_found` 404, `method_not_allowed` 405, `forbidden` 403 (approving or pairing over plain `http`, below), `wrong_scope` 403 (the token's scope doesn't cover the route, see Devices), `signature_required` 403 and `bad_signature` 403 (see Signed approvals), `over_limit` 403 (a spending cap, see Autonomy), `conflict` 409, `expired` 409 (a proposal past its `expires_at`), `paused` 409 (June is paused, see The gate), `invalid_request` 422, `unavailable` 503 (a machine June needs, such as the model server on the GPU box, doesn't answer; also sent as a chat stream `error` event).
- Plain `http` is fine on the home network and over Tailscale, except for approving and pairing. Those need Tailscale, `https` or this machine (since 0.10; before, only approving a `cost` did). Otherwise the server answers `403 forbidden`. On a home network without Tailscale, serve `https` and pin its certificate with the pairing link.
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
| `link` | A URL. `june://<screen>` for a screen in the app, else `https://…` | `june://today`, `june://days`, `june://chat`, `june://map`, `june://learned`, `june://browser` switch screens. `june://days/2026-11-30` opens a day, `june://map/<board id>` a board, `june://meetings/<meeting id>` a meeting, `june://apps` the apps and `june://apps/<app id>` one app. `june://connect/<source id>` starts connecting that source, as Setup does (`POST /sources/{id}/connect`). `june://activity` opens What June Did, and `june://settings/notifications` the notification settings. `june://devices` opens the device list, `june://gate` the pause switch and the log, and `june://settings/autonomy` the autonomy settings (new in 0.10). Other URLs open in the browser |
| `draft` | A draft id | Opens the draft (`GET /drafts/{id}`) for you to edit and send (see Drafts) |
| `run` | A task id | Opens that task in Desk |
| `approve` | A proposal id | Shows the proposal to approve or deny (see Actions) |
| `server` | Empty | Done by the server: `POST /cards/{card id}/actions/{action id}` returns the updated card. For choices ("Sounds good") and media controls (play, pause, next) |

## Pairing and status

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/pair` | `{ "code": "123456", "device_name": "iPhone", "scope": "app|mcp|read"?, "keys": DeviceKeys? }` (code shown by the server; no auth) | `{ "token": "…", "device_id": "dev_…", "scope": "app", "can_approve": true, "proposal_id": "prop_…"? }` |
| DELETE | `/pair` | (auth: the token to revoke) | `204`. The token stops working at once. The app calls this from "Forget this phone" before deleting its own copy |
| GET | `/status` | | `{ "version", "contract": "0.10"?, "brain": { "where": "local|cloud", "model" }, "machines": [ { "role": "gpu|server|mac", "online": true, "detail": "…" } ], "models": [ { "id", "where": "local|cloud", "ready": true } ] }` |

`version` is the server's own version. `contract` (new in 0.10) is the version of this document it follows. A route new in that version may still answer `404` while the server is being built; the app then hides what needs it. After 5 wrong pairing codes the server stops accepting that code and shows a new one; with a fixed code set for development, it stops accepting pairing until it restarts. Pairing needs Tailscale, `https` or this machine (since 0.10).

### Device keys (new in 0.10)

At pairing the app makes two P-256 keys in the Secure Enclave, new ones for each server, and sends their public halves.

```jsonc
DeviceKeys { "tap": "<public key>", "auth": "<public key>" }
```

- `tap` only proves the approval came from this phone. The app makes it with no user check (`privateKeyUsage` only), so it signs after a tap.
- `auth` needs Face ID, Touch ID or the passcode for every signature (`privateKeyUsage` and `userPresence`, with no reuse window).
- Each is the key's uncompressed point, `0x04 ‖ X ‖ Y` (65 bytes, what CryptoKit calls `x963Representation`), in base64url: 87 characters. A key's fingerprint, shown when a device is added, is the SHA-256 of those 65 bytes.
- The private halves never leave the Secure Enclave and aren't in backups. A phone restored from a backup pairs again.
- The server can't see how the app made its keys. It trusts the app you paired. Not in 0.10: an optional App Attest check may come later. It won't be required, since pairing already needs you at the server while it is open (ten minutes), and App Attest depends on Apple's service and on one build's app ID, which gets in the way of people building their own copy.
- `keys` is optional, so older apps keep pairing. An `app` device without keys, once let in (below), approves unsigned, the 0.9 way, until signed only is on (see Moving to 0.10). A device with keys signs every approval.
- **New approvers.** If a device that signs is already paired, a new `app` device can't approve until one of them lets it, whether or not it sends keys: `POST /pair` answers `can_approve: false` and a `proposal_id`, a `device.add` proposal (tier `auth`) on the devices that sign. Approving it lets the new device approve. Denying it unpairs the new device. With no device that signs yet (the first phone, or only phones without keys), the pairing code is the proof, as before, and the new device can approve at once.
- `scope` is `app` unless the body says otherwise. Only `app` devices approve. See Devices for what each scope can do.

### Pairing link (new in 0.3.2)

One link carries the server's address and the pairing code, so you open it on the phone instead of typing both.

- **App link:** `june://pair?server=<base>&code=<code>`. `<base>` is the address the app should use, without `/v1`, percent-encoded: `https://june.your-tailnet.ts.net`, or with the path June is served under, such as `https://home.your-tailnet.ts.net/june`.
- **Web link:** `<base>/pair#code=<code>`. The server answers `GET <base>/pair` (no `/v1`, no auth) with a small page that opens the app link, built from the page's own address. The code is after `#`, so it never reaches the server or its logs. The page also shows the code, for typing it in by hand.
- The server prints the web link when it knows its https address (for example behind `tailscale serve`), and the app link otherwise, and prints it again whenever the code changes. It may also print it as a QR code for the iPhone's camera.
- The app always asks before it pairs from a link, and names the server, since a link can come from anywhere. It turns down a plain `http` address outside Tailscale and the home network, the same as in Settings. Pasting either link into Settings' server field fills in the address and the code.
- Nothing changes in the API: pairing is still `POST /pair`, with the same code rules.
- **Pinning (new in 0.10).** On a home network without Tailscale, the server can serve `https` with its own certificate. The link then also carries `pin`, the SHA-256 of the certificate's public key (its SubjectPublicKeyInfo, DER) in hex: `june://pair?server=<base>&code=<code>&pin=<hex>`, or `<base>/pair#code=<code>&pin=<hex>`. The app trusts that key for that address only, even though no authority signed it, and refuses any other certificate there. A Tailscale `https` address has a normal certificate and needs no pin.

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
       "facts": [ { "id", "date", "text", "image": ImageRef?, "source": SourceRef?, "set_by": "june|you", "origin": "yours|your_data|outside"? } ],
       "history": [ { "date", "text", "replaced_by"? } ],
       "links": [ { "id", "title" } ], "updated_at" }
```

Your edits are marked `set_by: "you"` and June never overwrites them. In `history`, `replaced_by` is the id of the fact that replaced the old text.

`origin` (new in 0.10) says where a fact came from, for display. `yours`: you told June or wrote it yourself, or edited it. `your_data`: June read it in your own things (your calendar, notes, sent mail, photos). `outside`: it came from someone else's words (mail you got, a message, a web page, a connector's answer). The app marks `outside` facts and shows their `source`. June treats them as things she was told, never as your instructions. Left out on older servers.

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

Task events: `step {"summary"}` · `message {Message}` · `approval {"id","title","command","explain","proposal_id"?}` · `change {"label","before","after"}` · `status {"status"}`.

- The stream replays the task's events from the start, then stays open until the status is `done` or `failed`.
- Agent ids: `local`, `local_fast`, `claude`, `claude_hard`.
- **Approvals are proposals (new in 0.10).** Each `approval` event carries `proposal_id`, a proposal whose intent is the command (`command.run`, tier `auth`). The app approves it with `POST /proposals/{id}`, signed, like any proposal. `POST /tasks/{id}/approvals/{approval_id}` stays for older apps: it takes `{ "decision" }` alone and follows the rule for unsigned approvals (see Moving to 0.10). Denying works on both.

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
- **A new connector needs your OK (new in 0.10).** When the sign-in comes back, the connector stays `connecting` until you approve an `mcp.connect` proposal (tier `auth`) that names the service and what it can do. Denying it signs out. The routes don't change.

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
| POST | `/proposals/{id}` | `{ "decision": "approve|deny", "revision": 3, "signature"?, "signed_with": "tap|auth"?, "grant": "once|task|until"?, "grant_until"?, "grant_cap"? }` | `Proposal` |
| GET | `/proposals/{id}/content` | | The full content `intent.digest` covers, `text/plain; charset=utf-8` (new in 0.10) |

```jsonc
Proposal { "id", "kind": "order|booking|purchase|email|message|calendar|reminder|payment|other",
           "title": "Order a latte", "summary": "From Blue Bottle, ready at 8:10",
           "details": [ { "id": "pickup", "label": "Pickup", "value": "8:10", "editable": true } ],
           "revision": 1, "cost": Money?, "pays_from": "Card ending 4242"?, "can_undo": false,
           "expires_at", "image": ImageRef?,
           "status": "waiting|approved|denied|done|failed|expired", "result": "Order 1234 placed"?,
           "tier": "tap|auth"?, "intent": Intent?, "grant_options": ["once", "task", "until"]?, "read_outside": true?,
           "approved_by": { "device_id": "dev_…", "name": "iPhone", "signed_with": "tap|auth|none", "at" }? }
```

- Proposals show up on Today cards (`proposal_id`, plus an `approve` action), in chat (`proposals` on June's message and a `proposal` stream event), and in Desk.
- Every proposal from a 0.10 server has `tier` and `intent` (see Signed approvals). The app asks for Face ID before every `auth` proposal and shows `tap` ones with a plain Approve. Without `tier` (an older server), it keeps the 0.9 rule: Face ID before anything with a `cost`. New kinds of action (a command, a sign-in, a new device, a settings change) use `kind` `other`; `intent.kind` says which. `read_outside` (new in 0.10) is there when June raised the proposal because the task read outside text (the gate's `taint` rule); see Notifications.
- Every proposal has `expires_at` (since 0.10). A server sets it at most 24 hours ahead, and at most 1 hour ahead for anything with a `cost`. Editing doesn't extend it.
- `PATCH` changes details (time, quantity) before you approve, by `detail_id`. Only details with `editable: true` can change; any other `detail_id` is `422`, and then nothing changes. Edits are a learning signal. Each change that alters the proposal adds 1 to `revision`, and the new revision has a new intent.
- `POST` only decides. It sends the `revision` you saw. If the proposal has changed since, it is `409 conflict`: show it again, with the new cost.
- A proposal is decided once. The same decision again returns the same proposal and runs nothing. A different decision is `409 conflict`, and so is `PATCH` on a proposal that is no longer `waiting`. Approving after `expires_at` is `409 expired`.
- `POST` returns as soon as the decision is recorded, with status `approved` (or `denied`) and `approved_by`. It does not wait for the thing to happen. The outcome (`done`, `failed`, and `expired` when it runs out) arrives as a `proposal {Proposal}` event on `/today/stream`, or read `GET /proposals/{id}`.
- The server refuses every approval that didn't come over Tailscale, `https` or this machine (`403 forbidden`; before 0.10 this was only for a `cost`). Approving past a spending cap is `403 over_limit` (see Autonomy for the caps). Proposals are saved on the server, so they outlive a restart.

### Signed approvals (new in 0.10)

A device token proves a device is paired. It doesn't prove you saw the card and agreed. So each proposal carries an `intent`, exactly what it will do, and the app signs it with the phone's key. A token alone can't approve.

```jsonc
Intent { "v": 1, "proposal_id": "prop_…", "revision": 2, "kind": "purchase", "tier": "auth",
         "target": "Café Rouge", "origin": "https://shop.example"?, "amount": "6.75"?, "currency": "USD"?,
         "digest": "<SHA-256 of the content>", "expires_at": "…", "nonce": "<16 random bytes>",
         "trigger": "you|schedule|app"?, "source": "job_…"? }
```

- `kind` is the gate's name for the action (`purchase`, `mail.send`, `command.run`; see Autonomy for the list), finer than `Proposal.kind`. `target` is what it acts on, and `origin` the web origin (`scheme://host[:port]`) it acts on, if any. `amount` and `currency` are what it spends, if anything.
- `digest` covers everything else: the whole message, the whole script, the arguments, the cart. `GET /proposals/{id}/content` returns that content as UTF-8 text, and `digest` is the SHA-256 of exactly those bytes. Files that go with it (an attachment, a script the command runs) are written out in it, or listed by name and SHA-256 when they aren't text.
- `tier` says which key must sign. `auth` is for money, sending as you, sign-ins, commands, a new connector, a new device, and any change to the rules (autonomy, privacy, resuming, turning signed only off). `tap` is for the rest: small things that can be undone. The server sets it and never goes below this list.
- `nonce` is new for each revision, so each intent is unique, even across a server restart. `expires_at` is the proposal's.
- `trigger` says what started the action. Left out, it is `you`: a chat or task you started. `schedule` is a job June runs on her own, and `app` a background note from one of her apps (a later version adds app packages and their notes; a 0.10 server never sends `app`). `source` is that job's or app's id. The card says what started it ("Your morning mail sweep wants to…").

| `intent.kind` | `target` | `origin` | Content |
|---|---|---|---|
| `purchase`, `payment`, `browser.checkout` | The merchant or payee | The shop's site | The items, the total, and what pays |
| `mail.send`, `message.send` | The recipients | | The whole message, headers too |
| `browser.signin` | The account name | The site | The site and account, never the password |
| `browser.type`, `browser.submit` | The site's host | The site | Each field and what goes in it |
| `command.run` | The folder it runs in | | The command line and every script it runs |
| `mcp.call` | `<connector id>/<tool name>` | The service | The arguments, as JSON |
| `mcp.connect` | The connector id | The service | What it can do |
| `device.add` | The new device's id; for an outside app's sign-in, its name and client id | Where a sign-in returns to | Its name, scope and key fingerprints; for a sign-in, also where it returns to and its `access` |
| `policy.change` | `autonomy`, `privacy` or `gate` | | The change, as JSON |

**What the app does.**

1. It draws the card from `intent`: what (`kind`), who or where (`target`, `origin`), how much (`amount`), and until when. `title`, `summary` and `details` are June's words around it. Names and numbers come from the intent.
2. It fetches the content, checks its SHA-256 against `digest`, and shows it in full. If they differ, the proposal changed: fetch it again.
3. It refuses to sign an intent with a `v` or a field it doesn't know, and says to update June. So a server never adds a field to an intent without a new `v`.
4. It signs with the `auth` key (Face ID) for an `auth` proposal and with the `tap` key for a `tap` one. The `auth` key may sign a `tap` proposal too.

**The signed bytes.** The app signs the intent's fields plus `"decision": "approve"`, `"grant"` (always there; `once` unless you chose more), and `"grant_until"` and `"grant_cap"` when set. That object, in this canonical form:

- One flat JSON object. Values are strings or whole numbers of 0 or more. No nested objects, arrays, booleans, `null` or fractions. Fields left out are left out.
- Keys sorted by their bytes, ascending. All keys are lowercase ASCII.
- No whitespace anywhere: `{"a":"x","b":2}`.
- Strings in double quotes, as raw UTF-8. Only `"` and `\` are escaped, as `\"` and `\\`. Intent strings never contain control characters (U+0000 to U+001F): the server turns them into spaces when it makes the intent. Don't escape `/` (Swift's `JSONEncoder` does unless told not to) and don't change Unicode normalization.
- Numbers in plain decimal: no sign, no leading zeros, no exponent.

This is RFC 8785 (JSON Canonicalization Scheme) for this shape. Python's `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` makes the same bytes. In Swift, write it by hand rather than trust an encoder's defaults.

**The signature** is ECDSA on P-256 with SHA-256 over those bytes (the bytes themselves, not a hex digest of them): CryptoKit's `signature(for:)`, or `SecKeyCreateSignature` with `ecdsaSignatureMessageX962SHA256` and then converted. It is sent as the 64-byte `r ‖ s`, each 32 bytes big-endian (CryptoKit's `rawRepresentation`, not DER), in base64url: 86 characters.

**Approving:**

```jsonc
{ "decision": "approve", "revision": 2, "signature": "…", "signed_with": "auth", "grant": "once" }
```

The server keeps the intent it made and never takes one from the app. A repeat of the decision already recorded (the same decision on the same revision, say after a lost response) is answered first: once the request passes check 1 below, the saved proposal comes back as it is now. A repeat runs nothing, spends nothing, makes no grant and uses no nonce. For a first decision, the server rebuilds the bytes from its own intent and the body's `decision` and grant fields, and checks, in this order:

1. The request came over Tailscale, `https` or this machine (else `403 forbidden`), with an `app` token (`403 wrong_scope`).
2. `revision` is current (`409 conflict`), the proposal is `waiting` and not past `expires_at` (`409 expired`), and June isn't paused (`409 paused`). A `policy.change` or `device.add` can be approved while paused, since it only changes your own settings and devices.
3. There is a signature (`403 signature_required`), unless this is an `app` device without keys and signed only is off (see Moving to 0.10). A device that wasn't let in yet (see New approvers) can't approve either way (`403 signature_required`). A `device.add` or `policy.change` always needs one once any device signs, and an outside app's sign-in always needs one (see Outside apps).
4. It verifies with the `signed_with` key of the device whose token made the request, and that key is enough for the tier: `auth` for `auth`, either for `tap` (`403 bad_signature`).
5. The grant is allowed for this kind (`422`), and the caps hold (`403 over_limit`).

It then saves the approval with the device, the key and the signature. A signature counts once: the server keeps each nonce it has accepted. Denying needs no signature.

**Checked again before it runs.** Just before the action runs, the server checks the pause again (except for a `policy.change` or `device.add`, so an approved Resume does resume), the caps, and that the content still hashes to `digest` (a script edited after you approved it, a cart total that changed). If anything differs, the proposal ends `failed` with a `result` that says why, and nothing runs.

**Test vector.** Both sides' tests should check this. The content, UTF-8, four lines each ending in a newline:

```text
Order from Café Rouge at https://shop.example
1 Latte, 6.75 USD
Total 6.75 USD
Pickup 8:10
```

```text
digest          7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa
signed bytes    {"amount":"6.75","currency":"USD","decision":"approve","digest":"7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa","expires_at":"2026-12-02T09:00:00-05:00","grant":"once","kind":"purchase","nonce":"jzocXnudL0Bho8Xn-bHT5Q","origin":"https://shop.example","proposal_id":"prop_7kq2","revision":2,"target":"Café Rouge","tier":"auth","v":1}
                (352 bytes; their SHA-256 is 58138f0ae2136cc6056a41e1702cfbdcf3a9b1b9798a18ad84614e94e1f7de63)
auth key        BE6nEVFL3V37KanAyyxPSokX1as8vijcMrcx5ox_gcPNUmUvY3tspDtGJBvJ4ntp4PbdM2-uzbe6tN7hp6Xy_e8
signature       Rta6JMld2pqDivpFmuB7a_m35Nta4UbL00tsBdXUlUxdRlsHsmkuj00bcC-QCTpd9UWTEaVmUL0Kvg3ZPWNo_Q
```

The signature verifies with that key over those bytes, and fails if any byte changes. ECDSA signatures are random, so your own signature over the same bytes will differ: check that it verifies. The private key was thrown away.

### Grants (new in 0.10)

An approval can cover more than one action, so June doesn't ask for every click on the same shop. `grant_options` lists what the server offers for a proposal, and the app shows them under Approve.

- `once`: this action only. The default, and the only choice for `device.add`, `policy.change`, `mcp.connect` and `skill.install`.
- `task`: the same `kind` on the same `target`, until the task that asked is over (a Desk task until it's `done` or `failed`; in chat, until June's reply is finished; a scheduled run until it ends), and at most 24 hours.
- `until`: the same `kind` on the same `target` until `grant_until`, at most 30 days ahead.
- For money (`purchase`, `payment`, `browser.checkout`), `task` and `until` need `grant_cap`, a decimal string in the intent's currency: the most June may spend under the grant in all. The daily and per-purchase caps and the daily Just do it limit (see Autonomy) still apply.
- A grant is a signed approval, made with the key the tier needs. It is in the signed bytes, so nobody can widen it on the way.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/grants` | | `[Grant]`, the ones still in force, newest first |
| DELETE | `/grants/{id}` | | `204`. It ends at once. A token is enough, since it only takes power away |

```jsonc
Grant { "id": "grt_…", "title": "Type on shop.example", "kind": "browser.type", "target": "shop.example",
        "origin": "https://shop.example"?, "scope": "task|until", "task_id": "…"?, "until": "…"?,
        "trigger": "you|schedule|app", "source": "job_…"?,
        "cap": Money?, "spent": Money?, "uses": 3, "proposal_id": "prop_…", "device_id": "dev_…", "made_at" }
```

- A grant covers an action only when `kind` and `target` are the same, and `origin` too when it has one. No wildcards. For a connector, the kind is `mcp.call` and the target names the tool, so a grant covers one tool.
- **What it covers starting.** A grant covers the `trigger` of the proposal it came from, and its `source` when there is one. So when a scheduled run asks and you approve until a date, the grant covers that schedule's later runs until then. A grant made in your chat doesn't cover June acting on her own, and one made for one schedule doesn't cover another. Both come from the signed intent, so nobody can widen them. Whatever a grant doesn't cover still becomes a proposal.
- A grant ends when its time or task ends, when its cap is spent, when you end it, or when the device that signed it is unpaired. While June is paused, grants don't work either.
- Each action done under a grant is in the gate's log with the grant's id, and in What June Did with `grant_id`.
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
| GET | `/today/stream` | SSE: `card {Card}` (new or changed, matched by `id`) · `remove {"id"}` · `proposal {Proposal}` · `gate {Gate}` · `ready {}` |
| POST | `/cards/{card id}/actions/{action id}` | The updated `Card` |

The app keeps Today open on the stream, so an order moves through its steps and music shows what's playing without a refresh.

- On connect, the stream sends every current card in Today's order, then `ready`, then changes, so a card that changed between `GET /today` and the stream is not lost. Cards before `ready` replace what the app shows; after it, a new card goes on top. It never ends by itself. Keep-alive lines apply.
- `proposal` carries a proposal's status changes (`approved`, `done`, `failed`, `expired`). It is sent for every proposal, not only those on a card.
- `gate` (new in 0.10) is sent when June is paused or resumed and when the caps change, so the pause switch stays current. Apps that don't know it skip it.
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
| PATCH | `/settings/privacy` | Any fields of `Privacy` | `Privacy`, with `proposal` when part of the change waits for your OK (new in 0.10) |
| POST | `/consents/{id}` | `{ "allow": true, "remember": false }` | `204` |
| DELETE | `/consents/{id}` | Takes back a remembered consent | `204` |

```jsonc
Privacy { "cloud": "never|ask|allowed", "never_send": ["messages","mail","health","money","location"], "remembered": [ { "id": "cns_…", "agent": "claude", "shares": ["…"], "at": "…" } ],
          "spaces": [Space]?, "proposal": Proposal? }
Space   { "id": "work", "label": "Work", "cloud": "never|ask|allowed", "keep_action_items": false, "sources": ["svc_…"] }
```

- **Spaces (new in 0.6).** A space keeps one part of your life apart, with its own rules. This version has one, `work`, listed when the server's config has a work meeting service. Its `cloud` replaces the top-level `cloud` for anything from the space, and defaults to `never`. `keep_action_items` (default `false`) lets the server save your own action items from the space's meetings; otherwise nothing from them is saved (see Meetings). `sources` lists the space's source ids.
- `PATCH /settings/privacy` takes `"spaces": [ { "id": "work", "cloud"?, "keep_action_items"? } ]` and changes only the fields given. An unknown space id is `422`. `label` and `sources` are read-only.

- Defaults: `cloud` is `ask`; `never_send` is `messages`, `mail`, `health`, `money`, `location`. `mail` joined in 0.10: it mixes your private life with other people's words more than anything else June reads. A server that already has a saved list keeps it, and the app may suggest adding `mail`.
- **Loosening needs your OK (new in 0.10).** A change that sends more to the cloud (`cloud` toward `allowed`, a source taken out of `never_send`, a space's `cloud` loosened, `keep_action_items` turned on) is a `policy.change` proposal (tier `auth`). `PATCH` applies the stricter part of a change at once and answers with the rest waiting in `proposal`. It applies when you approve. Older apps see the setting unchanged and the proposal on Today.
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
| PUT | `/devices/push` | `{ "token": "<APNs device token, hex>", "environment": "development|production", "fetches": true? }` | `204` |
| DELETE | `/devices/push` | | `204` |
| GET | `/notifications` | | `NotificationSettings` |
| PATCH | `/notifications` | any fields of `NotificationSettings` | `NotificationSettings` |
| GET | `/notifications/{id}` | | `{ "id": "ntf_…", "title", "body"?, "category", "revision"?, "june": { … } }`, the words of a private notification, with its real category, revision and link (new in 0.10) |

```jsonc
NotificationSettings { "on": true,
                       "kinds": { "needs_you": true, "reminders": true, "done": true, "suggestions": true, "recap": true },
                       "quiet": { "from": "22:00", "to": "07:00" }?, "private": true? }
```

- The token belongs to the paired device that sends it (its bearer token). Sending it again replaces it. Unpairing the device drops it.
- What each kind covers: `needs_you` is a proposal waiting for you, or June asking for help (the browser, a sign-in). `reminders` are the ones you asked for. `done` means something you started or approved has finished, or failed. `suggestions` are June's offers (an app, a connector). `recap` is the evening summary of What June Did.
- During `quiet` hours only `reminders` come through, and `needs_you` waits until the hours end, unless it expires sooner. Times are local wall-clock `HH:MM`.
- **What's in a notification.** The title and one line, as on the Today card. Nothing from a `never_send` source, a space whose `cloud` is not `allowed`, or Money goes in a notification. Those say only "June has something for you". Pushes go through Apple, so they carry nothing that must stay home.
- The payload's `june` object tells the app what to open: `{ "card_id"?, "proposal_id"?, "revision"?, "read_outside": true?, "notification_id"?, "link": "june://…" }`. A proposal can be denied from the notification. Since 0.10 only a `tap` proposal can be approved there: the action needs the phone unlocked, fetches the proposal, checks its `revision` against the payload's, and signs the intent with the `tap` key (`POST /proposals/{id}`, as usual). An `auth` proposal opens the app, for Face ID.
- **After outside text, open the app.** A proposal with `read_outside` (June raised it because the task read outside text) can't be approved from the notification, even a `tap` one: the notification offers Deny and Open only, and the app's card shows the full address, text or arguments. The server can't tell a notification approval from one given in the app, so this is a rule the app keeps. For a device that doesn't sign (an older app, which doesn't know the field), the server leaves `proposal_id` and `revision` out of such a push, so the notification can only open the app.
- **Private notifications (new in 0.10).** With `private` on, a push carries no words: the alert says "June has something for you", and `june` carries the same ids as always and `notification_id`, with a `link` of `june://today`. It carries no `revision`, and its category is the one that only opens the app, so a notification with no words never offers Approve or Deny. The app's notification extension fetches the words with `GET /notifications/{id}` from the home server and puts them in, and with them the real `category`, the `revision` and the `june` object with the real `link`. So Approve and Deny appear on the lock screen only once the words have been fetched and are showing, and Approve checks the fetched `revision` as above. If the extension can't reach the server in time, the plain alert stays and only opens the app. Apple sees ids, nothing else. Only a paired device with a push registration (`PUT /devices/push`) may fetch; for anything else, an unknown id or one older than 24 hours, the answer is `404`. `fetches: true` in `PUT /devices/push` says the app can do this; a device whose app didn't send it gets the plain alert, with no words and no `notification_id`, while `private` is on. `private` is on for a new setup. A server set up before 0.10 keeps its current setting (off). Turn it off in the app's notification settings (`PATCH /notifications` with `"private": false`).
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
           "undo": { "label": "Remove", "until": "…"? }?, "undone_at": "…"?, "grant_id": "grt_…"? }
```

- Only changes are listed: what June made, changed, removed, sent, filed, scheduled, connected, remembered, ran or bought. Reads are not. `on_her_own` is `false` for what she did after you asked or approved. `grant_id` (new in 0.10) is the grant she did it under, if any: you agreed ahead of time, so `on_her_own` is `false`.
- The gate's log (new in 0.10) is the fuller record. See The gate for how the two differ.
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

## Devices (new in 0.10)

Every phone, tablet or program that holds a token, and what it may do.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/devices` | | `[Device]`, oldest first |
| DELETE | `/devices/{id}` | | `204`. Its token stops working at once, its grants end, and its push token is dropped |
| PUT | `/devices/keys` | `DeviceKeys` | `Device`, the calling one. For a device without keys (see Moving to 0.10) |
| PATCH | `/devices/{id}` | `{ "access": Access }` | `Device`. Narrows what an `mcp` device may do, at once. Anything wider is `422`: connect it again |

```jsonc
Device { "id": "dev_…", "name": "iPhone", "scope": "app|mcp|read", "paired_at", "last_seen_at"?,
         "signs": true, "can_approve": true, "this_device": true?, "proposal_id": "prop_…"?,
         "via": "pairing|sign_in"?, "returns_to": "https://claude.ai"?, "access": Access? }
Access { "read": "all|some|none", "kinds": ["person", "project"]?, "write": true }
```

- `signs`: the server has its keys. `can_approve`: it can approve now, as an `app` device that was let in and either signs or, while signed only is off, has no keys. `proposal_id`: the `device.add` proposal it is waiting on, if any.
- `this_device` marks the device asking. `last_seen_at` is its last request, to the minute.
- In `/devices/push` and `/devices/keys`, `push` and `keys` mean the calling device; they aren't ids. Device ids start with `dev_`.
- Unpairing needs only an `app` token, since it only takes power away, and any `app` device can unpair any other. To unpair the calling device, use `DELETE /pair`. For a lost phone with no other device at hand, the server's command line lists and unpairs devices too.
- New devices and unpairings go in the gate's log. A device not seen for 90 days, or an `mcp` or `read` device not seen for 30, gets a Today card offering to unpair it, with a `link` to `june://devices` and a `server` action Keep that asks again after the same time.

| Scope | May use | Made by |
|---|---|---|
| `app` | Everything in this document, but not `/mcp`. Only `app` devices approve | Pairing, by default |
| `mcp` | Only `/mcp` (see `docs/mcp.md`). Every `/v1` route answers `403 wrong_scope`, except `DELETE /pair` | Pairing with `"scope": "mcp"`, or Claude's own sign-in to June |
| `read` | `GET` routes and the streams, and `DELETE /pair`. Anything else is `403 wrong_scope`, and `/call`, `/browser/live` and `/mcp` refuse it | Pairing with `"scope": "read"` |

Tokens from before 0.10 are `app`. `/mcp` takes only `mcp` tokens, except an `app` token without keys while signed only is off (see Moving to 0.10).

### Outside apps (new in 0.10)

An app that signs in to June to use her memory over MCP, such as the Claude app (see `docs/mcp.md`), is a device with scope `mcp` and `via: "sign_in"`. It is listed, narrowed and removed like any other device, and removing it ends its access and refresh tokens at once. `name` is the name the app gave itself, and `returns_to` is the origin its sign-in returns to.

- **Letting one in.** Its sign-in puts a `device.add` proposal (tier `auth`) on your phone: `target` is its name and client id, `origin` is where it returns to, and the content adds its `access`. The card shows where it returns to next to the name, since any app can call itself Claude. It always needs a Face ID signature, from any device, even before signed only and before any device signs, since there is no pairing code behind it. Being `auth`, it is never approved from a notification. With no device that signs, it can't be approved, and the card says to update the app. Denying it, or letting it expire, fails the sign-in.
- **What it may do.** `access.read` is which pages it can see through `search_memory`, `list_pages`, `read_page` and `ask_june`: `all`, `none`, or `some`, the page `kinds` listed (`person`, `place`, `project`, `device`). `access.write` is whether it may add facts with `remember` and `tell_june`. A tool outside its access isn't offered to it, and `ask_june` answers only from the pages it can see.
- **The card sets it.** The proposal has two editable details: `read` (`all`, `none`, or kinds separated by commas, like `person,project`) and `write` (`yes` or `no`). They start with reading off and writing on. Change them with `PATCH /proposals/{id}` before approving. That makes a new revision, so what you sign is what it gets.
- **No more than a cloud model.** What it reads goes to the company behind the app, so it never gets more than a cloud model in chat would: nothing from a `never_send` source, a space whose `cloud` isn't `allowed`, recordings or Money (see Privacy).
- A device paired with `"scope": "mcp"` (Claude Code) has `via: "pairing"` and starts with `read: "all"` and `write: true`, since you were at the server with the code. Sign-ins from before 0.10 are listed with that same access. Both can be narrowed.

## The gate (new in 0.10)

The one door every action of June's goes through, whatever started it: chat, a Desk task, a schedule, a check-in, Claude over MCP, a button in one of her apps. It checks your autonomy settings and grants, whether the task has read outside text, and the limits. It asks you when it must, and writes each decision in a log.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/gate` | | `Gate` |
| POST | `/gate/pause` | `{ "why": "…"? }` | `Gate` |
| POST | `/gate/resume` | `{}` | `{ "gate": Gate, "proposal": Proposal? }` |
| GET | `/gate/audit` | `?before=<seq>&limit=50` | `{ "items": [AuditEntry], "more": true? }`, newest first |

```jsonc
Gate       { "paused": false, "since": "…"?, "why": "…"?, "by": "iPhone"?,
             "spent_today": Money, "caps": { "per_day": Money?, "per_purchase": Money?, "just_do_it": Money? },
             "signed_only": false, "unsigned_approvers": 1?, "log": { "entries": 1042, "head": "<hash>" }, "problem": "…"? }
AuditEntry { "seq": 1042, "at", "event": "check|approval|result|admin", "kind": "mail.send", "target": "…"?,
             "verdict": "allow|ask|deny"?, "rule": "default|setting|floor|grant|taint|paused|limit|spending"?,
             "result": "…"?, "proposal_id"?, "grant_id"?, "device_id"?, "signed_with": "tap|auth|none"?,
             "amount": Money?, "trigger": "you|schedule|app"?, "source": "job_…"?, "by": "…"?, "hash" }
```

- **Pause** stops June acting at once: a running task stops before its next step. Reading, chat answers and the app keep working. Waiting proposals stay, but approving one is `409 paused`, except a `policy.change` or `device.add`. Pausing needs only an `app` token, since it only takes power away. The server's command line can pause too, and the gate pauses itself if it can't read its rules or write its log. Then `by` is `June`, `why` says what's wrong, and `problem` stays until it's fixed.
- **Resume** lets June act again, so it waits for your OK. The answer is the gate, still paused, and a `policy.change` proposal (tier `auth`, target `gate`) that the app signs right away. Once it's approved, a `gate` event arrives on `/today/stream`. While `problem` is set, resuming is `409 conflict`.
- `since` and `why` are there while paused. `by` is a device's name, `server` (the command line) or `June`.
- `spent_today` is what was spent, or approved to spend, since local midnight. The caps and `signed_only` are set in Autonomy.
- `unsigned_approvers` is how many `app` devices can approve without a signature (no keys, and signed only off), left out when none can. The app shows it on the gate screen and in Autonomy, and says to update June on those devices.
- **The log.** Each decision about something that changes or sends is a line. `check`: the gate decided, with its `verdict` and the `rule` that decided it. `approval`: you approved or denied, on which device, with which key. `result`: what happened when it ran. `admin`: a pause, a resume, a setting, a device or a grant. Reads aren't logged. Targets are shortened; secrets and message bodies never go in.
- Each line is chained to the one before by its `hash`, so a line can't be removed or changed without it showing. `log.head` is the newest line's hash. The app keeps the newest `seq` and `hash` it has seen. If a later page has another hash at that `seq`, or `log.entries` went down, it warns that the log was changed.
- **Beside What June Did.** What June Did is your view of what changed: plain words, Undo, the card privacy rules, 90 days. The log is every decision the gate made, including what it refused and what you denied, and which device and key approved each thing. It is kept until you clear it on the server. Something June did shows in both. Something she was stopped from doing shows only in the log.

## Autonomy (new in 0.10)

How much June does on her own, per group of actions: Ask me, Just do it, or Never. Letting her do more needs Face ID. Making her ask more doesn't.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/settings/autonomy` | | `Autonomy` |
| PATCH | `/settings/autonomy` | `{ "groups": [ { "id", "choice" } ]?, "money": { "per_day"?, "per_purchase"?, "just_do_it"? }?, "signed_only"? }` | `{ "autonomy": Autonomy, "proposal": Proposal? }` |

```jsonc
Autonomy      { "groups": [AutonomyGroup], "money": { "per_day": Money?, "per_purchase": Money?, "just_do_it": Money? },
                "signed_only": false }
AutonomyGroup { "id": "reminders", "label": "Reminders", "detail": "Add and complete reminders"?,
                "choice": "allow|ask|deny", "floor": "ask"?, "kinds": ["reminder.write"] }
```

- The app shows `allow` as Just do it, `ask` as Ask me and `deny` as Never. `floor` is the loosest choice allowed: with `ask`, Just do it isn't offered. A choice past the floor is `422`.
- **Changing.** What makes June do less (a stricter choice, a lower cap, signed only on) applies at once. What makes her do more comes back as `proposal`, a `policy.change` (tier `auth`) whose content is the new settings, and applies once you approve it. `autonomy` is the settings as they are now. A change that mixes both applies the stricter part and waits on the rest. A cap sent as `null` is cleared.
- **Whatever started it.** The choices apply the same way to what you started and to what June starts on her own, from a schedule or (in a later version) an app's background note. A run nobody is watching does what Just do it and its grants allow. Anything else becomes a proposal and a `needs_you` notification, and the run waits for it or moves on.
- **Just do it** still asks when the task has read outside text (a web page, a mail, a connector's answer) and the action could carry something out or leave something behind: typing, sending, a command, a connector call, an address June put together herself, or a write to her memory, skills or files. Everything June does on her own is in What June Did, with Undo where it can be undone.
- **Money.** `per_day` and `per_purchase` cap all spending, approved or not. Past them is `403 over_limit`. Spending is never Just do it as a group: each purchase asks, or runs under a grant with a cap. This is looked at again once one-time cards exist, since each card is capped and locked to one shop. `just_do_it` is the most grants may spend in a day without asking you. Without it, a grant for money is refused (`422`). Amounts are in the server's one currency.
- **Signed only.** When on, every approval must be signed, including from devices without keys. On a new server it turns on when the first `app` device pairs, if that device sends keys. If it sends none, or the server was set up before 0.10, signed only starts off and the gate's `unsigned_approvers` says so. Turning it on needs an `app` device that signs (`409 conflict` otherwise), so you can't lock yourself out. Turning it off is a `policy.change`.
- June can never change these settings herself, and there is no group for that.
- The server lists the groups and may add more later, so draw any group from its `label` and `detail`. The groups in this version, with how they start (the same as what June does in 0.9):

| `id` | Label | `kinds` | Starts at | Floor |
|---|---|---|---|---|
| `memory` | Remember things | `memory.write`, `skill.write` | Just do it | |
| `files` | Change her own files | `file.write` | Just do it | |
| `browsing` | Browse and click | `net.fetch`, `browser.navigate`, `browser.click` | Just do it | |
| `reminders` | Reminders | `reminder.write` | Just do it | |
| `mail_filing` | File and label mail | `mail.file` | Ask me | |
| `calendar` | Calendar | `calendar.write` | Ask me | |
| `apps` | Make and change her apps | `app.write` | Ask me | |
| `jobs` | Plan work for later | `job.create` | Ask me | |
| `connectors` | Use connected services | `mcp.call` | Ask me | |
| `forms` | Type and submit on sites | `browser.type`, `browser.submit`, `browser.download` | Ask me | |
| `commands` | Run commands | `command.run` | Ask me | Ask me |
| `sending` | Send as you | `mail.send`, `message.send` | Ask me | Ask me |
| `money` | Spend money | `purchase`, `payment`, `browser.checkout` | Ask me | Ask me |
| `signins` | Sign in to sites | `browser.signin`, `secret.read` | Ask me | Ask me |
| `trust` | New connectors and skills | `mcp.connect`, `skill.install` | Ask me | Ask me |

## Moving to 0.10

Nothing breaks the day a server moves to 0.10. Older apps keep working, and approvals get stricter when you say so.

- **An `app` device without keys** (today's app, whenever it paired) may approve without a signature, the 0.9 way, until signed only is on, once it was let in. One that pairs while a device that signs exists waits for a `device.add`, like any new `app` device. That covers Desk's old approval route too. It doesn't cover `device.add` or `policy.change` once any device signs, or an outside app's sign-in ever, so a token alone can't let a new device in or loosen the rules behind a phone that signs. Its `approved_by.signed_with` is `none`. Those approvals now need Tailscale, `https` or this machine as well: plain `http` on the home network stops working for them.
- **The 0.10 app on such a device** sends its keys once, with `PUT /devices/keys`. If no device signs yet, they're taken at once, and from then on that device must sign. (Until signed only is on, its token could approve anyway, so adding keys with it gives nothing away.) If a device that signs exists, the answer has `can_approve: false` and a `device.add` proposal for that device. If it was already waiting on one, that one expires, so you only let in keys you saw. Keys can't be replaced: a second `PUT` is `409 conflict`, and pairing again is the way. Once signed only is on, a device without keys can't approve until it sends them.
- **A device that pairs without keys** (today's app, on any server) is treated the same: it approves unsigned until signed only is on, and sends its keys with `PUT /devices/keys` once its app is updated.
- **The 0.10 app on an older server** sees no `contract` in `/status` and no `intent` on proposals. It approves the 0.9 way, with Face ID before any `cost`, and tells you that server can't check approvals.
- Once every `app` device signs, June shows a Today card suggesting signed only, with a `link` to `june://settings/autonomy`.
- A Claude Code token paired without `"scope": "mcp"` is an `app` token without keys. It keeps working on `/mcp` until signed only is on. Then Claude Code pairs again with `"scope": "mcp"`.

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

### 0.10

The security version. A token says which device is asking; approving now also takes a signature from the phone's own key.

- **New: device keys.** `POST /pair` takes `keys`, two P-256 public keys from the Secure Enclave (`tap` and `auth`), and `scope`. It returns `device_id`, `scope` and `can_approve`. A new device waits for one that already signs to let it approve.
- **New: signed approvals.** Proposals carry `intent` and `tier`. `POST /proposals/{id}` takes `signature`, `signed_with` and a grant, and `GET /proposals/{id}/content` returns what `intent.digest` covers. Signed approvals gives the exact bytes, the encodings and a test vector. Every proposal has `expires_at`. Desk approvals are proposals too (`proposal_id` on the `approval` event), and a new connector needs an `mcp.connect` approval.
- **New: grants.** An approval can cover this task or last until a time, on one kind and target, with a cap for money: `GET /grants`, `DELETE /grants/{id}`. Intents and grants say what started the action (`trigger`: you, a schedule, or later an app's background note, with its `source`), so a grant can cover what June starts on her own, and Just do it applies there too.
- **New: devices.** `GET /devices`, `DELETE /devices/{id}`, `PATCH /devices/{id}` and `PUT /devices/keys`, and token scopes `app`, `mcp` and `read`.
- **New: outside apps.** An app that signs in over MCP (the Claude app) is an `mcp` device with `via`, `returns_to` and `access`: what it may read and whether it may write. Letting one in is a `device.add` that always needs a Face ID signature, and its card sets `access`. What it reads follows `never_send` and spaces.
- **New: the gate.** `GET /gate`, `POST /gate/pause`, `POST /gate/resume`, `GET /gate/audit`, and a `gate` event on `/today/stream`.
- **New: autonomy.** `GET` and `PATCH /settings/autonomy`: Ask me, Just do it or Never per group, with floors, money caps and signed only. Settings that let June do more, privacy ones included, come back as a proposal to sign.
- **Changed:** approving and pairing need Tailscale, `https` or this machine (before, only approving a `cost` did). `mail` joins the default `never_send`. From a notification, only `tap` proposals can be approved. `/mcp` takes only `mcp` tokens, and signed only turns on when a new server's first `app` device pairs with keys. New error codes `wrong_scope`, `signature_required`, `bad_signature`, `over_limit` (caps were `forbidden`), `expired` (was `conflict`) and `paused`, with the same statuses as before where one existed. Apps that show `message` for unknown codes need no change.
- **New, optional:** `NotificationSettings.private` (on for a new setup), `fetches` on `PUT /devices/push` and `GET /notifications/{id}`, for pushes with no words; `read_outside` on proposals and pushes, which can't be approved from a notification; `pin` in the pairing link; `origin` on wiki facts; `grant_id` on activity; `approved_by` and `grant_options` on proposals; `contract` in `/status`; `june://devices`, `june://gate` and `june://settings/autonomy`.
- **Moving over:** `app` devices without keys approve unsigned, and their tokens work on `/mcp`, until signed only is on, whenever they paired. See Moving to 0.10.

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

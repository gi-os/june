# June API contract

**Version 0.2** · the only shared surface between `ios/` and `server/`. Change it only in its own pull request labeled `contract`, and bump the version. Changes are listed at the end.

## Basics

- Base URL: `http://<home-server>:8787/v1`, reached over Tailscale.
- Auth: `Authorization: Bearer <device token>` on every route except `POST /pair`. The app gets the token once, when you pair the phone, and keeps it in the Keychain.
- JSON, `snake_case` keys, ids are strings.
- Times are ISO 8601 with a numeric offset and no fractional seconds: `2026-11-30T07:45:00-05:00`. Readers accept fractional seconds too.
- Optional fields (marked `?`) are left out when empty, never sent as `null`. The one exception is `rating` in `POST /feedback`, where `null` clears a rating.
- Status codes: `200` for any response with a body (including `POST /tasks`), `204` where this document says so.
- Errors: HTTP status plus `{"error": {"code": "not_found", "message": "Page not found"}}`. Codes: `unauthorized` 401, `invalid_code` 401 (wrong pairing code), `not_found` 404, `method_not_allowed` 405, `conflict` 409, `invalid_request` 422.
- Streams use Server-Sent Events (`text/event-stream`). Each event has an `event:` name and a one-line JSON `data:` line. Lines starting with `:` are keep-alive comments (about every 15 s) and are ignored.

## Shared types

```jsonc
SourceRef   { "kind": "mail|chat|calendar|note|photo|message|file|task", "id": "src_…", "title": "…", "at": "…" }
ImageRef    { "id": "img_…", "width": 1600, "height": 1200, "alt": "Back of the Mac mini"? }
MemoryRef   { "page_id": "pg_…", "title": "Mac mini", "date": "2026-11-24" }
Action      { "id": "act_…", "label": "Show me", "kind": "open|draft|run|link", "target": "…" }
Pebble      "clay|ochre|sage|mist|lilac"
```

What an action's `target` means, by `kind`:

| `kind` | `target` | The app |
|---|---|---|
| `open` | A wiki page id (`pg_…`) | Opens that page |
| `link` | A URL. `june://<screen>` for a screen in the app, else `https://…` | `june://today`, `june://days`, `june://chat`, `june://map`, `june://learned` switch screens. `june://days/2026-11-30` opens a day, `june://map/<board id>` a board. Other URLs open in the browser |
| `draft` | A draft id | Shows the draft for you to edit and send (drafts get their own endpoint in a later version; until then the card's `body` is the draft) |
| `run` | A task id | Opens that task in Desk |

## Pairing and status

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/pair` | `{ "code": "123456", "device_name": "iPhone" }` (code shown by the server; no auth) | `{ "token": "…" }` |
| DELETE | `/pair` | (auth: the token to revoke) | `204`. The token stops working at once. The app calls this from "Forget this phone" before deleting its own copy |
| GET | `/status` | | `{ "version", "machines": [ { "role": "gpu|server|mac", "online": true, "detail": "…" } ], "models": [ { "id", "where": "local|cloud", "ready": true } ] }` |

`version` is the server's own version, not this contract's. After 5 wrong pairing codes the server stops accepting that code and shows a new one; with a fixed code set for development, it stops accepting pairing until it restarts.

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
       "image": ImageRef?, "sources": [SourceRef], "created_at" }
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
| POST | `/chat/messages` | `{ "text", "agent": "local|claude"?, "images": ["img_…"]? }` (`text` may be empty when there are images) | SSE stream (below) |

```jsonc
Message { "id", "role": "you|june", "text", "created_at",
          "images": [ImageRef]?, "memory": [MemoryRef], "tools": [ { "summary" } ],
          "skills": [ { "name", "event": "new|used" } ], "model": "…" }
```

Stream events: `delta {"text"}` · `memory {MemoryRef}` · `tool {"summary"}` · `skill {"name","event"}` · `done {Message}` · `error {"code","message"}`.

- `done` carries June's finished reply. Your own message isn't in the stream; it appears, with its id, in `GET /chat/messages`.
- `model` is an empty string on your own messages.
- `agent` takes `local` or `claude` (see Desk for every agent id).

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

```jsonc
Night { "date", "pebble": Pebble, "note",
        "changes": [ { "id", "kind": "habit|style|skill|model|wiki", "text", "undo_label": "Undo|Remove|Roll back" } ],
        "score": { "before": 71, "after": 76, "questions": 42 }? }
```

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

## Call (phase 3, shape may change)

`GET /call` upgrades to a WebSocket. Send the same `Authorization` header with the handshake; without a known token the server refuses before the upgrade.

- Up: binary frames of 16 kHz mono PCM16; JSON `{"type":"mute","on":true}`; JSON `{"type":"image","id":"img_…"}` after uploading a photo you take during the call. June answers about it out loud, and may show it back in a `card`.
- Down: binary audio frames; JSON `{"type":"state","state":"listening|thinking|speaking"}`, `{"type":"caption","who":"you|june","text","final":false}`, `{"type":"card","card":Card}`.

## Changes

### 0.2

- **New:** `DELETE /pair` revokes the calling device's token. "Forget this phone" uses it.
- **New: images throughout.** `POST /uploads` and `GET /uploads/{id}`, an `ImageRef` type, and image fields on cards, chat messages (sent and received), day pages, wiki pages and facts, map items, Desk tasks, and an `image` message during calls. Every new field is optional, so 0.1 responses stay valid.
- **Defined:** what an action's `target` means for each `kind`. `open` is a wiki page id; screens in the app are `link` actions with `june://` URLs.
- **Written down (no behavior change):** the conventions both sides already follow: optional fields left out, time format, status and error codes, keep-alive comments, `weekday`, `replaced_by`, `model` on your own messages, the chat `done` event, agent ids, `/map` items, task event replay, WebSocket auth, `status.version`, and the wrong-code limit for pairing.

### 0.1

- First version.

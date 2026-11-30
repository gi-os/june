# June API contract

**Version 0.1** · the only shared surface between `ios/` and `server/`. Change it only in its own pull request labeled `contract`, and bump the version.

## Basics

- Base URL: `http://<home-server>:8787/v1`, reached over Tailscale.
- Auth: `Authorization: Bearer <device token>`. The app gets the token once, when you pair the phone (`POST /v1/pair`), and keeps it in the Keychain.
- JSON, `snake_case` keys, ids are strings, times are ISO 8601 with offset.
- Errors: HTTP status plus `{"error": {"code": "not_found", "message": "Page not found"}}`.
- Streams use Server-Sent Events (`text/event-stream`). Each event has an `event:` name and a JSON `data:` line.

## Shared types

```jsonc
SourceRef   { "kind": "mail|chat|calendar|note|photo|message|file|task", "id": "src_…", "title": "…", "at": "…" }
MemoryRef   { "page_id": "pg_…", "title": "Mac mini", "date": "2026-11-24" }
Action      { "id": "act_…", "label": "Show me", "kind": "open|draft|run|link", "target": "…" }
Pebble      "clay|ochre|sage|mist|lilac"
```

## Pairing and status

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/pair` | `{ "code": "123456", "device_name": "iPhone" }` (code shown by the server) | `{ "token": "…" }` |
| GET | `/status` | | `{ "version", "machines": [ { "role": "gpu|server|mac", "online": true, "detail": "…" } ], "models": [ { "id", "where": "local|cloud", "ready": true } ] }` |

## Today

| Method | Path | Returns |
|---|---|---|
| GET | `/today` | `{ "date", "greeting", "summary", "cards": [Card] }` |
| POST | `/feedback` | body `{ "target_type": "card|message", "target_id", "rating": "up|down|null" }` → `204` |

```jsonc
Card { "id", "kind": "home_lab|promise|overnight|reminder|people|travel|money|other",
       "tag": "Home lab", "pebble": Pebble, "title", "body"?, "actions": [Action],
       "sources": [SourceRef], "created_at" }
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
          "mood": { "label": "Curious", "pebble": Pebble }?,
          "note": "June's line for the day" }
```

## Chat (one long conversation)

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/chat/messages` | `?before=<id>&limit=50` | `[Message]`, newest last |
| POST | `/chat/messages` | `{ "text", "agent": "local|claude"? }` | SSE stream (below) |

```jsonc
Message { "id", "role": "you|june", "text", "created_at",
          "memory": [MemoryRef], "tools": [ { "summary" } ],
          "skills": [ { "name", "event": "new|used" } ], "model": "…" }
```

Stream events: `delta {"text"}` · `memory {MemoryRef}` · `tool {"summary"}` · `skill {"name","event"}` · `done {Message}` · `error {"code","message"}`.

## Wiki (memory)

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/wiki/pages` | `?query=&limit=20` | `[ { "id", "title", "summary", "updated_at", "link_count" } ]` |
| GET | `/wiki/pages/{id}` | | `Page` |
| PATCH | `/wiki/pages/{id}` | `{ "summary"?, "add_facts"?: [ { "text", "date"? } ], "remove_fact_ids"?: [] }` | `Page` |

```jsonc
Page { "id", "title", "summary",
       "facts": [ { "id", "date", "text", "source": SourceRef?, "set_by": "june|you" } ],
       "history": [ { "date", "text", "replaced_by"? } ],
       "links": [ { "id", "title" } ], "updated_at" }
```

Your edits are marked `set_by: "you"` and June never overwrites them.

## Map

| Method | Path | Returns |
|---|---|---|
| GET | `/map` | `{ "boards": [Board] }` |
| GET | `/map/boards/{id}` | `Board` with its items (boards can hold boards) |

```jsonc
Board { "id", "title", "pebble": Pebble, "count",
        "items": [ { "page_id", "title", "subtitle", "status": "ok|warn"?, "x": 0.0, "y": 0.0 } ],
        "links": [ { "from": "pg_…", "to": "pg_…" } ],
        "notes": [ { "text": "needs Ethernet!", "x", "y" } ] }
```

`x` and `y` are 0 to 1 within the board, so the app can scale.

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
| POST | `/tasks` | `{ "title", "agent_id", "prompt" }` | `Task` |
| GET | `/tasks/{id}/events` | | SSE stream |
| POST | `/tasks/{id}/approvals/{approval_id}` | `{ "decision": "approve|deny" }` | `204` |

```jsonc
Task { "id", "title", "agent_id", "status": "working|needs_you|done|failed", "updated_at" }
```

Task events: `step {"summary"}` · `message {Message}` · `approval {"id","title","command","explain"}` · `change {"label","before","after"}` · `status {"status"}`.

## Call (phase 3, shape may change)

`GET /call` upgrades to a WebSocket.

- Up: binary frames of 16 kHz mono PCM16; JSON `{"type":"mute","on":true}`.
- Down: binary audio frames; JSON `{"type":"state","state":"listening|thinking|speaking"}`, `{"type":"caption","who":"you|june","text","final":false}`, `{"type":"card","card":Card}`.

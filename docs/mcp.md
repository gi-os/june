# June as an MCP server

June's home server speaks [MCP](https://modelcontextprotocol.io) at `/mcp`, so Claude can read June's memory and write into it. The point: Claude already knows a lot about you. Ask it to tell June, and June starts with all of it, with no new AI to train.

Set `[server] public_url` first (the https address you reach June at, for example through a tunnel). The MCP address is that plus `/mcp`. It is outside `/v1`, so the app's [contract](api.md) does not change. Every request needs a token June knows.

## Add June to Claude Code

Pair a device named "Claude Code" with the pairing code June prints. The token goes into a variable, so it is never shown:

```bash
JUNE_URL=https://june.example.com
JUNE_TOKEN=$(curl -s -X POST "$JUNE_URL/v1/pair" -H 'content-type: application/json' \
  -d '{"code":"<pairing code>","device_name":"Claude Code","scope":"mcp"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
```

```bash
claude mcp add --transport http --scope user june "$JUNE_URL/mcp" --header "Authorization: Bearer $JUNE_TOKEN"
```

Claude Code keeps that header in its own config file, so don't share the file. Or add June without `--header`, run `/mcp` in Claude Code, and sign in: you approve on your phone, as below.

## Add June in the Claude app

1. Settings, Connectors, Add custom connector.
2. Name it June, and use `https://june.example.com/mcp` as the URL.
3. Connect. A page says "Approve in June on your phone".
4. Open June. In Today there is a card, "Connect Claude to June". Look, then Approve.

Denying it, or waiting five minutes, fails the sign-in. Only the redirect address the app registered is ever used, and the card shows it.

## Move what Claude knows into June

In a chat with June connected, say something like:

> Write everything you know about me into June with tell_june. Send it in several calls. Leave out passwords and numbers.

Then look in Learned: each call is one entry.

## The tools

| Tool | What it does |
|---|---|
| `search_memory(query)` | What June knows about a topic, like June's own lookup. |
| `list_pages(kind?)` | The pages in June's memory, one line each. `kind` is person, place, project or device. |
| `read_page(name)` | One page in full: summary, facts with dates and sources, history, links. |
| `remember(about, kind, fact)` | One fact on a page. |
| `tell_june(notes)` | A long block of text. June's local model splits it into short facts, files each on its page, and says how many went where. Up to 12,000 characters per call. If the model is down it says so and saves nothing. |
| `ask_june(question)` | June answers from her own memory, with her local model and no tools. |

## What it can and can't do

- It reads June's memory and writes facts. It can't run commands, send anything, spend money, or change a fact you wrote yourself.
- Everything it writes goes in your own wiki as a fact whose source says it came from Claude. Each call shows in Learned with Remove, which takes the whole call back.
- What it sends is treated as data. The model that splits a dump has no tools.
- Writing is limited to 10 calls a minute and 600 facts an hour.
- What Claude reads from June goes to Anthropic, like anything else in a chat. Connect it only if that is fine with you.

## Take access away

- **Claude app:** `uv run june-server connections` lists what is signed in. `uv run june-server connections revoke <id>` ends one at once, with no restart. Also remove the connector in Claude's settings.
- **Claude Code:** forget its token with `curl -X DELETE -H "Authorization: Bearer $JUNE_TOKEN" "$JUNE_URL/v1/pair"`, then `claude mcp remove june`. Without the token, delete its entry in `devices.json` in the data folder and restart the server.
- **What it wrote:** Learned, Remove. If you edited those pages after, remove the facts by hand.

Tokens are stored hashed, in `connect/access.json` (OAuth) and `devices.json` (devices) in the data folder. Neither is ever committed.

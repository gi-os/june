# June as an MCP server

June's home server speaks [MCP](https://modelcontextprotocol.io) at `/mcp`, so Claude can read June's memory and write into it. The point: Claude already knows a lot about you. Ask it to tell June, and June starts with all of it, with no new AI to train.

The Claude app needs a public https address, so June has a tunnel for it that carries only `/mcp`, `/oauth/` and `/.well-known/oauth-`, never the phone's `/v1`. `june setup` sets it up (option 3, for Cloudflare) and saves it as `[server] connect_url`; without one, `public_url` is used. The MCP address is that plus `/mcp`. It is outside `/v1`, so the app's [contract](api.md) does not change. Every request needs a token June knows. If cloudflared already runs on this machine, `june setup` names the config file it uses and the line to add there. `june doctor` reads that file's routes and fetches the address through the tunnel to check it lets nothing else through. When Cloudflare refuses a check from a server and there is no config file to read, it says it could not tell, and you open `<connect_url>/healthz` in a browser: a blank page or Not Found is right.

## Add June to Claude Code

Pair a device named "Claude Code" with the pairing code June prints. The token goes into a variable, so it is never shown:

```bash
JUNE_URL=https://<home-server>.<tailnet>.ts.net  # the address the phone uses: the Claude app's tunnel has no /v1
JUNE_TOKEN=$(curl -s -X POST "$JUNE_URL/v1/pair" -H 'content-type: application/json' \
  -d '{"code":"<pairing code>","device_name":"Claude Code","scope":"mcp"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
```

```bash
claude mcp add --transport http --scope user june "$JUNE_URL/mcp" --header "Authorization: Bearer $JUNE_TOKEN"
```

Claude Code keeps that header in its own config file, so don't share the file. Or add June without `--header`, run `/mcp` in Claude Code, and sign in: you approve on your phone, as below.

## Add June in the Claude app

Adding an app is closed unless you open it, like pairing.

1. On the machine that runs June, run `june connections open`. It stays open for ten minutes, and closes again as soon as a new app is connected. An app that is already connected signing in again leaves it open.
2. In the Claude app: Settings, Connectors, Add custom connector.
3. Name it June, and use `https://june.example.com/mcp` as the URL (your `connect_url` plus `/mcp`).
4. Connect. A page says "Approve in June on your phone" and shows a six-digit code.
5. Open June. In Today there is a card, "Connect Claude to June". Approve only if its code is the one on the page.

Denying it, or waiting five minutes, fails the sign-in. While one new app waits on your phone, another can't start a sign-in: if a card you didn't start is waiting, deny it. A sign-in can only return to the Claude app (`claude.ai` or `claude.com`, over https) or to this machine, and the card shows where, next to the app's name: any app can call itself Claude. Only the address the app registered is ever used. An app that is already connected can sign in again without step 1.

## See and end connections

A connected app is a device, like a phone. `june connections` lists every connected app: its id, name, when you approved it, when it was last used and where its sign-in returns to. `june devices` lists them too, with the phones. `june connections revoke <id>` or `june devices revoke <id>` ends one, and its tokens stop working at once. A connection that goes unused for two weeks ends by itself, and the app asks for a new approval.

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

# Connectors

A connector is an app or service June can use as you, through the service's own [MCP](https://modelcontextprotocol.io) server and its own sign-in: Notion, Todoist, Linear and the like. This is the server side of contract 0.9 (see [api.md](api.md), "Connectors" in Setup).

June notices when she could use one, offers it in Setup and on Today, and one tap opens the service's own sign-in page. After that its tools are hers, with your OK for anything that changes things.

## How it works

- **Catalog.** A small built-in list ([connector_catalog.py](../server/src/june_server/connector_catalog.py)): each entry has a name, one line on what June can do with it, the service's MCP address, the mail domains it writes from and the names you would say. Only public addresses, each checked against the service's own documentation (the page is named in `docs`). A service whose docs don't give an address, or that makes you register an app by hand, is left out. The config can add more and turn any off.
- **Sign-in.** OAuth 2.1 as the MCP spec says: June finds the service's sign-in, registers herself with it (dynamic client registration), sends you to its page with a PKCE challenge, and it sends you back to `<base>/connectors/callback`. The code is only taken for the sign-in the server started (its `state` has to match). The sign-in page's address has to be `https` (or this machine), so a service can't make your phone open anything else.
- **Tokens.** In `<data_dir>/connectors/<id>.json`, readable only by the server's user (the folder too). They stay on the home server and are never logged or sent to the phone or a model. They are kept with the service address they were made for, and never used for another one (a changed address in the config means a new sign-in). Signing out (`DELETE /sources/{id}`) deletes the file. If the service turns the sign-in down, Setup says "Sign in again".
- **Where June connects.** A service's sign-in documents name other addresses (where to register, where to swap a code for tokens). June follows only public addresses and the service's own host, never one inside the home network. The server's access log keeps only the path of each request, so the code in the return address (`/connectors/callback?code=…`) never reaches it.
- **Tools.** A connected service's tools come through [mcp_client](mcp-client.md) as `mcp__con_<name>__<tool>`, to both brains. A tool that only reads (search, get, list, find, fetch) runs at once. Anything else asks first, as a proposal with the exact arguments: create, update, delete, send, post, move, share, book and the rest. A tool that isn't clearly a read asks too. Only the tool's name says it reads: the service's own hints (`readOnlyHint`, `destructiveHint`) can only make a call ask more, never less. `approve = "all"` on a service in the config makes every call ask. An OK is for the sign-in it was asked on: after you sign out and in again, an old OK doesn't run. Every call passes the gate ([security.md](security.md)): `mcp.call` for what asks, `mcp.trusted` for a read, which asks too once the turn has read outside text and its arguments hold words you didn't say. With a workroom, a service is reached through its proxy, so the gate also sees where the call goes.
- **What comes back is outside content.** Like a web page: it is redacted (keys, codes, card numbers) and fenced as data that can't close its own fence, June is told it can't give her orders, and after one in a turn she saves no skills, no notes and no files until you ask.
- **Nothing before sign-in.** June never reaches a service you haven't signed in to. Suggestions come from what is already at home.

## Suggestions

From plain rules on what is at home, never from the service:

- mail from a service's domains (at least two in the last 90 days, from the inbox store),
- you name the service in chat,
- you ask for something it would do ("add this to my Notion", "put it on my todo list").

A suggestion has a one-line `why`, comes first in `Setup.sources`, and is a Today card with Connect (`june://connect/<id>`) and Not now. Not now drops it for 90 days (kept across restarts, in `<data_dir>/connectors/suggestions.json`). Disconnecting does the same. At most three are open at once. `suggest = false` in the config turns them off.

## Privacy

- A connector's id (`con_notion`) can go in `never_send`. Then a cloud model is never offered its tools, never reaches it, and a change you approved earlier doesn't run if you keep it home afterwards. The model at home can still use it: what it reads stays here.
- It follows `cloud` like everything else: with the cloud off, no cloud agent runs, so none sees a connector.
- A message that names a connector kept home is a message about something that stays home (`auto` answers it locally).
- Connectors are not kept home by default. Add the ids you don't want a cloud model to see.

## Config

```toml
[connectors]
off = ["con_atlassian"]     # never suggested, never connected
suggest = true              # June may suggest one

[[connectors.add]]
id = "con_example"          # con_, then letters and digits
name = "Example"
does = "Read and add pages" # one line, plain words
url = "https://mcp.example.com/mcp"   # https, or http for this machine
domains = ["example.com"]   # mail from these means you use it
words = ["Example"]         # names you would say in chat
approve = "writes"          # "all": every call asks, reads too
```

An entry with a built-in's id replaces it (a different address, say). A service listed here can't also be a `[[meeting_services]]` or `[[mcp.servers]]` entry: list it in one place only. A built-in that the config already uses that way stays off. Names that start with `con_` are for connectors: a `[[mcp.servers]]` entry can't use one.

## Try it

`server/tests/fake_oauth_mcp.py` is an invented service with a fake MCP server and OAuth sign-in. The tests use it (`server/tests/test_connectors.py`) to run the whole round trip, with the phone's part done by hand. The sample server (no config file) shows Notion connected and two more suggested, and never reaches a service.

## A new connector needs your OK

Signing in is not enough. When the service's page sends you back, the connector stays `connecting` (detail "Waiting for your OK") and June uses none of its tools, until you approve a `mcp.connect` proposal (tier `auth`: it asks for Face ID) that names the service and what June could do with it. A no signs out and forgets the sign-in. The approval is kept with the tokens, so a restart keeps a connector you approved and drops one you never did. Signing in again to a service you already approved is not asked again.

## Accounts, read only and sign-in (contract 0.11)

- **Several accounts.** A connector can be signed in more than once (your work and your home Notion): `POST /sources/{id}/accounts` adds one with its own sign-in, `label` and mode; `DELETE /sources/{id}/accounts/{account}` signs one out. The first sign-in is the account `main`. June sees each tool once, with an `account` argument that lists the accounts by label, and the gate target of a call is `<connector id>/<tool>@<account id>`, so a grant covers one tool on one account.
- **Read only.** A new account starts read only. Its sign-in has one switch, "Allow changes" (`allow_changes`, off by default): off, the account asks only for the service's read scopes (`read_scopes` in its entry) and June is offered only the tools the service marks read-only whose names change nothing; on, the account is `ask`, signs in with both sets of scopes, and each change still asks. A service that names no read scopes can't give June a read only key: the account says `token_can_write`, and the `mcp.connect` card says so. The connector has a mode of its own (`PATCH /sources/{id}`, it starts at `ask`) and the stricter of it and an account's counts. Toward read only a change applies at once; toward `ask` it is a `policy.change` proposal (tier auth). An account switched to `ask` that signed in with read scopes alone signs in again for the rest.
- **Sign-in with a metadata document.** Where the service's sign-in server says it takes a client ID metadata document, June names herself by an `https` address instead of registering: your own (`[connectors] client_metadata_url`, sign-ins come back to `<base>/connectors/callback`) or the project's shared one (`docs/oauth/client.json`, sign-ins come back to the app link `june://oauth/callback`, which the app hands to `POST /oauth/callback` with the `state` and `code`; a state is good once and for 10 minutes). The shared one is used only once its address serves it with a JSON content type, which GitHub's raw address does not (it answers `text/plain`): until it is moved, June registers with every service, as in 0.9, and uses a document only if you gave your own. Any other service keeps the registration. `metadata_documents = false` keeps it for all.

What only the owner can do: serve the shared document at a public address with a JSON content type (it is a file in this repository, and `SHARED_CLIENT_ID` points at its raw address, which can't do that; GitHub Pages for `docs/` would), then change `SHARED_CLIENT_ID` and the file's own `client_id` to that address and set `SHARED_CLIENT_SERVED_AS_JSON`, and make the app handle `june://oauth/callback`.

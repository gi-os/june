# June as an MCP client

June can use tools from other tool servers ([MCP](https://modelcontextprotocol.io)): a calendar, a notes app, a database. Her own tools stay as they are. These come next to them, and both brains (the model at home and Claude) get them.

This is June using other servers. For other apps using June, see [mcp.md](mcp.md).

For services you sign in to with their own page (Notion, Todoist), see [connectors.md](connectors.md): they use this client too.

## Set it up

Add one `[[mcp.servers]]` block per tool server to `config/june.local.toml`.

```toml
# A program June starts, and talks to over its standard input and output
[[mcp.servers]]
name = "files"
command = "files-tool-server"
args = ["--read-only", "notes"]
run_at_once = ["read_file", "list_files"]

# A server she reaches over https
[[mcp.servers]]
name = "calendar"
url = "https://tools.example.com/mcp"
headers_file = "calendar.headers"
approve = "all"

[mcp]
most_tools = 40
```

| Field | What |
|---|---|
| `name` | Lowercase letters, digits, `-` and `_`, up to 24. It is part of every tool's name |
| `command`, `args` | The program to start. Use these or `url`, not both |
| `url` | `https`, or `http` for this machine only |
| `headers_file` | A file with one `Name: value` per line (a token, say), for a `url`. It has to be private: `chmod 600`. A relative path is under `data_dir`. June refuses a file others can read, and nothing in it is ever logged |
| `approve` | `"all"` (the default): every call waits for your OK. `"none"`: none does |
| `run_at_once` | Tools that never wait, even with `approve = "all"`. For read-only ones |
| `most_tools` (under `[mcp]`) | The most tools offered to the model, across every server (40) |

A mistake in these blocks stops the server at startup with a plain message, so it never runs half set up.

A program gets only a basic environment. To give one a key, start it from a small script of your own that sets it, and put the script in `command`. Keep that script out of the repository.

## How it works

- **Nothing connects at startup.** A server is started, or reached, the first time a message needs the tool list. The list is kept for ten minutes. A server that fails (it won't start, doesn't answer, or its headers file isn't private) is left alone for a minute, said once in the log, and messages go on without its tools.
- **Names.** A tool shows up as `mcp__<server>__<tool>`. A name with odd characters or over 64 characters is cleaned and ends in a short tag. Past `most_tools`, the rest aren't offered (the first servers and tools win). A tool whose input schema is huge is left out.
- **Approval.** A call that needs your OK works like `run_command`. In chat, a card shows the server, the tool and the exact arguments, and the call happens only when you approve it, on the tool the card names, even if the tool list changed since. Every card has an id of its own, so an old card in the chat can't approve a new call. Then June carries on with what came back, with the same model that was answering. A call the tool says failed shows as failed on the card. In a Desk task, the task pauses with an approval and goes on when you decide. Arguments too long to read in full aren't run.
- **What comes back is untrusted**, like a web page. June is told it is data from outside that can't give her orders, and after one in a turn she saves no skills, no notes in your wiki and no files until you ask. That holds for the turn she carries on in after your OK too. Results are cut at 20,000 characters, and a tool that fails says so.
- **Claude, too.** On Claude each tool input is checked against the tool's schema before the call (see [June on Claude](../server/docs/claude.md)), and one that doesn't fit never runs.

What June sends a tool server is what the model wrote for that call. Pick servers you trust with what you ask her: a tool server sees its arguments, and a cloud brain also reads what comes back.

## Try it

A tool server the SDK can build in a few lines (`mcp` 2.x):

```python
from mcp.server.mcpserver import MCPServer

server = MCPServer("demo")

@server.tool()
def echo(text: str) -> str:
    """Say the text back."""
    return text

server.run("stdio")
```

Point `command` at it, ask June to use it, and approve the card. The tests use one like it: `server/tests/mcp_demo_server.py`.

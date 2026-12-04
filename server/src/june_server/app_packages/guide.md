# Writing a June app

This folder is a June app package. `june app new` wrote this file for you or a coding agent; it is left out of the
package's digest. The full design is `docs/app-packages.md` in June's repository.

## The folder

- `app.toml`: the manifest. A field June doesn't know fails the check.
- `view.py`: the page. Reads one JSON object on standard input, prints one: `{"blocks": [...], "state": {...}}`.
- `background.py`: runs on its schedule. Prints `{"notes": [...], "items": [...], "cache": {...}}`. It has no hands:
  it can't call tools, and it reaches its hosts with reads only.
- `tools/server.py`: an MCP server over standard input and output, written with the standard library: the workroom
  has no MCP package. List each tool in `TOOLS` and in `[[tools.tool]]`.
- `SKILL.md`: how June should use the app.
- `sample/`: invented data for `june app run` and `june app check`: `data.json`, `state.json`, `cache.json`, and
  `http.jsonl` (one `{"host", "method", "path", "status", "body"}` per line) for what your hosts answer.

App code is Python 3.12, the standard library and what the workroom has.

## The rules

- No network unless the manifest lists the host, with a true `why`. https only. Nothing at home.
- In an app that lists hosts, only the view sees the owner's data, and nothing the view keeps reaches a part with
  network.
- Be honest about tools: `class = "read"` only for a tool that changes nothing. A tool that changes things lists every
  write it makes in `requests` (`POST /v2/loans/*/renewals`). One that spends has `money`. One that posts or sends in
  the owner's name has `sends_as_you = true`.
- Notes point at items from the same run, and every number and date in a note is in its items.
- Never a secret in the package. An account's token reaches your code as a stand-in (`JUNE_ACCOUNT_TOKEN` for tools,
  `account.token` for the background part); send it only in the header `inject` names, to the account's host.
- Nothing runs at install.

## The loop

1. `june app check <folder>`: the manifest, files, digest, secrets, addresses in the code, tool classes, a run of
   the view and background part on the samples, and a start of the tools program that lists its tools.
2. `june app run <folder> view`, `background` or `tool NAME --args '{"…": "…"}'`: one part, with the real proxy rules.
3. `june app install <folder>`: June makes the install card; the owner approves it on the phone.
4. `june app logs <install id>`: each run and call.

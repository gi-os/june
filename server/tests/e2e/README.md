# End-to-end tests

These tests start the real server (`june_server.cli.main`, as a separate process, on an empty data folder and a free
port) and use it the way a phone does: they pair a device, send chat turns, read the proposals it puts up, approve them
with a signature, and look at what the server did. The unit tests call the code in one process and are the place for
edge cases; these answer one question: **does the thing work when it is started and used from outside?**

## Run them

```bash
cd server && uv run pytest tests/e2e
```

`uv run pytest` on its own (the `server` job, the updater) skips this folder, and says so in each skip. A run starts a
few real servers: expect a few minutes, and more on a busy machine (a server takes 5 to 25 seconds to start). No
virtual machine is started: every server here has `[workroom] use = "never"`.

To run the same tests against another checkout's server code (a fix on a branch, say), name its `server/src` folder:
`JUNE_E2E_CODE=<checkout>/server/src uv run pytest tests/e2e --runxfail` (`--runxfail` takes the `known_defect` markers off).

## What is in the harness (`harness/`)

| File | What it is |
|---|---|
| `server.py` | `JuneServer`: writes a config, starts and stops the process, restarts it, keeps its log, runs the `june` and `python -m june_server.sentinel` commands against it, opens the pairing window and pairs a device (`pair`). `movable_clock=True` makes the server's clock movable (`move_clock`). |
| `launch.py` | What the server is started through. Without a movable clock it only calls the server's own entry point. |
| `client.py` | `Device` (a paired phone: `get`/`post`/…, `chat`, `watch` a stream held open in the background, `approve` with a signature, `deny`) and `Api` (no token). Signing is `tests/phone.py`'s. `until` waits for something the server does by itself. |
| `flows.py` | Small things the flow tests share: `command_card` (a card for a command, from a scripted chat turn), `audit` (the gate's log, as the owner reads it from a terminal), `started` (how many times an approved action began), `workspace`. |
| `model.py` | `ScriptedModel`: the model box. Replies come from a script (`script`, `when`), every request is kept (`requests`, `turns()`). Built on `tests/fake_model_server.py`. |
| `mail.py` | `MailStandIn`: IMAP over TLS with `APPEND` and the commands that take a draft out again, made-up mail, a fresh certificate authority the server process is told to trust (`SSL_CERT_FILE`). The server has no SMTP code in 0.7.0, so there is no SMTP stand-in. |
| `connector.py` | A service June signs in to (OAuth, then MCP): `tests/fake_oauth_mcp.py`, with `sign_in` doing the phone's part. |

Fixtures (`conftest.py`): `model` and `june` (a server) last for a test module, `phone` pairs a new device to `june` for
each test, and `make_server(config=..., env=..., movable_clock=...)` makes a server of the test's own, for a test that
changes what a server is (its settings, a pause, a restart, its clock).

## Writing one

- Everything is made up: names, mail, codes. Nothing real, nothing private, no network beyond this machine.
- Share `june` between the tests of a module and give each its own phone. A test that needs the server to itself uses
  `make_server`.
- Say what the user would see, not how the code does it: a status code and the contract's body, a card, a line in the
  log, a file in the data folder, a request the scripted model was given.
- A test for a defect fails on the code before the fix, and passes after it. Name the issue in the module's docstring and
  mark the test `@known_defect(<issue>, "what is wrong")` (`harness/flows.py`) until the fix has landed: it then counts as
  expected to fail, so the run stays green, and when the fix makes it pass the run fails ("XPASS(strict)") until the marker
  is deleted. The fix's own pull request deletes that one line. `strict=False` is for a defect that does not show every time.
- Never put the exact words of a way past a protection (redaction, the gate, taint, scopes, the sandbox) in a test
  until the fix for it has shipped.

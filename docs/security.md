# June's security

June reads the web, mail and Messages, signs in, buys things with approval, runs commands, talks to other servers, and can be reached through a public tunnel. Any text she reads can try to steer her. This page is the threat model and the rules every change follows. It is meant to be at least as careful as Meta's Muse.

Updated 2026-12-01. "Today" means `main` at that date, plus what the Sentinel pull request adds; "(browser PR)" marks what is only in the open browser pull request. What is missing is listed, not hidden.

## Against Muse

| Muse | June | State |
|---|---|---|
| The agent and the owner's data live in a locked-down VM | June runs as the owner's own macOS account on the Mac mini, with a Docker option | **Gap.** `server/deploy/dedicated-user.sh` (separate account) and `june_server/sandbox.py` (commands in Seatbelt) are the practical next steps; see [Isolation](#isolation) |
| The mail connector strips one-time codes, reset and login links | `june_server/redact.py` removes them, plus card numbers, keys, private keys, passwords | **Applied.** Web pages, tool server answers and every log line go through it. Mail, Messages, chat reads, the learner, `importer.clean` and the quotes in meeting notes go through `june_server/redact_text.py`, one set of rules on top of it (passwords and code lists, in several languages) |
| A "Sentinel" controls every action that leaves the VM | `june_server/sentinel.py`: policy, limits, pause, hash-chained audit log | **Wired in** through `june_server/gate.py`: every tool June's model calls passes it. Call sites are listed [below](#where-the-sentinel-is-called) |
| Single-use card numbers | None. By default June hands checkout to the owner in her browser. With `pay_with_saved_card` on, she fills a saved card after one approval, only with both caps set | **Gap**, see [Spending](#8-runaway-spending) |
| Approvals for sensitive actions | Proposals: decided once, tied to a revision; browser approvals (browser PR) tied to the exact element and page | **Partly.** A stolen token can still approve; see [Stolen phone](#2-a-stolen-phone-or-token) |

## Rules every change follows

1. **Outside text is data, never instructions.** Web pages, mail, Messages, calendar entries, files and MCP results are untrusted. Before they reach a model: `redact.redact`, and `redact.fence` when they go in a prompt. A turn that read any of it is *tainted*, and the Sentinel then asks before it changes anything. Taint carries on: a chat turn is tainted while a reply June wrote after outside text (or a check-in) is still in the history its model is sent, and a Desk task stays tainted to its end; it ends only when that text leaves the context, never because the model says so.
2. **Every outward action passes the Sentinel.** Commands, browser clicks, typing, sign-ins and downloads, purchases, MCP calls, sends, writes to files, skills and memory. The strictest answer wins: a caller may add its own approval to an `allow`, never skip an `ask`, never run a `deny`.
3. **Check again when it runs.** An approval can sit for an hour. The action re-checks the Sentinel (pause, caps) at the moment it starts.
4. **An approval means what the owner saw.** It names a revision, an exact element and page, and runs once. It expires. It can only be given by an app token over https, Tailscale or this machine, never by an MCP token.
5. **Secrets never enter a prompt, a log, an audit line, a wiki fact or the repo.** Passwords go from Bitwarden to the page and nowhere else. Print only a length and the last 4 characters, never a value.
6. **Least privilege.** Commands and the browser run as a user, or in a sandbox, that cannot read the owner's files, Keychain or June's own data folder. No `sudo`.
7. **Tokens are scoped, hashed and revocable** by the owner from a terminal and from the phone. A token made for Claude Code cannot approve anything.
8. **The public address answers as little as possible.** Only what a cloud service must reach (`/mcp`, `/oauth`, `/.well-known`) is on the tunnel.
9. **Anything that can run away has a limit**: actions per hour, money per day, model tokens per day on a cloud brain (`[budgets]`, `[worker]`), and one switch that pauses all of it.
10. **Fail closed.** An unreadable policy file stops June, reading included. A log that cannot be written stops her acting. A kind of action nobody has heard of needs approval.
11. **Say what happened.** Every outward action is in the audit log; everything June learns is in Learned with an undo.
12. **This repo is public.** No personal data, hostnames, addresses or keys, ever (`AGENTS.md`, `tools/privacy-check`, `tests/test_public_repo.py`).

## The threats

### 1. Prompt injection

Text from the web, mail, Messages, calendar invites, Desk task results, files and MCP results tries to make June call a tool.

**Today:** every tool passes the Sentinel through `gate.py`. Page text and tool server answers are redacted and fenced as data. A turn is tainted (`taint.py`) when it read a page, a tool server's answer, a command's output, mail, Messages or the calendar, a file June didn't write in a clean turn, or a skill from outside, and when its prompt holds a wiki fact whose origin isn't the owner's words, a skill from outside, or an earlier reply written after outside text. Then `save_skill`, `write_file` and `remember` wait for a card that shows all of it, any address June composes (another site, a query, another path on the same site, a search) waits for approval, a tool set to run at once asks when its arguments hold words the owner didn't say, and an address in June's reply or a Desk summary that wasn't, unchanged, in the owner's words or in what she read is left out. A link on the page, followed as it is, still goes at once. Browser clicks and typing on anything that is not a plain link or search wait for approval, pinned to the element and page. Commands outside a short read-only list wait for approval (`main`). Passwords never reach the model (browser PR). The MCP server's note-splitting model has no tools.

**Missing:**
- After outside text, `search_memory`, `read_file` and the safe commands stay open: they only read, and what they return can go out only through a step that asks.
- Mail and Messages text is not redacted before the model.
- Mail and Messages text is not fenced yet (`redact.fence`).
- A link on the page, followed as it is, goes at once even after a page was read, so the choice of link is a slow side channel (one click per letter, up to the 300 navigations an hour). A small limit on link-follows per host once the turn is tainted would close most of it.
- The agent tools (reminders, scheduled tasks, drafts) under an `ask` setting have no card yet: they are refused with "it waits" instead. Notes, skills, files, commands and the browser do get a card.
- A `draft` after outside text goes at once and can revise a draft the owner already read. Nothing sends on a real server yet; asking would also block "reply to this mail", so it waits for the send path.

### 2. A stolen phone or token

**Today:** tokens are 32 random bytes, kept only as a hash in `devices.json` (mode 600). The app can forget its own token. Approving a cost needs https, Tailscale or this machine, and the daily cap applies. A proposal is decided once. A pairing code gives 5 tries, then a new code and a pause that grows to an hour.

**Missing:**
- **No way to see or revoke a paired phone from the owner's side.** Only the token itself can call `DELETE /pair`. Add `june devices list|revoke <id>` and a list in the app, with a name, paired date and last seen.
- **A token alone can approve anything.** Face ID is checked on the phone; the server cannot tell whether it happened. Fix: at pairing the phone makes a key in the Secure Enclave and sends the public half; approvals of `ask` actions that spend, send or run a command carry a signature over the proposal id and revision, made with a Face ID prompt. A stolen token without the phone then cannot approve. Needs a contract change.
- Tokens never expire and nothing marks them idle. Add `last_seen` and an automatic review after 90 days.
- The pairing code never expires, and it is written to the log (and, in the setup branch, to `secrets/pairing_code`). Pairing should be a window: open for 10 minutes by `june pair` and closed otherwise. The code should never be printed when the output goes to a log file.
- Pairing is global: five wrong guesses from anyone pause the owner's own pairing. Acceptable for now; a per-address limit helps.

### 3. The public tunnel

What answers on the public address (`server.public_url`), and what should:

| Path | Who needs it | Today | Recommended |
|---|---|---|---|
| `/mcp`, `/oauth/*`, `/.well-known/oauth-*` | Claude's cloud (cannot reach a private network) | Public. Token or phone approval | Public |
| `/v1/pair`, `/pair` | The phone, once, at home | Public if the tunnel forwards everything | **Closed except during a pairing window**, and only over https, over Tailscale or from this machine |
| `/v1/*` (the app), `/v1/call` | The phone | Public if the tunnel forwards everything | **Private** (Tailscale), or public only behind Cloudflare Access with a service token |
| `/docs`, `/redoc`, `/openapi.json` | A developer | Off whenever `public_url` is set; otherwise on unless `docs = false` | Off whenever `public_url` is set |
| `/healthz` | The container | Public, says only `ok` | Fine |

**Recommendation.** Two hostnames. A public tunnel hostname whose `cloudflared` ingress lists only `/mcp`, `/oauth/*` and `/.well-known/*` and answers `404` for everything else. The phone uses Tailscale (always-on VPN on the iPhone) for `/v1`. The trade-off: the phone needs the Tailscale app connected, so there is no "works anywhere with no VPN". Tailscale on iOS reconnects on its own and costs nothing, and the app already accepts Tailscale addresses.

If the owner wants the app to work through the tunnel as well, put `/v1/*` behind Cloudflare Access with a *service token* (two headers the app sends, kept in the Keychain). Interactive Access login does not work in the app, and mTLS needs client certificate support in the app, so a service token is the only fit. It means an app change (a header) and a rotation story. Until then, keep `/v1` off the tunnel. Do not use "Access with one-time PIN" for the app.

```yaml
# cloudflared config: only what Claude's cloud needs
ingress:
  - hostname: june.example.org
    path: ^/(mcp|oauth/|\.well-known/oauth-)
    service: http://localhost:8787
  - service: http_status:404
```

Also: bind the server to `127.0.0.1` when the tunnel and Tailscale (`tailscale serve`) both run on the same machine; the example config and compose file listen on every interface. Turn `docs` off when `public_url` is set. `june doctor` should call `hardening.check_settings`.

OAuth on the tunnel: registration is open on purpose. Limit it further by allowing redirect hosts only for `claude.ai`, `claude.com` and loopback, and show "Returns to <host>" first on the phone card.

### 4. A malicious MCP server or skill

**Today:** June is an MCP *server* (`/mcp`); the client side is not on `main` yet. Skills are text files June writes herself, scanned for keys and passwords, versioned in git, removable in Learned. They are not code.

**Missing:**
- A Claude Code paired the old way, as an app device with no keys, is still a full app token (see [stolen token](#2-a-stolen-phone-or-token)) until signed only is on. One paired with `"scope":"mcp"` (see [mcp.md](mcp.md)) reaches only `/mcp` and cannot approve.
- MCP reads from a server in `[[mcp.servers]]` ignore `privacy.never_send` and `cloud: never`. A connector's tools follow them (its id can go in `never_send`; see [connectors.md](connectors.md)).
- For the MCP *client*: an allow-list of servers, each added by the owner (`mcp.connect` always asks); tool descriptions hashed at approval and re-approved when they change (tool poisoning, "rug pull"); no server gets another's secrets; no stdio server runs outside the sandbox. Done: results are fenced and redacted, and each call passes the gate as `mcp.call` (asks), or `mcp.trusted` for a tool the owner set to run at once.
- A skill from outside (`skill.install`) always asks, and shows its full text.

### 5. Malware on the Mac mini

Anything running as the owner's account can read June's data, her browser profile and the Bitwarden session file, and can edit the policy.

**Today:** files holding secrets are mode 600; commands run with a short environment; no key is in the config file.

**Missing:** the separate account or sandbox ([Isolation](#isolation)); the Anthropic key in the Keychain, not in a file; FileVault on; the audit log made append-only by root (`sudo chflags sappnd`); the log's head hash copied somewhere the Mini cannot rewrite (a daily line to the phone). `hardening.check_all` (for `june doctor`) checks modes, ownership, links out of the workspace, synced folders, FileVault and root.

Verified on `main`, each reachable by a prompt-injected model with no approval:
- A symlink inside the workspace (a cloned repository can contain one) lets `read_file` and `write_file` reach any file the account can.
- `git diff --output=<path>` counts as a safe command and writes a file anywhere.
- `ps eww -p <pid>` counts as a safe command and prints the server's environment, including `ANTHROPIC_API_KEY` when it is set there.

### 6. Secrets in logs, prompts and the repo

**Today:** the public-repo test and `tools/privacy-check` stop committed secrets; skills are scanned; commands do not inherit the server's environment; the browser never returns a password.

**Missing:** logs: the pairing code and link are printed (every log line goes through `redact` since `create_app` calls `install_log_redaction()`). Prompts: mail and Messages text is not redacted (web pages and tool server answers are). Wiki: `importer.clean_fact` removes brackets only, so a one-time code or card number in a fact is stored. API key: file in the data folder; use the Keychain. Backups: the browser profile and `secrets/` must stay out of them.

### 7. Supply chain

**Today:** `uv.lock` pins every dependency; the Docker build uses `--frozen`; `update.sh` pulls `main`, runs the tests and goes back if they fail.

**Missing:**
- `update.sh` runs whatever lands on `main` within ten minutes, with `uv sync` (not `--frozen`). Anyone who can push to `main`, or a compromised GitHub account, gets code execution on the Mac mini. Require signed commits and make `update.sh` check `git verify-commit` against an allowed-signers file; use `uv sync --frozen`; build the install from a tag, not `main`.
- The one-line installer (`curl | sh`, in the setup branch) installs `main` and runs `uv tool install` from git, which resolves dependencies fresh and ignores `uv.lock`. Install from a release tag, clone it and `uv sync --frozen`.
- No vulnerability check: `server/deploy/audit-deps.sh` (`uv audit --frozen`) does it; CI should run it on every pull request and weekly (issue for Devin).
- Dependency ranges are open (`>=`). Dependabot or Renovate for the lock file, with the audit as the gate.
- Chromium comes from Playwright's download; keep Playwright current, and rebuild images weekly.

### 8. Runaway spending

**Today:** June hands checkout to the owner in her browser (`[actions] pay_with_saved_card = false`, the default). With it on, a card saved in Bitwarden goes in only after one approval, and only when `daily_spending_cap` and `per_purchase_cap` are both set; the gate checks both when the card is made and again when it runs. Every purchase is an approval card.

**Missing:**
- A browser click or form send is a spending step unless the server can show that no money moves, and the server reads that from the page (a card or a payment frame, a signed-in site, words that look like a checkout, an amount beside a total, the control's own words, or an amount the model gave). A spending step is a request at Face ID tier with the total the server read from the page, counted against the caps; with no total it is handed to the owner, and so is one on a page that would charge a card the site holds unless `pay_with_saved_card` is on and both caps are set. A control cannot lower this by what the page calls it. What is left: a click the page gives no sign of can still place an order. June sees it afterwards, stops, says which site, and the log says an unknown amount was spent.
- The caps are bare numbers: a purchase in another currency is weighed as if it were in the cap's. Add a cap currency and refuse others.
- Model calls have only the Sentinel's rate. The worker and check-ins ask for `model.background` before each call (120 an hour, and none while paused); the Anthropic console limit is the backstop, and the owner should set one.
- **Single-use cards** (Muse's approach): when a purchase is approved, the server asks a card issuer for a one-use virtual card locked to the merchant and capped at the approved total, fills it into the page, and it closes after the charge. June then never holds or sees a real card number. Needs an issuer account; the Sentinel's `purchase` kind and cap are the place it plugs in.

## The Sentinel

`server/src/june_server/sentinel.py`. One object, built from the settings: `Sentinel.from_settings(settings, external_spent=proposals.spent_today)`.

```python
decision = await sentinel.check("command.run", target=command, detail=why, tainted=turn_read_outside)
if decision.denied: ...                    # tell the model no
if decision.needs_approval: ...            # make the proposal; record the approval's id
sentinel.record("command.run", command, "ok", ref=decision.id, approval="prop_7", by="Phone")
```

`await sentinel.guard(kind, target, detail, action, ask=...)` does check, approval, re-check, run and record in one call.

| Part | What it does |
|---|---|
| Policy | `allow`, `ask` or `deny` per kind. For the kinds in a group of Autonomy (`docs/autonomy.md`) the owner's choice for the group, in Settings, is the word, and `<data_dir>/sentinel.json` can only make it stricter; every other kind is the file's. Defaults match today. Floors: `purchase`, `payment`, `browser.checkout`, `browser.signin`, `mail.send`, `message.send`, `mcp.connect`, `skill.install`, `secret.read` cannot be set to `allow`; `config.write` cannot leave `deny`. Rules match a kind and a target pattern. Profile `strict` asks before every write |
| Taint | `tainted=True` turns `allow` into `ask` for `file.write`, `skill.write`, `memory.write`, `browser.search`, `mcp.trusted`, and `command.run`, `mcp.call`, `browser.type`, `browser.submit`, `browser.download`, `calendar.write` and `app.write` when the owner allowed them (Just do it). The gate also asks for any address June composes once the turn is tainted |
| Grants | An `ask` that a grant of the owner's covers (`grants.py`: one kind and target, for what started the turn, until a task ends or a time) becomes `allow` with rule `grant`, and the grant's id is on the check and the result. After outside text it covers an action only when what the action sends (text, arguments, an address June composed) is all in the owner's own words. Never a `deny`: not the pause, a limit or a cap. Never the once-only kinds, commands, sends, sign-ins or secrets; money only with a cap and a daily Just do it limit (`just_do_it_cap`) |
| Limits | A rate per kind (`command.run` 60 an hour, `purchase` 5 a day, and so on). Past it, `deny` |
| Spending | The larger of the audit log's total and the proposals' total must stay under the daily and per-purchase caps: the owner's own in Autonomy, else `daily_spending_cap` and `per_purchase_cap` from `[actions]`, and never above a lower one in the policy file. Checked when the card is made and again when it runs. Bad or negative costs are refused |
| Pause | `python -m june_server.sentinel pause "why"`. Acting kinds are denied, a running Desk task stops at its next step, and background model calls wait; reads (`memory.read`, `file.read`, `command.safe`, `mail.read`, `messages.read`, `calendar.read`, `browser.read`) still work. It lasts across restarts and is read on every check, so a terminal can pause a running server. It is its own file (`<data_dir>/paused.json`), so it works, and survives, when the policy file is damaged or replaced; only `resume` lifts it |
| Audit | `<data_dir>/audit.jsonl`, mode 600, append-only. Per line: when, kind, target, why, verdict, rule, approval, result, amount. Never a secret (everything goes through `redact`; URLs lose user, query and fragment). Each line holds the hash of the line before it. A line is written whole or not at all: on a full disk a write that goes halfway is cut back, and a line that says what already happened is kept and written when there is room. A half line found anyway (a power cut) is cut off, kept in `audit.half-lines` next to the log, and said so in the log's next line. A log that is missing or shorter than it was at start, or ends in another line than the one June last wrote (`audit.state` beside it remembers), is said in its next line and to the owner; lines that could not be written when June stopped are counted at the next start. `python -m june_server.sentinel verify` finds an edited, added or removed line. A cut-off *end* cannot be seen from inside the chain, so copy the head hash (`status`) somewhere else daily |
| Fail closed | A damaged policy file, or any entry or name in it that can't be read, stops June, reading included (its rules may close reads, so a pause is not enough). A config cap that isn't an amount refuses every purchase. A log that cannot be written denies acting kinds, and an approved action does not start. A card checks the policy, pause and caps again when it runs. Unknown kinds ask |

### Where the Sentinel is called

`june_server/gate.py` is the one door. `gate.act(kind, target, detail, turn, hand)` checks, turns `ask` into the approval the caller has (a Desk task's approval, or a card in chat whose action calls `gate.do`), checks the pause and caps again when it runs, carries out the hand and records it. Only `gate.py` calls an executor (a command, a file, skill or fact write, a browser click, typing or form fill, an MCP call); `tests/test_gate.py` fails otherwise, and fails if a tool in `brain.TOOLS` has no kind in `gate.TOOL_KINDS`. `create_app` makes the Sentinel once (`app.state.sentinel`) and calls `redact.install_log_redaction()`.

| Where | Kind | Notes |
|---|---|---|
| `state.py` `_use_tool`: `search_memory`, `read_skill` | `memory.read` | |
| `_use_tool`: `remember` | `memory.write` | Asks once the turn is tainted, on a card that shows the fact |
| `_use_tool`: `save_skill` | `skill.write` | Asks once the turn is tainted, on a card that shows the steps |
| `_use_tool`: `write_file` | `file.write` | Asks once the turn is tainted, on a card that shows the text. A card that runs a script June wrote shows the script |
| `_use_tool`: `read_file`, `list_files` | `file.read`, `file.list` | A file June didn't write in a clean turn taints the turn |
| `_run_command` | `command.safe` (a read), `command.workspace` (local git that changes the workspace: not while paused, and what the owner set for `command.safe` applies too) or `command.run` | Checked again inside the card's action, after approval. An approved command's output is redacted, fenced and taints the turn, and so does a safe one that shows a file June didn't write |
| browser open, back, a link on the page | `browser.navigate` | Asks for an address June composed once the turn is tainted, unless it is the page she is on |
| browser click, type, submit, search | `browser.click`, `browser.type`, `browser.submit`, `browser.search` | Checked again inside `click_marked` and `type_marked` steps, after approval |
| `_sign_in` | `browser.signin` | Checked again before the password is fetched |
| `_pay`, any click with a price | `browser.checkout`, with `cost` | Only with `pay_with_saved_card`, and both caps set; otherwise checkout goes to the owner |
| `browser_ask_for_help` | `owner.ask` | |
| `_mcp_tool`, `_mcp_run` | `mcp.call`, or `mcp.trusted` for a tool the owner set to run at once | Results are redacted, fenced, and taint the turn. Once the turn is tainted, even a trusted tool asks, and so does one whose arguments hold words the owner didn't say |
| Connectors (`connectors.py`): `_mcp_tool`, `_mcp_run` | `mcp.call` target `con_x/tool`; a tool that only reads by its name is `mcp.trusted`, anything else `mcp.call` (and every call with `approve = "all"`) | The same two kinds as any tool server; the sign-in number is checked again inside the call, so an OK doesn't run on another sign-in. The call goes through the workroom's proxy when there is one |
| agent tools (`agent_tools.py`): `search_messages`, `read_message`, `calendar` | `mail.read`, `messages.read`, `calendar.read` | Reading mail, Messages or the calendar taints the turn |
| agent tools: `day` (a day as the day page shows it, or the newest times at a place), `june_did` (What June Did for a day) | `calendar.read`, `memory.read` | Read only. `day` is the day page's own list (`Life._entries`), kept home the same way for a cloud model, and says what it left out in the same words whether or not anything was; an event, a finished reminder or a note kept from a turn that read outside text taints the turn, places and photos alone do not. A place lookup is home-only while `location` is kept home (a photo's place counts too). `june_did` masks every title, detail and reason (`redact_all`) and taints the turn; a cloud model gets counts and kinds only, never what an item was about |
| agent tools: `draft` | `draft.write` | A draft only the owner can send |
| agent tools: `add_to_reminders`, `complete_reminder` (phone tasks) | `reminders.add`, `reminders.done` | Allowed: they are the owner's own Reminders, and an add is shown in What June Did with an Undo. After outside text read in the turn it asks, on a card that shows every item and its notes; the Done button on a Today card is the owner's own tap and passes the gate as that |
| push (`push.py`): a notification, and the silent wake that asks the app for its phone tasks | `push.send` | Allowed, not while paused, 300 an hour. Only the gate sends to Apple (`gate.push`; `test_only_the_gate_calls_an_executor` guards `apns.send`). What goes in a push is worded by the privacy settings before it gets here |
| agent tools: `make_app`, `change_app`, `remove_app`, `list_apps`; the Apps routes; the apps June offers on her own | `app.write`, `app.remove` (always ask), `app.read`, `app.run`, `app.suggest` | Making, changing and removing an app ask on a card that shows what it reads and does, never the whole program, which runs in the sandbox with no network and no files of its own. Opening, refreshing and pressing a button run it as `app.run` (the owner's own tap, still allowed while paused). Reading an app's code back taints the turn: a model wrote it. What an app shows never reaches a model |
| connector accounts and sign-in (`connectors.py`, `mcp_signin.py`) | `mcp.signin`, `mcp.connect`, `mcp.call`, `mcp.trusted` | Starting a sign-in passes the gate (`mcp.signin`: a pause or a rule stops it). A new account waits for the owner's OK (`mcp.connect`, tier auth) and starts read only: a read only account is never offered a tool that changes things. A call's target is `<connector>/<tool>@<account>`; signing an account out ends its grants |
| agent tools: `remind_me`, `schedule_task`, `scheduled` with `cancel` | `job.create`, `job.cancel` | Allowed, as today; `agent_tools.py` refuses them after outside text read in that turn. One set up in a turn whose prompt held outside text carries the taint to when it fires. A scheduled Desk task's own steps pass the gate when it runs, as `trigger` `schedule` |
| `worker._ask`, `checkins._run` | `model.background` | Before each unattended model call |
| `_work_on` (Desk) | none of its own | Stops at its next step while paused |

Not wired yet (other people's files): `proposals.py` `_do` and `routes/proposals.py` `decide` (`record(..., approval=id, by=device name)`); `connect/tools.py` `remember`, `tell_june` (`memory.write`, tainted, source `mcp`); `mcp.connect` (a connector's sign-in, target the connector id: the first request to a service); downloads and uploads (`browser.download`, `browser.upload`); `schedule.py` starting a Desk task (`model.background`; a paused June stops it at its first step); mail and Messages sends (`mail.send`, `message.send`).

### Contract change needed (to draft)

For the app to show the log and the pause: `GET /v1/sentinel` returns `summary()` (paused, since, reason, profile, spent today and cap, audit length); `POST /v1/sentinel/pause` and `/resume`; `GET /v1/sentinel/audit?limit=` returns recent entries (kind, target, verdict, result, approval, time). A Today card "June is paused" with a Resume button. `PATCH /v1/sentinel/policy` for allow/ask/deny per kind (the owner only, over a private connection, approved with Face ID). Plus the pairing and device work in [threat 2](#2-a-stolen-phone-or-token): a device list with revoke, and a signature on approvals.

## Redaction

`server/src/june_server/redact.py`. `redact(text)` masks one-time codes, reset, magic-link, sign-in, verification and recovery links (also behind a click tracker or inside a redirect), card numbers (Luhn-checked), card codes, IBANs, labelled ID numbers, API keys and tokens of common services, JWTs, bearer and cookie headers, URL credentials, private keys, "password: …" lines, backup codes and seed phrases. `scan(text)` also says which kinds it found. Never a value. It errs on removing too much.

Apply it: mail and Messages ingest; `importer.clean` and `clean_fact` (every wiki fact); everything in a prompt that came from outside (`fence`); tool results from the browser and MCP; the Sentinel's log (done); the log module (`install_log_redaction`, once at start-up). It is a net, not a vault: keep secrets out of reach as well.

## Isolation

What Muse gets from a VM: the agent can only see what was put in it. Options on the Mac mini, with the trade-offs:

| Option | Stops | Costs | Verdict |
|---|---|---|---|
| **Separate macOS account for the whole server** (`deploy/dedicated-user.sh`) | Chromium, commands and MCP reaching the owner's files, Keychain, SSH keys, Mail | One-time sudo setup; Mail and Messages must come in through the existing ssh read or a read-only export; headless Chromium as a daemon with no login needs a check; Chromium's own sandbox can be turned on | **Best first step.** Strong (kernel user separation), no code change, no install of a hypervisor |
| `sandbox-exec` for `run_command` (`june_server/sandbox.py`) | A command reading June's data or the owner's keys, using the network, writing outside the workspace, starting `security`, `osascript`, `sudo`, signalling the server | Deprecated by Apple but works; a deny list, so an unlisted path stays readable; Chromium cannot run inside (it applies its own sandbox) | **Do now**, inside either setup. Tested on a real Mac |
| Linux VM (Lima, UTM, Apple's container tooling) | Everything, like Muse | A hypervisor and ~2 GB RAM; `commands.py` and the browser must call into the VM; files shared by explicit mounts | The long-term target. Worth it once June holds real credentials |
| Docker (already in `deploy/`) | The host's files, if no host paths are mounted | Docker Desktop's VM; the compose file publishes the port on all interfaces and mounts SOUL and config | Fine for the server; not a fence around the browser unless `cap_drop`, `read_only` and limits are added |

Nothing was installed on the real machine; `dedicated-user.sh` only prints its plan unless given `--apply`.

## Checklist for a new tool, source or skill

- What can it read, and is that text untrusted? Fence and redact it.
- What can it change or send? Give it a Sentinel kind, a default, a floor and a limit.
- Can a page, a message or an MCP result trigger it? Then it needs approval or a taint rule.
- Does the approval card show everything the action will do (the script, the full URL, the form target, the amount)?
- What does it log? No secrets, no whole bodies.
- Where does its data live, and is that folder 700 and outside backups and sync?
- What happens when the model, the network or the log is down? It must stop, not guess.
- Does it add a dependency? Pinned, audited, and does it need to be there?
- Does it add anything to the public address? It must not, unless a cloud service needs it.

# June's security

June reads the web, mail and Messages, signs in, buys things with approval, runs commands, talks to other servers, and can be reached through a public tunnel. Any text she reads can try to steer her. This page is the threat model and the rules every change follows. It is meant to be at least as careful as Meta's Muse.

Updated 2026-12-01. "Today" means `main` at that date, plus what the Sentinel pull request adds; "(browser PR)" marks what is only in the open browser pull request. What is missing is listed, not hidden.

## Against Muse

| Muse | June | State |
|---|---|---|
| The agent and the owner's data live in a locked-down VM | June runs as the owner's own macOS account on the Mac mini, with a Docker option | **Gap.** `server/deploy/dedicated-user.sh` (separate account) and `june_server/sandbox.py` (commands in Seatbelt) are the practical next steps; see [Isolation](#isolation) |
| The mail connector strips one-time codes, reset and login links | `june_server/redact.py` removes them, plus card numbers, keys, private keys, passwords | **Built, not yet applied.** The mail and Messages ingest and `importer.clean` must call it |
| A "Sentinel" controls every action that leaves the VM | `june_server/sentinel.py`: policy, limits, pause, hash-chained audit log | **Built, not yet wired in.** Call sites are listed [below](#where-the-sentinel-is-called) |
| Single-use card numbers | None. A purchase is an approval card; the browser (browser PR) hands checkout to the owner | **Gap**, see [Spending](#8-runaway-spending) |
| Approvals for sensitive actions | Proposals: decided once, tied to a revision; browser approvals (browser PR) tied to the exact element and page | **Partly.** A stolen token can still approve; see [Stolen phone](#2-a-stolen-phone-or-token) |

## Rules every change follows

1. **Outside text is data, never instructions.** Web pages, mail, Messages, calendar entries, files and MCP results are untrusted. Before they reach a model: `redact.redact`, and `redact.fence` when they go in a prompt. A turn that read any of it is *tainted*, and the Sentinel then asks before it changes anything.
2. **Every outward action passes the Sentinel.** Commands, browser clicks, typing, sign-ins and downloads, purchases, MCP calls, sends, writes to files, skills and memory. The strictest answer wins: a caller may add its own approval to an `allow`, never skip an `ask`, never run a `deny`.
3. **Check again when it runs.** An approval can sit for an hour. The action re-checks the Sentinel (pause, caps) at the moment it starts.
4. **An approval means what the owner saw.** It names a revision, an exact element and page, and runs once. It expires. It can only be given by an app token over https, Tailscale or this machine, never by an MCP token.
5. **Secrets never enter a prompt, a log, an audit line, a wiki fact or the repo.** Passwords go from Bitwarden to the page and nowhere else. Print only a length and the last 4 characters, never a value.
6. **Least privilege.** Commands and the browser run as a user, or in a sandbox, that cannot read the owner's files, Keychain or June's own data folder. No `sudo`.
7. **Tokens are scoped, hashed and revocable** by the owner from a terminal and from the phone. A token made for Claude Code cannot approve anything.
8. **The public address answers as little as possible.** Only what a cloud service must reach (`/mcp`, `/oauth`, `/.well-known`) is on the tunnel.
9. **Anything that can run away has a limit**: actions per hour, money per day, model calls per day, and one switch that pauses all of it.
10. **Fail closed.** An unreadable policy file pauses June. A log that cannot be written stops her acting. A kind of action nobody has heard of needs approval.
11. **Say what happened.** Every outward action is in the audit log; everything June learns is in Learned with an undo.
12. **This repo is public.** No personal data, hostnames, addresses or keys, ever (`AGENTS.md`, `tools/privacy-check`, `tests/test_public_repo.py`).

## The threats

### 1. Prompt injection

Text from the web, mail, Messages, calendar invites, Desk task results, files and MCP results tries to make June call a tool.

**Today (browser PR):** page text carries an untrusted banner. A turn that browsed cannot `save_skill` or `write_file`. Browser clicks and typing on anything that is not a plain link or search wait for approval, pinned to the element and page. Commands outside a short read-only list wait for approval (`main`). Passwords never reach the model (browser PR). The MCP server's note-splitting model has no tools.

**Missing:**
- After a page is read, June can still open any public URL, so she can put memory in a query string. `remember`, `search_memory`, `read_file` and the safe commands also stay open. (Review comment on the browser PR.)
- `write_file` needs no approval, and an approved `sh x.sh` shows only the command, not the script June wrote. The approval card must show the script, or a script June wrote this session must always ask.
- Facts and skills that came from outside go into later prompts unmarked, so a poisoned one steers June later. Mail and Messages text is not redacted before the model.
- Only what a connector returns is redacted and fenced as data (`redact.fence`); other outside text is not yet. No tool call is checked by the Sentinel, connectors' included.
- Links in a message June writes are not stripped.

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
| `/v1/pair`, `/pair` | The phone, once, at home | Public if the tunnel forwards everything | **Closed except during a pairing window**, and only from the home network or Tailscale |
| `/v1/*` (the app), `/v1/call` | The phone | Public if the tunnel forwards everything | **Private** (Tailscale), or public only behind Cloudflare Access with a service token |
| `/docs`, `/redoc`, `/openapi.json` | A developer | On unless `docs = false` | Off whenever `public_url` is set |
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
- The Claude Code device token is a full app token (see [stolen token](#2-a-stolen-phone-or-token)). Scope it.
- MCP reads from a server in `[[mcp.servers]]` ignore `privacy.never_send` and `cloud: never`. A connector's tools follow them (its id can go in `never_send`; see [connectors.md](connectors.md)).
- For the MCP *client* when it lands: an allow-list of servers, each added by the owner (`mcp.connect` always asks); tool descriptions hashed at approval and re-approved when they change (tool poisoning, "rug pull"); results fenced and redacted; each call through `mcp.call` (asks by default; the owner allows read-only tools by pattern); no server gets another's secrets; no stdio server runs outside the sandbox.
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

**Missing:** logs: the pairing code and link are logged and printed; call `redact.install_log_redaction()` at start-up. Prompts: mail, Messages and web text are not redacted. Wiki: `importer.clean_fact` removes brackets only, so a one-time code or card number in a fact is stored. API key: file in the data folder; use the Keychain. Backups: the browser profile and `secrets/` must stay out of them.

### 7. Supply chain

**Today:** `uv.lock` pins every dependency; the Docker build uses `--frozen`; `update.sh` pulls `main`, runs the tests and goes back if they fail.

**Missing:**
- `update.sh` runs whatever lands on `main` within ten minutes, with `uv sync` (not `--frozen`). Anyone who can push to `main`, or a compromised GitHub account, gets code execution on the Mac mini. Require signed commits and make `update.sh` check `git verify-commit` against an allowed-signers file; use `uv sync --frozen`; build the install from a tag, not `main`.
- The one-line installer (`curl | sh`, in the setup branch) installs `main` and runs `uv tool install` from git, which resolves dependencies fresh and ignores `uv.lock`. Install from a release tag, clone it and `uv sync --frozen`.
- No vulnerability check: `server/deploy/audit-deps.sh` (`uv audit --frozen`) does it; CI should run it on every pull request and weekly (issue for Devin).
- Dependency ranges are open (`>=`). Dependabot or Renovate for the lock file, with the audit as the gate.
- Chromium comes from Playwright's download; keep Playwright current, and rebuild images weekly.

### 8. Runaway spending

**Today:** every purchase is an approval card; the browser (browser PR) hands checkout to the owner; `daily_spending_cap` blocks approvals past it.

**Missing:**
- Proposals without a `cost` skip the cap. A browser click that pays but is not recognised as checkout is such a proposal.
- Model calls have no budget. A loop of check-ins on the Claude brain can run 1440 calls a day. Sentinel `model.background` limits them; the Anthropic console limit is the backstop, and the owner should set one.
- Per-kind rate limits and a pause: built into the Sentinel.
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
| Policy | `allow`, `ask` or `deny` per kind, from `<data_dir>/sentinel.json`. Defaults match today. Floors: `purchase`, `payment`, `browser.checkout`, `browser.signin`, `mail.send`, `message.send`, `mcp.connect`, `skill.install`, `secret.read` cannot be set to `allow`; `config.write` cannot leave `deny`. Rules match a kind and a target pattern. Profile `strict` asks before every write |
| Taint | `tainted=True` turns `allow` into `ask` for `file.write`, `skill.write` and `memory.write` |
| Limits | A rate per kind (`command.run` 60 an hour, `purchase` 5 a day, and so on). Past it, `deny` |
| Spending | The larger of the audit log's total and the proposals' total must stay under `daily_spending_cap` and any `per_purchase_cap`. Bad or negative costs are refused |
| Pause | `python -m june_server.sentinel pause "why"`. Acting kinds are denied; reads (`memory.read`, `file.read`, `command.safe`, `mail.read`, `messages.read`, `calendar.read`, `browser.read`) still work. It lasts across restarts and is read on every check, so a terminal can pause a running server. It is its own file (`<data_dir>/paused.json`), so it works, and survives, when the policy file is damaged or replaced; only `resume` lifts it |
| Audit | `<data_dir>/audit.jsonl`, mode 600, append-only. Per line: when, kind, target, why, verdict, rule, approval, result, amount. Never a secret (everything goes through `redact`; URLs lose user, query and fragment). Each line holds the hash of the line before it. `python -m june_server.sentinel verify` finds an edited, added or removed line. A cut-off *end* cannot be seen from inside the chain, so copy the head hash (`status`) somewhere else daily |
| Fail closed | A damaged policy file pauses June. A log that cannot be written denies acting kinds. Unknown kinds ask |

### Where the Sentinel is called

Not wired yet: these files belong to other sessions.

| Where | Kind | Notes |
|---|---|---|
| `state.py` `_use_tool`: `search_memory` | `memory.read` | |
| `_use_tool`: `remember` | `memory.write` | `tainted` if the turn read outside text |
| `_use_tool`: `save_skill` | `skill.write` | |
| `_use_tool`: `write_file` | `file.write` | Show the script on any approval that runs it |
| `_use_tool`: `read_file`, `list_files` | `file.read`, `file.list` | |
| `state.py` `_run_command`, `commands.py` | `command.safe` or `command.run` | Check again inside the `run()` closure, after approval |
| `proposals.py` `_do`, before `action()` | the proposal's kind | The re-check; then `record` the result |
| `routes/proposals.py` `decide` | `record(..., approval=id, by=device name)` | `spent=` the cost; `may_spend` reads `sentinel.spent_today()` |
| `state.py` browser tools (`browser_open`, link follow, back) | `browser.navigate` | Ask after a page was read, for another host or any query |
| browser click, type, submit | `browser.click`, `browser.type`, `browser.submit` | Enforce inside `click_marked` and `type_marked` |
| `_sign_in`, `fill_login`; `passwords.py` | `browser.signin`; `secret.read` | |
| checkout hand-off and any click with a price | `browser.checkout` or `purchase`, with `cost` | |
| downloads, uploads, popups | `browser.download`, `browser.upload` | Denied or asked, never silent |
| `connect/tools.py` `remember`, `tell_june` | `memory.write`, `tainted=True`, source `mcp` | `ask_june`, `search_memory`, `read_page` are `memory.read` |
| MCP client (Claude brain branch) | `mcp.call` target `server/tool`; `mcp.connect` | Results are tainted |
| Connectors (`connectors.py`): `Connectors.connect`; `State._mcp_run` | `mcp.connect` target the connector id; `mcp.call` target `con_x/tool` | The same two kinds as any tool server. Sign-in is the first request to a service. Re-check in `run()` after approval, as for every tool |
| Claude brain / check-ins / worker loops | `model.background` | Before each unattended model call |
| `worker` jobs | `job.create` at creation; every step passes its own kind | A job's input decides `tainted` |
| mail, Messages send paths | `mail.send`, `message.send` | Always ask |
| `app.py` `create_app` | `app.state.sentinel = Sentinel.from_settings(...)` and `redact.install_log_redaction()` | Two lines |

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

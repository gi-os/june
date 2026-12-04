# June keeps herself working

**Status: design.** Two parts are built, each in its own pull request: `june selftest` (point 2, #159) and the brain watch (the model box, below, #172). The rest is a plan, with the build order at the end.

What the owner wants: June should just work. Things will break, and when they do she fixes herself, goes back to what worked, learns from it and says so in one message. The owner must never be out for the day, find June down, and have to go home and open a coding agent to ask why.

This page covers a Mac that runs June from a git checkout with the updater (`server/deploy/update.sh`, "On a Mac without Docker" in [`server/docs/deploy.md`](../server/docs/deploy.md)). A Mac set up with `install.sh` and `june setup` runs an installed copy that doesn't update itself, and Docker restarts June by compose's policy. Most rows below apply to all three.

## How June breaks today

| What breaks | How it is noticed today | What happens today |
|---|---|---|
| **An update passes the tests but won't start** (an import that only fails at start, a bad default, a missing file) | Partly: since 0.8.0 `update.sh` waits for June to answer `/healthz` after the restart and goes back if it doesn't, unless the new version has already started (it may have changed its data; then it stays and says so). A server that answers and then fails later is not caught. | launchd starts June again every 10 seconds, forever. June stays down until a later commit fixes it or someone rolls back by hand. |
| **An update starts but misbehaves** (turns fail, an approved command never wakes June again) | Not at all. `/healthz` says only that the process is up. | Stays broken until a later merge happens to fix it. This is the failure the owner has had since last night. |
| **Too many updates** | Not at all. | `main` took well over a hundred merges in a day, and the updater installs every one, so June restarts every 10 minutes. Each restart expires waiting approvals, marks running ones failed and drops open streams (`proposals.py`). The updater also runs the full test suite (about 1,600 tests) on the home server each time. |
| **A crash loop** (bad config value, unreadable `devices.json`, port taken, missing package) | Nothing counts the restarts. The log grows. | launchd's `KeepAlive` restarts June every 10 seconds, forever. |
| **The server is up, the model box is down** (off the network, asleep, the model server stopped) | `june doctor` (Brain line) and `/v1/status`, only if someone looks. `/healthz` stays green and the log shows no errors. | Each message waits up to 2 minutes for the model, then an open chat shows `unavailable`. With the app closed, nothing shows at all, and the message is never answered later. Check-ins and background work skip quietly. Nobody is told. See the worked case below. |
| **The model box is up, but cold or switching models** | Not at all. `june doctor` says the Brain is fine. | Many model servers keep one model loaded at a time. A request for the other one waits while it loads: about 30 s for a small model and about a minute for a large one, measured at home. The chat stream sends nothing in that time, so it looks like no answer. See the worked case below. |
| **The server is up, turns hang** (a lock never released, a wake that never comes, a stuck tool) | Not at all. `/healthz` still answers. Each model request has a 120-second limit and each command 60 seconds, but nothing watches a whole turn. | The chat waits forever. |
| **A state file can't be read** | A warning in the log, at best. | It depends on the file. An unreadable `devices.json` stops the server, so it crash-loops. An unreadable `proposals.json` starts empty, and the next save writes over it: the history is lost and the daily spending total resets. Bad lines in `chat.jsonl` and bad entries in `schedule.json` are skipped. |
| **A full disk** | `june doctor` only when not even a tiny file can be written. Nothing watches free space. | Saves fail one by one: an approval that can't be saved is refused, the chat log can't be appended, wiki commits fail. |
| **Expired sign-ins and keys** (Claude key, Bitwarden session, mail sign-in, Tailscale's node key, which expires after 180 days by default) | When June next uses it. `june doctor` checks the Claude key. | The feature fails at the moment it is used. A Tailscale key expiry cuts the phone off completely. |
| **The phone can't reach home** (home internet down, Tailscale off on either end, Mac asleep, tunnel down) | The app shows a connection error on each request. | Nothing says since when, or whose side the problem is on. |
| **App and server on different contract versions** | Nothing compares them. | A screen fails when it calls a route that is missing or has changed (404 or 422). |
| **June breaks herself** | Not at all. | Code: she edits a clone in her workspace and opens a pull request, which is safe until it is merged, and then it is the first row. But an approved command runs in a shell as the same user (until #127's sandbox), so an approved `git` or `sed` on the running copy works. A commit in the running copy makes `update.sh` stop updating for good ("has changes of its own"), said once in a log nobody reads. Config: a bad value stops the server at start, which is a crash loop. |
| **A reboot or power cut** | Not at all. | June runs as a LaunchAgent, which starts only when someone logs in. With FileVault on, the Mac waits at the unlock screen after a power cut, and nothing runs (June, Tailscale, ssh) until someone at home types the password. macOS can't unlock FileVault unattended, except for one planned restart (`sudo fdesetup authrestart`). Without `pmset autorestart 1` the Mac stays off. The GPU box needs the same: power on after a cut, the model server as a service, the model loaded at start. |
| **The policy file can't be read** (since the gate, #140: a name the Sentinel doesn't know, a typo in a verdict, bad JSON, or going back to a version that doesn't know a kind a newer one wrote there) | Only when June tries to do something: each tool line in chat says "June's policy file can't be read, so she does nothing, reading included, until it is fixed". `/healthz`, the model and chat all look fine, and nothing says so on its own. | June refuses every action, reading included: she answers in chat but can't look anything up, read mail or run a command. With #159 and #172, `june selftest` shows `!! Policy` with the reason and exits 2, since fixing the file is what helps, not an older version. The brain watch puts up its own Today card, "June can't act right now", and one chat line with the reason, apart from the model box card, then one line when the file reads again. |
| **The machine is overloaded** | Not at all. | Turns slow down and hit the 120-second model limit. The updater's tests time out, so the updater stays on the old version (today it tries again every 10 minutes; with #134 it never retries that release). |

### Worked case: the model box went away

What happened once at home: the model box dropped off the network overnight and stayed away about 13 hours. The server stayed up, `/healthz` answered and the log had no errors, so nothing looked wrong from outside. Three messages sent in that time got no reply, and nothing said why while the app was closed. When the box came back, `june doctor` said the Brain was fine, yet a five-letter message took 65 seconds to answer: the model server had the fast model loaded, and unloaded it to load the main one.

The brain watch (`server/src/june_server/brain_watch.py`, #172) has the server watch the box itself:

| Case | How it is noticed | What June does | What the owner sees |
|---|---|---|---|
| **The box is gone** | Every minute the server asks the model server for its models (`GET /models`, which loads nothing). No answer for 3 minutes counts. | Says so once, with the time the box last answered. The outage is kept in `<data_dir>/brain.json`, so a restart in the middle brings the card back and says nothing twice. | A Today card, "June can't think right now", and one line in chat: "i can't think right now: the model box hasn't answered since 4:02 am. i'll answer what you send once it's back". A push once #119 lands. |
| **A message while it's gone** | Once the owner has been told, the chat looks at the box before the turn (3 seconds at most). Before that, a request with no first word after 10 seconds makes the chat look. | Ends the turn at once instead of waiting 2 minutes, and keeps the message to answer later. | "The model box hasn't answered since 4:02 am. June will answer this when it's back." within seconds. |
| **The box is back** | The next look answers. | Loads the chat model with a one-token request, takes the card down, says so, then answers what was missed: oldest first, the last 3 at most, none older than a day, one at a time, each once. | "the model box is back. it was gone from 4:02 am to 5:17 pm. answering the 2 messages i missed", then each answer as its own message, starting `late reply to your 3:04 pm message: "…"`. |
| **Up, but slow to start** (a model loading, or the box switching models) | Each request June sends is timed to its first streamed piece, with the model it asked for. A first piece over 15 seconds right after the other model is a slow switch, kept for a week. | After 4 seconds with no first piece, the chat stream says why. It never sends a request just to keep a model warm: with one model loaded at a time, the two models would fight. Opening the chat loads the chat model, but only if the box last served the other one and nothing has used that one for 2 minutes (no call going on). | A line under the reply June is writing, "loading the model, about a minute" (or "waiting for the model box"), gone when the answer comes. `june doctor` and `june selftest` say "the first answer after a switch of models took up to 56 s (4 times in 7 days): the model server is unloading one model to load the other", with the fix: keep both models loaded on the model server, or set `fast_model` to the same model as `main_model`. |

Notes:

- The wait line goes out as a `tool` event, which every app already shows while a reply is written and drops when `done` replaces it, so no app change is needed. A `status` event of its own would be cleaner, and needs a `contract` pull request.
- On `main`, only calls and the "June (fast)" Desk agent use `fast_model`. Check-ins, the day page and background work use the main model (`light_brain`). 0.11 (#139) gives the fast model the check-ins (`role: fast`), which would make the box switch at every check-in. Whoever builds that should keep a check-in on the model the chat uses while a chat is active, or ask the owner to keep both loaded.
- With 0.11's queue, a late answer should become a turn in main's queue behind what the owner sends, rather than running next to it. The box's `since` and `fix` in `/status` can come from the watch, and `first_word_s` from its timings.

## The design in short

1. A **watchdog** that is not June: a small root-owned program with no model, which watches June and may only do a fixed list of things.
2. A **self-test** that checks June can do her job: the server answers, the state files read, the model answers, and one full chat turn runs a tool, raises an approval, takes the answer and carries on.
3. **Updates that can't strand her**: stage, test, switch, self-test, then keep it or go back by herself. State is snapshotted, and one version back can still read it.
4. **One message** when she breaks and recovers. The phone shows "June has been quiet since 2:02 pm" when home can't be reached.
5. **Rescue from the phone**, served by the watchdog and signed like approvals: restart, go back one version, safe mode, run doctor.
6. A **repair helper** with a fixed list of repairs. Everything else becomes a card. No model makes repair decisions.
7. June **never edits the copy she runs from**: her changes go out through the same updater and rollback as anyone's.
8. Every incident leaves a **record** and becomes a test or a doctor check. The same failure twice stops and asks.
9. **Drills**: tests that break her on purpose and check that she recovers and says so.
10. **Six steps**, starting with the self-test in the updater.

## 1. A supervisor that is not June

**Decision:** a separate program, `june-watchdog`. One Python file using only the standard library (no FastAPI, no shared virtualenv), installed root-owned, run by launchd as a LaunchDaemon (`/Library/LaunchDaemons/io.github.gi-os.june-watchdog.plist`). It never calls a model.

**Why:** anything inside June goes down with June. The crash loop and the approval that never woke her both left `/healthz` green, and a LaunchAgent June's own commands can `launchctl bootout` is no supervisor. A root daemon is one June can neither edit nor stop while she runs as the owner (today) or as her own user (`dedicated-user.sh`).

What it watches:

| What | How often | Counts as a problem when |
|---|---|---|
| June's service | every 30 s: `launchctl print` (pid, runs, last exit) | 3 starts in 5 minutes with a non-zero exit (a crash loop) |
| The server | every 30 s: `/healthz`, 2-second limit | no answer for 2 minutes |
| June's job | `june selftest` 2 minutes after any restart, then every 30 minutes | exit 1 |
| Turns | a heartbeat file the server writes every 30 s (`<data_dir>/run/heartbeat.json`: pid, version, open turns and the oldest one's start, waiting wakes) | a turn open over 15 minutes, or no heartbeat for 2 minutes while `/healthz` answers |
| Disk | every 5 minutes, the data folder's volume | under 5 GB or 5% free |
| The model box | the server watches it itself (the worked case above). The watchdog reads `brain.json` only while June is down | June can't say so herself: she's down too |
| Load | every minute | above 4 per core for 10 minutes: self-tests and updates wait |

What it may do, and nothing else: restart June's service, go back to the last good version, start safe mode, the repairs in point 6, run `june doctor` and `june selftest`, write an incident record, send the one message (point 4), and pause updates. It never runs a command that came from June or from the network, never edits code, and never deletes data.

It and the updater share one lock file (`~/.june/maintenance.lock`), so the watchdog doesn't "fix" a restart the updater is in the middle of.

The ladder for a crash loop:

1. launchd restarts June (it does already).
2. 3 crashes in 5 minutes, after a version or config change in the last 24 hours: go back to the last good version and the last good config, then self-test.
3. Still crashing on the last good version: restore any state file that won't parse from its newest snapshot (point 6), then self-test.
4. Still crashing: safe mode (point 3).
5. Safe mode crashes too: stop June's service and send the message. June is off and says why, rather than starting every 10 seconds.

Each step is in the incident record, and the owner gets one message at the end.

On Linux with a systemd user unit and no sudo, the watchdog falls back to a user unit, which June could stop. `june doctor` says so.

## 2. A real self-test

**Decision:** `june selftest`, built in the companion pull request. It runs five checks in order and exits 0 (all good), 1 (June herself is broken: going back may help) or 2 (something June needs is down, such as the model box: going back won't help).

| Check | What it does | Fails as |
|---|---|---|
| Config | Reads the settings the way the server does | 1 |
| Server | `/healthz` on the local address, waiting up to `--wait` seconds for a server that is starting | 1 |
| State | Parses every JSON state file at the top of the data folder, read-only, and names the ones that don't parse (never their contents). A bad line in a `.jsonl` log is a note, since the server skips those. | 1 |
| Policy | Reads `sentinel.json` the way the gate does. One it can't read stops June entirely, reading included, so it is named apart from the model. A pause is a note. | 2 |
| Model | Lists the models on the model server and checks the main one is there, then asks for a one-token answer. On Claude: a one-token message to the chat model. | 2 |
| Turn | A full chat turn on a throwaway copy of June (a temporary data folder, built-in defaults, nothing of the owner's), with a scripted model: June lists her workspace (a tool that runs at once), asks to run `touch selftest-ok` (an approval card), the self-test approves it, the file appears, and June carries on with a new message after the approval | 1 |

**Why the turn uses a scripted model:** the self-test is the updater's gate, and a gate that flips with the model's mood would roll back good code. The scripted turn tests June's code (routes, tools, approvals, the wake after an approval) every time, the same way. The model check tests the model on its own and exits 2, so the updater keeps a good version when only the model box is down. A turn on the real model, prompted to call the same tools, is a nightly drill rather than a gate (step 6).

Safe on a live server: the turn runs in its own temporary folder, with its own port-less app and a model on `127.0.0.1`, so it touches none of the owner's data and sends nothing. The model check sends one word to the owner's own model. The server check is a GET.

Today the turn check fails on `main`, at the last step: an approved command in chat never wakes June again (the bug the owner hit). That is correct, and it is why the updater must not use the self-test as its gate until the wake fix lands.

## 3. Updates that cannot strand her

**Decision:** releases only (#134), installed into a folder of their own, and switched with a link.

**Why:** going back must work with no network, no `git` and no `uv`, in a second. That rules out rebuilding the old version in place.

```
~/.june/releases/v0.6.1/      one clone per release, at its tag, with its own server/.venv
~/.june/releases/v0.6.2/
~/.june/current -> releases/v0.6.2      what launchd runs
~/.june/last-good -> releases/v0.6.1    the newest that passed the self-test after a switch
```

Each update:

1. **Stage.** A newer signed tag (#134's rules) goes into a new folder, with `uv sync --locked` and the tests there, under `nice`, while the live June keeps running. A test that fails is run once more on its own before the release counts as failed, because the machine may be loaded.
2. **Wait for a quiet moment.** In the update window (4 to 5 am by default), with no turn open and no approval waiting. If no quiet moment comes in that hour, try the next night.
3. **Snapshot.** Copy the data folder's state files (everything but the workspace, the wiki's git folder and browser profiles) into `<data_dir>/snapshots/<time>-<from>-<to>/`. On APFS that is `cp -c`, a clone that costs no space until the files change. Keep the last five.
4. **Switch.** Point `current` at the new folder and restart June.
5. **Self-test** from the new folder, `june selftest --wait 120`:
   - **0:** `last-good` moves to the new folder.
   - **2:** keep the new version, since the code passed everything it could test. Self-test again every 10 minutes, and send a message only if it is still 2 after 30 minutes.
   - **Anything else:** point `current` back at `last-good`. If the release raised the state version, restore the snapshot too. Restart, self-test again, mark the tag bad (it isn't tried again, only a newer tag is), and send one message. If the last good version fails too, the release wasn't the cause, and the watchdog's ladder takes over.

**How one version back still reads the state files.** Rules for the code, checked by a test:

- Readers ignore fields they don't know, and new fields have defaults. Stored models never use `extra="forbid"`.
- A field is renamed or removed over two releases: the first writes both the old and new name, the second drops the old one.
- The gate's policy file (`sentinel.json`) is state too, and stricter: a name the Sentinel doesn't know stops June entirely. So a release that adds a kind of action keeps it out of the policy file until the release after it, or the last good release would stop June the moment it's restored. `test_state_compat.py` loads a policy written by the new release with the previous release's Sentinel.
- A change that can't follow those rules (a new file format, a database schema change) raises `STATE_VERSION`, a number in the code, written to `<data_dir>/state-version` on first start. Going back across that change restores the snapshot, and the message says what since the switch was lost. Since the self-test runs right after the switch, that is minutes.
- `tests/test_state_compat.py` loads state files written by the previous release (kept in `docs/fixtures/state/`) with the current code, and `tools/release-check` loads the new release's files with the previous release's loaders.

**A crash loop goes back to last good, then to safe mode** (the ladder in point 1). Safe mode is `june-server --safe`: chat with the model and no tools (no commands, browser, tool servers, check-ins, background work or mail), `/v1/status` with `"mode": "safe"`, the paired devices, and nothing else. It reads only the config and `devices.json`, and writes only the chat log. The app shows a "Safe mode" banner.

## 4. Telling the owner

**Decision:** one message per incident: what broke, what she did, what is left. It arrives as a message from June in chat and as a push (#119), and an incident that changes later updates that message rather than sending another.

> I updated to 0.6.2 at 4:02 and approvals stopped working. I went back to 0.6.1 at 4:04, and everything works again. 0.6.2 is skipped until a newer release.

> I've been restarting since 3:10 because my settings file has a line I can't read. I went back to the last settings that worked, and I'm fine now. Look at `[checkins] start` when you can.

**Why one message:** a page of alerts is the thing people learn to ignore. The record (point 8) holds the details.

The watchdog sends the push itself, with its own read-only copy of the push key, so a June that is down can still say so.

**When home can't be reached at all,** the app keeps the time of the last request home answered, and the last status (version, mode). After 2 minutes of failures, every screen shows a banner, "June has been quiet since 2:02 pm", with the likely reason when the app can tell: "Your phone is offline", or "Tailscale is off on this phone", or else "Home isn't answering". The banner has a Rescue button (point 5). This is app-only and needs no contract change.

**An outside heartbeat** (the watchdog sends an empty request every 5 minutes to a dead-man's switch, which notifies the owner when they stop) is the only way to hear about a power or internet cut before opening the app. It carries no data, but whoever runs the switch learns the home address and when home is up. **Recommendation: off by default.** The "quiet since" banner covers most of the need at no cost. If the owner wants it, point it at their own rented machine ([own-cloud.md](../server/docs/own-cloud.md)) rather than a third-party service.

## 5. Recovery from the phone

**Decision:** the watchdog serves four actions on its own port (`127.0.0.1:8788`, published with `tailscale serve --bg --https=8443 8788`, or a second tunnel hostname). Every request is signed by the phone's key, the same way as approvals in contract 0.10 (#124).

| Action | Does | Key |
|---|---|---|
| `GET /rescue/status` | June's state, version, mode, the open incident, and the last self-test's result | `tap` |
| `POST /rescue/restart` | Restart June's service | `auth` |
| `POST /rescue/previous` | Go back one version (to `last-good`, or the release before `current`) | `auth` |
| `POST /rescue/safe` | Safe mode, and `POST /rescue/resume` leaves it | `auth` |
| `POST /rescue/doctor` | Runs `june doctor` and `june selftest`, and returns their lines | `auth` |

**Why the watchdog serves it:** it has to work when the server is the thing that is down. **Why signed, not a token:** a device token alone must never be enough to roll back the server. Each request carries `device_id`, `nonce`, `at` (within 5 minutes) and the signature over the body. The watchdog keeps its own copy of the paired devices' public keys, refreshed when `devices.json` changes and parses, so a broken `devices.json` can't lock the owner out. One action per 30 seconds, and nonces are never reused. These routes go into `docs/api.md` as a "Rescue" section, in a `contract` pull request.

## 6. A repair helper

**Decision:** the repairs are a fixed table inside the watchdog, chosen by which check failed. No model makes a repair decision.

**Why:** the model is often the thing that's down, and a repair that depends on what a model decides is a repair that can do anything.

It reads `june doctor` and `june selftest` output, the last 200 lines of `june-server.log` and `june-update.log`, `june trace` for the failing turn (ids and timings only), the heartbeat, launchd's state, and `git log` between `last-good` and `current`. Anything that goes into a message is run through `redact.py` first.

| Repair | When | Limit |
|---|---|---|
| Restart June's service | No `/healthz` for 2 minutes, a turn open over 15 minutes, a stale heartbeat | 3 an hour |
| Go back to the last good version | Self-test exit 1, or a crash loop, after a version change | Once per version |
| Restore the last good config | A crash loop starting within an hour of a config change | Once per change |
| Restore a state file from its newest snapshot | The file doesn't parse | Once per file per day. The bad file is kept as `<name>.bad-<time>` |
| Clear a stale lock | A lock file (`devices.lock`, `audit.lock`, the wiki's `.git/index.lock`) older than 10 minutes whose holder is gone | |
| Free cache space | Under 5 GB free | `uv cache prune`, old Playwright browsers, June's `tmp/`, logs over 50 MB. Never data, the workspace, or snapshots newer than the last good version |
| Safe mode | The above didn't help | |

Everything else becomes a card, or the message when June is down: renewing a key or a sign-in, the model box, a disk still full after the cleanup, a restore that would lose newer data, and anything that needs a code change.

The message is plain lines from the checks. When the local model answers, it may write the summary sentence, and it never chooses a repair. A cloud model never sees logs, since they can hold personal data.

## 7. June never edits the copy she runs from

**Decision:** a change to June is a branch in her workspace, a pull request, a merge, a release, and then the same stage, switch, self-test and rollback as any other release. Nothing she does reaches the running copy directly.

**Why:** a change that skips the updater also skips its rollback, and a commit in the running copy freezes the updater for good.

What has to change:

- **The running copy moves out of reach:** to `~/.june/releases/`, owned by the owner's account (or root), and not writable by June's user once `dedicated-user.sh` is in use.
- **`commands.py`:**
  - `Commands` gets a list of protected paths: the running code (`Path(june_server.__file__)` and `sys.prefix`), the config file, `~/.june/`, the data folder's state files and `secrets/`.
  - The server refuses to start, and `june doctor` fails, when the workspace contains a protected path or is inside one.
  - An approved command that names a protected path, `launchctl`, `systemctl`, `june-server`, or `uv tool install` gets the `auth` tier and a "Changes June herself" line on its card.
  - With #127's sandbox, the protected paths are also blocked for writing. That is the real fence, and the card line is for the owner's eyes.
  - Local git in the workspace (`SAFE_GIT`) stays as it is.
- **The change-my-code skill:**
  - Step 6 adds `uv run june selftest --no-server --no-model` in `june/server`, so the branch's own code runs a full turn before the pull request.
  - The last line becomes: "Once it's merged, it goes out with the next release. The home server tests it, switches, runs the self-test, and goes back by itself if it fails. Never restart yourself, run `uv sync`, or touch `~/.june` or the config to try a change live."
  - A new line: "To change your own settings, ask with a settings card, never by editing the config file."
- **Config:** the server writes its config only through `june setup` or an approved settings proposal (`policy.change` in 0.10). Before writing, it loads the new file the way the server would. After the next passing self-test it keeps a copy as `june.local.toml.last-good`, which the watchdog restores on a crash loop.

## 8. Learning

**Decision:** each incident leaves a short record in `~/.june/incidents/` (written by the watchdog, readable by June):

```jsonc
{ "id": "inc_2026-12-02_0402", "started": "…", "ended": "…", "version": "0.6.2",
  "broke": { "check": "selftest.turn", "said": "an approved command didn't wake June" },
  "noticed_by": "updater",          // watchdog | selftest | updater | owner
  "tried": [ { "repair": "previous", "at": "…", "worked": true } ],
  "left": "0.6.2 skipped", "told": "…" }
```

No message text, no personal data, only check names and one line each.

**Each incident becomes a test or a doctor check.** If no check covers what broke, the message says "No test covers this yet", and a card offers to open an issue with the redacted record. The owner sees the exact text before anything leaves home. The drill or doctor check that comes out of it is ordinary work for the agent that owns the folder.

**The same failure twice stops the automatic attempts.** The key is the check plus the repair. If the same key fails again, either right away or within 24 hours of the same repair, the watchdog stops trying it and asks. Two bad releases in a row pause updates and ask. Both clear when the owner answers, or when a newer version installs.

**Why:** a fix that doesn't hold, repeated, is the "reboot and it stays broken" loop the owner already lived through with another agent.

## 9. Proving it

**Decision:** drills, in `server/tests/drills/`. Each drill runs a real `june-server` on a temporary port and folder with the fake model server, under a small stand-in for launchd (restart with a throttle) and the watchdog on a fake clock. Each one breaks June on purpose and checks that she recovers and says so:

1. **Kill the server mid-turn** (a slow model, `SIGKILL` during the stream). She restarts and the self-test passes. The waiting approval reads "June restarted before this was decided". There is one incident and one message.
2. **Corrupt `proposals.json`** (cut off mid-file). The self-test exits 1 on State. The watchdog restores it from the snapshot and keeps the bad copy. The message names the file and the snapshot's time.
3. **Ship a version that passes the unit tests and fails at start** (two release folders, where the second's `create_app` raises). The updater switches, the self-test fails, she goes back to the first, the tag is marked bad, and the message names both versions. A variant that starts fine but whose turns fail ends the same way.
4. **Take the model away.** The self-test exits 2, nothing rolls back, and one message comes after 30 minutes. When the model is back, a second message says so.
5. **A crash loop on the last good version** (unreadable `devices.json`). It is restored from the snapshot. With no snapshot, she goes to safe mode, and safe mode answers chat with no tools.
6. **A full disk** (a fake free-space reading). The cache is freed. If the disk is still full, a card.
7. **The same failure twice.** The second time she asks instead of trying again.

CI runs drills 1 to 4 on Linux. The owner can run `june drill` on the real machine once a month. It does drills 1 and 4 against the live install, in the update window, and says what happened.

## 10. Build plan

Most pain prevented first. Each step is one pull request.

| # | Step | Files | Waits for |
|---|---|---|---|
| 1 | **`june selftest`** (the companion pull request) | `server/src/june_server/selftest.py`, `cli.py`, `server/tests/test_selftest.py` | Nothing. Its turn check passes once the wake fix lands. |
| 1b | **The brain watch** (built): the model box gone and back, a slow first word, what was missed answered late, and a policy file that stops June told apart from all that | `brain_watch.py`, a hook in `brain.py`, 5 lines in `state.py`, `routes/chat.py`, `doctor.py`, `selftest.py`, `server/tests/test_brain_watch.py` | Nothing. The push waits for #119. |
| 2 | **The updater runs the self-test after restart and goes back on failure.** It doesn't restart with a turn open or an approval waiting, and updates only in the update window. | `server/deploy/update.sh`, `server/tests/test_signed_updates.py`, `server/docs/deploy.md` | #134 (it owns `update.sh`), step 1, and the wake fix |
| 3 | **Watchdog, first version:** crash-loop ladder back to the updater's last good commit, heartbeat, incidents, the repeat rule, the message (a chat message on the next start, then a push) | `server/watchdog/june_watchdog.py`, `server/deploy/watchdog.example.plist`, `server/deploy/install-watchdog.sh`, a heartbeat in `state.py`, `server/tests/test_watchdog.py` | Step 1. The push waits for #119. |
| 4 | **Release folders, snapshots, safe mode:** the updater switches folders, `STATE_VERSION`, `june-server --safe`, the state-compat test, drills 3 and 5 | `update.sh`, `cli.py`, `app.py`, `server/tests/test_state_compat.py`, `server/tests/drills/` | Step 2. `"mode": "safe"` in `/status` needs a `contract` pull request. |
| 5 | **Phone:** the "quiet since" banner (app only), the rescue routes on the watchdog, and the Rescue screen | `docs/api.md` (contract), `server/watchdog/`, `ios/` | #124 and #145 (signing) |
| 6 | **The fence and the repairs:** protected paths in `commands.py`, the skill's text, the last good config, the repair table, the remaining drills, `june drill` | `commands.py`, `bundled_skills/change-my-code/SKILL.md`, `server/watchdog/`, `server/tests/drills/` | #127 (the sandbox) |

## Open questions

The recommendation is listed first in each.

1. **What gets installed, and when?** Signed releases only (#134), between 4 and 5 am, never with a turn open or an approval waiting. The alternative is every merge to `main`, as today.
2. **Who runs the watchdog?** Root, as a LaunchDaemon. The alternative is the owner's own account, but then June can stop it while she runs as the owner.
3. **FileVault after a power cut?** Keep it on and accept that someone at home types the password once, with `pmset autorestart 1` and a small UPS so short cuts don't count. The alternative is to turn it off, which leaves June's data unencrypted on disk.
4. **An outside heartbeat?** Off. Second choice: on, pointed at the owner's own rented machine. Last: a third-party dead-man's switch.
5. **Who writes the summary in a repair message?** The local model when it answers, else plain check lines. Never a cloud model.
6. **Safe mode's chat?** The local model with no tools. The alternative is Claude, when the config uses Claude.
7. **Going back across a state change loses what happened since the switch** (minutes). Accept it. The alternative is that no release may change a state format without the two-release plan.
8. **An incident with no test?** June drafts an issue on a card for the owner to approve. The alternative is that incident records never leave home.
9. **Answer what was missed while the model box was gone?** Yes: the last 3 messages, none older than a day, each marked late. The alternative is one line saying how many were missed, and the owner asks again.

## What you can do today, by hand

Until the steps above land, these stop a broken update from stranding you:

1. **Stop the updater.** It installs every merge to `main` and restarts June each time.

   ```bash
   launchctl bootout gui/$(id -u)/io.github.gi-os.june-update
   ```

2. **Go back to a version that worked.** Pick a commit from `git log` in the checkout June runs from, then:

   ```bash
   cd ~/code/june && git checkout <commit> && cd server && uv sync
   ```

   ```bash
   launchctl kickstart -k gui/$(id -u)/io.github.gi-os.june-server
   ```

3. **Check her job, not just the process.** Run `june doctor`, and `june selftest` once it is merged. To spot a crash loop, see whether `runs` climbs:

   ```bash
   launchctl print gui/$(id -u)/io.github.gi-os.june-server | grep -E 'runs|last exit'
   ```

4. **Make the Mac come back after a power cut,** and keep it awake:

   ```bash
   sudo pmset -a autorestart 1 sleep 0
   ```

5. **Leave yourself a way in from the phone before you go out.** Turn on Remote Login on the home Mac (System Settings, General, Sharing) and keep an SSH app on the phone, which reaches the Mac over Tailscale. Then steps 1 and 2 work from anywhere.
6. **Switch updates back on** when you want them, with the `launchctl bootstrap` line in `server/docs/deploy.md`. Once #134 merges, updates come only from signed releases.

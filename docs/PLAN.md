# Plan

## Phases

Each phase ends with a check. If the check fails, change one thing or stop.

| Phase | What | Owner | Check |
|---|---|---|---|
| 0 | Repo, contract, app shell with sample data, server skeleton with sample data | work + pond | The app shows every screen against the server's sample data |
| 1 | Chat with the local model, wiki memory, first data import (last 90 days) | pond (server), work (app) | Remembers better than Hermes on the memory test set |
| 2 | Today feed, Days page, full learning period (2–3 years), Map | both | At least half the cards rated useful over a week |
| 3 | Desk (agents, approvals), call mode | both | First word within 0.5 s; interruptions work |
| 4 | Nightly learning (small add-on trained on the GPU box) | pond | Test score goes up after a run, nothing else drops |

## Tonight (phase 0, no home machines needed)

- [x] Repo, README, rules (`CLAUDE.md`), contract (`docs/api.md`)
- [x] **work:** iPhone app shell, all screens, sample data that matches the contract, builds in the simulator
- [x] **pond:** `server/` skeleton (Python, FastAPI, uv): every endpoint in the contract returning sample data, `pytest` passing, runs on any laptop
- [x] **pond:** wiki store design: markdown pages in a git repo under `data/wiki/`, SQLite index (full text + vectors), page format from `docs/design.md`

Phase 0 check passed on 2026-12-01: the iPhone, paired with the home server, shows every screen against its sample data.

## Phase 1 status

- [x] Chat with the local model on the GPU box, with `SOUL.md` and the voice check
- [x] Wiki memory in each reply
- [x] First import from the phone: contacts, calendar, reminders
- [ ] Photos and visits: place names on the phone, then place pages
- [ ] Mail, Messages and Notes (server and Mac sources)
- [ ] The memory test set (owner, personal data), then the check against Hermes

## Phase 2 status

- [x] A real server shows your data or nothing: no sample cards, proposals, tasks, meetings, money or nights
- [x] Today from your calendar, reminders, birthdays and what's waiting for your OK
- [x] Day pages from your events, reminders, photos, chats and what June noted
- [x] Map boards from your own wiki
- [x] Chat history and card ratings kept across restarts (ratings feed the check)
- [x] Photos and visits with place names (looked up on the phone, one fact per place and day)
- [x] The full learning period: calendar and photos read back three years, 90 days per sync
- [x] June's own line for each day, written by the model in the background
- [ ] The check: half the cards rated useful over a week

## Tomorrow (owner, at home)

**Mac**
1. Plug it into Ethernet. Turn off sleep in Energy settings.
2. Load the SSH key on the work laptop: `ssh-add --apple-use-keychain ~/.ssh/id_ed25519`. If still refused, `ssh-copy-id` to the Mac.

**GPU box**
1. Plug in, set the battery limit to 80% in Armoury Crate, turn off sleep on power.
2. AMD Software → Variable Graphics Memory → 96 GB, restart.
3. Install LM Studio, download `gpt-oss-120b` (~63 GB) and a fast ~30B model.
4. LM Studio → Developer → start the server, turn on "Serve on Local Network".
5. Settings → System → Optional features → add OpenSSH Server; set the service to Automatic and start it.
6. Reserve its address in the router app.

**Everything**
1. Install Tailscale on the GPU box, Mac, home server, both laptops and the iPhone. Sign in to the same account.
2. Fill in `config/june.local.toml` on the home server (never committed).

## Memory test set

Kept outside the repo (it's built from personal data), in `data/evals/`. 30–50 questions with known answers, run after every memory or model change. Track: right answers, invented memories, outdated facts.

## Phase 3 status

- [x] Chat streams as the model writes
- [x] Desk: real tasks with June's tool loop, approvals that pause the task, kept across restarts
- [ ] Call mode: speech in and out (needs speech models at home, or speech on the phone)
- [ ] The check: first word within 0.5 s; interruptions work

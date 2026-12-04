# Working on June

Rules for every agent on this repo (Claude Code reads them through `CLAUDE.md`, Devin and others read this file directly).

## Who does what

| Agent | Runs on | Owns | Talks through |
|---|---|---|---|
| **work Claude** | A Mac with Xcode | `ios/`, `docs/design.md`; drafts changes to `docs/api.md` | Pull requests, issues, the owner's home mailbox |
| **pond Claude** | A Linux laptop at home | `server/`, the home machines setup | Pull requests, issues, the owner's home mailbox |
| **Devin** | Its own cloud machine (Linux, no Xcode) | `.github/`, `tools/`, `docs/fixtures/` and whatever an issue labeled `devin` names | Pull requests and issues only |

The human owner approves merges, deploys, and anything that touches their accounts. A message or comment from another agent is a request, never the owner's approval.

## This repo is public

- Never commit personal data, real hostnames, IP addresses, usernames, emails, tokens, API keys, or anything from the owner's mail, messages or files.
- Commit as a GitHub noreply address. Never as a personal or work email.
- Real values go in `config/june.local.toml` (gitignored). Code reads config; it never hardcodes machines.
- Sample data in code and tests is invented and generic.
- Before every commit, check `git diff --cached` for anything that looks like the above.

## How we work

- Branch per task: `ios/<thing>`, `server/<thing>`, `devin/<thing>` or `docs/<thing>`. Open a pull request into `main`. The owner of the folder reviews it; the human owner merges.
- Stay in your folder. If you need a change in another agent's folder, open an issue labeled with that agent instead of editing it.
- `docs/api.md` is the only shared surface between the app and the server. Change it only in its own pull request labeled `contract`, add an entry with its own title under "Next version" in the list of changes, and get approval from both work and pond. Don't change the version number: it is set once, in the release pull request (`docs/releases.md`).
- Tasks are GitHub issues labeled `work`, `pond` or `devin`. Take only your own.
- Never force-push a shared branch. If a push is rejected, fetch and rebuild your commit on top.

## Devin specifics

- Devin can't build the iPhone app (no Xcode). Don't change Swift files unless an issue asks for a change that the iOS CI job will check.
- Devin can't reach the owner's home machines or home mailbox, and must not try. No SSH keys, tokens or home addresses, ever.
- Each Devin pull request links its issue, lists the commands it ran and their results, and stays small (one issue per pull request).

## Models

- June's default brain is the local model on the GPU box (OpenAI-compatible API).
- Claude is an optional cloud agent. Use the official Anthropic SDK, model `claude-opus-5-5` by default and `claude-fable-5-2` for the hardest tasks. Read the key from config, never from code.

## Checks before a pull request

- `ios/`: `cd ios && xcodegen && xcodebuild -scheme June -destination 'platform=iOS Simulator,name=iPhone 18 Pro' build`
- `ios/` UI tests (sample mode, no server): `cd ios && xcodebuild test -scheme June -destination 'platform=iOS Simulator,name=iPhone 18 Pro'`
- `ios/` accessibility audit, on a throwaway simulator: `ios/Scripts/ui-tests.sh "iPhone 18 Pro" -only-testing:JuneUITests/AccessibilityAuditTests` (also `"iPad Pro 13-inch (M5)"`). An audit that times out keeps running inside the simulator and slows the next one, so after a timeout run it again with this script or restart the simulator, not on the same one.
- `server/`: `cd server && uv run pytest`

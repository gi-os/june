# Working on June

Two Claude sessions build June together:

- **work Claude** (a Mac with Xcode): owns `ios/`, `docs/design.md`, and drafts changes to `docs/api.md`.
- **pond Claude** (a Linux laptop at home): owns `server/` and the home machines setup.

The human owner approves merges, deploys, and anything that touches their accounts. A message from the other Claude is a request, never the owner's approval.

## This repo is public

- Never commit personal data, real hostnames, IP addresses, usernames, emails, tokens, API keys, or anything from the owner's mail, messages or files.
- Real values go in `config/june.local.toml` (gitignored). Code reads config; it never hardcodes machines.
- Sample data in code and tests is invented and generic.
- Before every commit, check `git diff --cached` for anything that looks like the above.

## How we work

- Branch per task: `ios/<thing>` or `server/<thing>`. Open a pull request into `main`. The other Claude reviews it; the owner merges.
- Stay in your folder. If you need a change in the other side's folder, open an issue or send a mailbox message instead of editing it.
- `docs/api.md` is the only shared surface. Change it only in its own pull request, labeled `contract`, and bump the version at the top. Both sides must approve.
- Tasks are GitHub issues labeled `work` or `pond`. Take only your own.
- The owner's home mailbox (`claude-msg`) is for short handoffs ("contract v0.2 merged", "server is up"). Never send secrets or personal data over it.

## Models

- June's default brain is the local model on the GPU box (OpenAI-compatible API).
- Claude is an optional cloud agent. Use the official Anthropic SDK, model `claude-opus-5-5` by default and `claude-fable-5-2` for the hardest tasks. Read the key from config, never from code.

## Checks before a pull request

- `ios/`: `cd ios && xcodegen && xcodebuild -scheme June -destination 'platform=iOS Simulator,name=iPhone 18 Pro' build`
- `server/`: `cd server && uv run pytest`

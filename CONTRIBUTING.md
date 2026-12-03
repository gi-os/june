# Contributing to June

Thanks for helping. June is public, runs on people's own machines and can act for them, so changes are reviewed with care. The owner merges.

Start with [AGENTS.md](AGENTS.md). It holds the working rules, and they apply to people too.

## How to contribute

1. Open an issue first for anything bigger than a small fix, so we can agree on it before you spend time.
2. Fork the repository and branch from `main`. Name the branch for the area: `ios/<thing>`, `server/<thing>` or `docs/<thing>`.
3. Make one change per pull request, and keep it small.
4. Run the checks for the folder you changed, from [AGENTS.md](AGENTS.md):
   - `server/`: `cd server && uv run pytest`
   - `ios/`: `cd ios && xcodegen && xcodebuild -scheme June -destination 'platform=iOS Simulator,name=iPhone 18 Pro' build`, and the UI tests in the same file when you changed the screens
   - Any change: `tools/privacy-check` (see below)
5. Open a pull request into `main`. Say what changed and why, and which commands you ran with their results.
6. Be ready to change it after review. Don't force-push over someone else's branch.

`docs/api.md` is the contract between the app and the server. Change it only in its own pull request, labeled `contract`, with the version at the top bumped. Pull requests that touch the gate, approvals, secrets or the updater get the `security` label, and the owner reviews them.

## Sign your commits

Every commit needs a sign-off line, which says you wrote the change or have the right to submit it under the project's license (the [Developer Certificate of Origin](https://developercertificate.org/)). Add it with `-s`:

```bash
git commit -s -m "Fix the pairing code check"
```

That adds `Signed-off-by: Your Name <your-noreply@users.noreply.github.com>` to the message. Use a GitHub noreply address, not a personal one (see the next section).

## Licenses

Your contribution is licensed like the rest of the repository: code under the [Apache License 2.0](LICENSE), and `docs/`, README files and `SOUL.md` under [CC BY 4.0](LICENSE-docs).

## This repository is public

- Never commit personal data, real hostnames, IP addresses, usernames, emails, tokens, API keys, or anything from someone's mail, messages or files.
- Commit with a GitHub noreply address, never a personal or work email. In GitHub's email settings, turn on "Keep my email addresses private" and use the address it shows.
- Real values go in `config/june.local.toml`, which is gitignored. Code reads config and never hardcodes a machine.
- Sample data in code and tests must be invented and generic.
- Before every commit, read `git diff --cached` for anything like the above. `tools/privacy-check` looks for it, and `tools/install-hooks` runs it before each push. CI runs it on every pull request.

## Reporting a security problem

Don't use an issue or pull request. See [SECURITY.md](SECURITY.md).

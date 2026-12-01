# Devin on June

Devin is the third agent on this repo. It reviews every pull request (Devin Review) and takes small tasks from issues labeled `devin`. Its rules are in [AGENTS.md](../AGENTS.md).

## One-time setup (owner, in app.devin.ai)

1. **Repository access:** make sure the Devin GitHub app can see `gi-os/june`.
2. **Machine setup** for this repo: install `uv` and Python 3.12. When `server/` exists, run `cd server && uv sync` so tests are ready. Nothing for iOS: Devin runs on Linux.
3. **Starting tasks**, pick one:
   - **Simplest:** comment `/devin <task>` on any pull request, for example `/devin fix the failing privacy check`.
   - **From issues:** add an automation that starts a session when an issue comment starts with `/devin`, then comment `/devin take this` on an issue labeled `devin`.
   - **By label:** a GitHub Actions workflow that starts a session when the `devin` label is added. It needs a Devin API key saved as a repository secret named `DEVIN_API_KEY` (add it yourself in GitHub settings; never paste it in a chat).
4. **Review settings:** Devin Review hides some findings by default. Lower the threshold in Review settings if you want every finding posted on the pull request.

## What Devin works on

| Good fit | Not a fit |
|---|---|
| CI workflows in `.github/` | iPhone screens (needs Xcode) |
| The privacy check that guards this public repo | Anything on the home machines |
| Shared test data in `docs/fixtures/` (with a `contract` label) | Changing `docs/api.md` on its own |
| Small, well-described bugs found in review | Big features or design decisions |

## Writing a `devin` issue

- One outcome per issue, with "Done when" checks Devin can run itself.
- Name the folders it may touch.
- Say who reviews it: work Claude for `ios/`, pond Claude for `server/`, the owner for `.github/` and `tools/`.

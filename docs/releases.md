# Releases

A June release is a **signed tag** named `v1.2.3` on a commit of `main`. It is the only thing a home server installs on its own (see "Signed updates" in [`server/docs/deploy.md`](../server/docs/deploy.md)). This page is for the owner: which number a release gets, what must be true first, how to sign and push it, and how to take a bad one back.

Cutting a release takes four steps, from your own computer:

1. Merge a small release pull request (the version, the changelog, the contract's number when the contract changed, and the app catalog's signature when the catalog changed).
2. Run `tools/release-check`.
3. Sign and push the tag with the commands it prints.
4. Read the draft release GitHub makes, and publish it.

## The number

There is **one release number for the whole repository**: `MAJOR.MINOR.PATCH`, and the tag is that number with a `v` in front.

- **Plain digits only.** No `-rc1`, no `+build`. The updater picks the newest `v*` tag by sorting the names, and `v0.7.0-rc1` sorts above `v0.7.0`.
- **The server's version is the release number.** It is written in three places that must say the same thing: `version` in `server/pyproject.toml`, `__version__` in `server/src/june_server/__init__.py`, and the `june-server` entry in `server/uv.lock` (`uv lock` updates that one). The server reports it at `GET /status`, so the number you tag is the number the phone shows.
- **The contract has its own number** (the first line of `docs/api.md`, and `CONTRACT_VERSION` in the server). It moves once for each release, in the release pull request (see "Set the contract's number" below). Each release says which contract it speaks. A release that changes the contract in a way the app can't ignore needs a new minor number (or a major one after 1.0).
- **The iPhone app has its own number** too: `MARKETING_VERSION` in `ios/Config/June.xcconfig`, and a build number from `ios/release.sh`. It is not a release tag, and `tools/release-check` shows it but doesn't check it. App and server are matched by the contract version, not by the release number.
- **Which number to pick.** Before 1.0: a new feature or a contract change raises the minor number (`0.6.0` to `0.7.0`), a fix raises the patch number (`0.6.0` to `0.6.1`). June is 1.0.0 when you decide it is ready for other people. Never reuse a number, and never go down: home servers only move forward.

### The first tag is `v0.6.0`

The server code already says `0.6.0` (that is what `GET /status` returns today), while `server/pyproject.toml` and `server/uv.lock` still say `0.5.0`. Tagging `v0.6.0` keeps the one number the running code already reports. A tag like `v0.1.0` would send a server that says 0.6.0 to a "release" that says 0.1.0, which reads like a downgrade, and `v0.5.0` would need the code changed to match.

So the release pull request for 0.6.0 does these small things:

1. Sets `version = "0.6.0"` in `server/pyproject.toml`.
2. Runs `uv lock` in `server/` so the lock says 0.6.0.
3. Adds `tools/release-privacy-since` with the privacy cutoff you accept for the first release (see below).
4. Renames `## Unreleased` in `CHANGELOG.md` to `## 0.6.0 (date)` and adds a new empty `## Unreleased` above it.

`server/` belongs to pond, so that pull request can be one from pond, or one you approve as the owner. After the first release is out, also change the line in [`SECURITY.md`](../SECURITY.md) that says June has no releases yet, so it says which versions get fixes. How to report a problem in a release is in that file, and how to send a change is in [`CONTRIBUTING.md`](../CONTRIBUTING.md).

## Set the contract's number

Between releases, a pull request that changes the contract (`docs/api.md`, labeled `contract`) adds an entry with its own title under "### Next version" in the list of changes at the end of that file, and leaves the number alone. So several of them can land in any order.

When that list has entries, the release pull request gives them their number, the next one after the number at the top of `docs/api.md`. It changes six places, together:

1. The first line of `docs/api.md`: `**Version 0.NN**`.
2. The `/status` row in the table of routes in `docs/api.md`: `"contract": "0.NN"`.
3. The heading "### Next version (...)" in the list of changes becomes `### 0.NN`. Put a new, empty "### Next version (the number is set at the release)" heading above it, for the entries that come next.
4. `CONTRACT_VERSION` in `server/src/june_server/__init__.py`.
5. `VERSION` in `server/tests/contract.py`.
6. The number the upgrade test expects from `/status`, in `server/tests/e2e/test_upgrade.py`. A plain `uv run pytest` skips that folder, so only the `e2e` job would tell you.

To find a place this list misses, search for the old number: `git grep -n -F '0.NN' -- docs/api.md server/src server/tests tools`.

The text of `docs/api.md` also names the number without writing it: an entry written between releases says "new in the next contract version" (or "joined in", or "before"). Give each of those the number too ("new in 0.NN"), so that the words don't point at the release after this one. The comments in `server/tests/contract.py` say it too. Find them all with `git grep -n -i 'next contract version' -- docs/api.md server ios tools`. After the change, that search finds nothing.

A contract pull request that was written before the release has its entry under the old heading. After the release it moves the entry under the new "Next version" heading when it merges `main`; a merge can leave it under `### 0.NN` without a clash, so look.

Label that pull request `contract` too, and get the server side's approval: it touches `server/`. `tools/release-check` refuses a release where the number in `docs/api.md` and the server's differ. With no entries under "Next version", skip this.

## Sign the app catalog

The apps that come with June are listed in `server/src/june_server/app_catalog/index.toml`. A home server uses that list only when the file next to it, `index.toml.sig`, is a signature from the release key. With no signature, or one that no longer fits, the catalog counts as empty and `june app catalog` says why. The signature is a file in the repository, so it goes into the release pull request, before the tag.

Sign when `index.toml` changed since the last release or has no signature yet, and sign last: any later change to `index.toml`, even to a comment, makes the signature wrong.

On the release branch, on your own computer:

```bash
ssh-keygen -Y sign -f ~/.ssh/june_release -n june-catalog server/src/june_server/app_catalog/index.toml
```

```bash
ssh-keygen -Y verify -f <your copy of allowed_signers> -I <the name on its line> -n june-catalog -s server/src/june_server/app_catalog/index.toml.sig < server/src/june_server/app_catalog/index.toml
```

The first writes `index.toml.sig`; if it asks to write over an old one, answer `y`. The second must say `Good "june-catalog" signature`. Then commit `index.toml.sig` to the release pull request.

- **The signer line must allow it.** It reads `namespaces="git,june-catalog"`, in your copy and on each home server ("Signed updates" in [`server/docs/deploy.md`](../server/docs/deploy.md)). A home server whose line says only `namespaces="git"` still takes the tags, and its catalog stays empty until you change the line.
- **Check again on `main`.** `tools/release-check` doesn't look at this signature yet ([#839](https://github.com/gi-os/june/issues/839)). After the release pull request is merged, run the second command once more before you tag.

## Before you tag

Merge the release pull request, switch to `main`, pull, and run:

```bash
tools/release-check
```

It reads the repository and prints one line per check. It never tags, never pushes and never touches a key. It stops with "Not ready" if any line starts with ✗. What it checks:

| Check | Why |
|---|---|
| The tree is clean, you are on `main`, and `main` is exactly where GitHub's `main` is | You release what is merged and reviewed, nothing from your desk. |
| The tag doesn't exist here or on GitHub, and is higher than the newest `v*` tag | A published tag is never reused, and home servers only move forward. |
| The server version is the same in `pyproject.toml`, `__init__.py` and `uv.lock`; the contract version is the same in `docs/api.md` and the server | One number, no drift. |
| `CHANGELOG.md` has a `## X.Y.Z` section | The release notes start from it. |
| `uv lock --check` passes | `uv sync --locked` on the home server stops if the lock doesn't match `pyproject.toml`. |
| `tools/check-fixtures` passes | The sample responses still match the contract. |
| `tools/privacy-check` is clean since the last release | The repository is public. |
| The injection suite passes (`server/tests/injection`; some cases are marked as known gaps and don't fail the run) | The agent can't be talked into things by what it reads. |
| CI is green on this commit: every workflow, and every job of CI except the iPhone ones (`ios`, `ios-ui`), which only warn | A release is what the home server installs, and it doesn't install the app; the iPhone jobs wait for GitHub's few macOS machines. Needs the `gh` command; without it the line is a warning and you look at the Actions page yourself. |

Options: `--offline` compares with your last `git fetch` instead of asking GitHub, and `--privacy-since REV` sets where the privacy scan starts.

**First release only.** With no earlier tag, the privacy scan starts at the commit that added the checker, because pull requests weren't scanned before that. Today that range still reports two commits (`28ba16a` and `6a30e70`) with a personal committer email. They are already on `main` and can't be changed without rewriting its history. You decide: either accept them, or don't release.

To accept them, put the cutoff in the repository, so the workflow that runs after you push the tag uses the same one and your approval is part of a reviewed pull request: add a file `tools/release-privacy-since` to the release pull request, containing the full commit id of `6a30e70` (lines starting with `#` are comments). `tools/release-check` and the release workflow both scan only what comes after it. The file is ignored once a release exists, so later releases scan from the last tag. (`--privacy-since REV` does the same for one local run, but the workflow can't see it, so use the file for the real release.) The script also warns about merge commits GitHub wrote with a personal email; turn on "Keep my email addresses private" in GitHub's email settings so new ones don't.

## Sign and push the tag

When every line is ✓ (or a warning you understand), the script prints three commands. They are these, with your version:

```bash
git -c gpg.format=ssh -c user.signingkey=~/.ssh/june_release tag -s v0.6.0 -m "June 0.6.0"
```

```bash
git -c gpg.ssh.allowedSignersFile=<your copy of allowed_signers> verify-tag v0.6.0
```

```bash
git push origin v0.6.0
```

Run them on your own computer, in that order. The key, the allowed-signers file on the home server, and the GitHub rule that only you can create `v*` tags are set up once, in "Signed updates" in [`server/docs/deploy.md`](../server/docs/deploy.md); that section isn't repeated here. Push only the one tag, by name, never `--tags`.

## After the push

**On GitHub**, the `Release` workflow starts ([`.github/workflows/release.yml`](../.github/workflows/release.yml)). It re-runs the same `tools/release-check` on the tagged commit, runs the tool and server tests, builds the server wheel, writes the parts list and `SHA256SUMS`, and opens a **draft** release with those three files and notes: the changelog section, then the merged pull requests since the last release. It has no secrets and can't create, move or delete a tag. Nothing is public until you open the draft on the Releases page, read it, and press Publish. If the workflow fails, read why, fix it, and re-run its jobs; the tag stays as it is. If the fix needs a change to the code, that is a new version, not a moved tag. The workflow doesn't check the tag's signature (it has no key); the home servers do.

**On each home server**, within 10 minutes, the updater (`server/deploy/update.sh`) fetches the tags, takes the newest `v*` one whose signature checks out against its allowed-signers file, tries it in a folder of its own (installs the locked dependencies, runs the new version's config check against the config June's service really starts with, runs the server tests), and only if all of that passes moves to it and restarts June. It then waits for June to answer. If June doesn't, it goes back to the version that was running, unless the new version has already started (it writes a stamp in the data folder before it touches anything): then it may have changed its data, so the updater leaves it in place and says so, and you look at its log. If the config check or the tests fail it stays where it is: a refused config is tried again on the next check and said once in the log, a failed test run is not tried again, and the last lines of what failed are in the log. A copy with changes that aren't committed is never updated. If an update is cut off between moving and restarting, the next run finishes it (or goes back), but only for the commit of a signed release: a copy somebody moved to any other commit is left alone, with one line in the log. Its log is `~/Library/Logs/june-update.log`.

## Taking back a bad release

**Ship a newer signed tag.** Never move or delete a published tag.

1. Revert the bad change on `main` with a pull request (`git revert`), or fix it forward.
2. Raise the patch number (`0.6.1`), update the changelog, and run `tools/release-check`.
3. Sign and push `v0.6.1`. Home servers move to it on their next check.
4. Edit the bad release's notes on GitHub to say "Don't use, replaced by 0.6.1". Editing text is fine; the tag stays.

Why a tag is never moved or deleted:

- A home server only moves forward. If a server already runs the bad commit, a tag moved back to an older commit looks "older" to it and is ignored, so moving the tag fixes nothing. A newer tag on a commit that undoes the change does.
- Deleting a tag doesn't remove the code from any machine that installed it.
- A moved tag means two machines hold different code under one name. The signature, the parts list and the release notes then describe something that isn't what some of them run, and nobody can tell which.

A server that can't wait for the fix: stop its updater, then go back to the last good tag by hand as described under "To update by hand" in `server/docs/deploy.md`. A server that has already run 0.7.0 or later and goes back to 0.6.0 or earlier must also put its kept policy file back first, or it runs without its profile, caps and verdicts: see "Going back to a version before Autonomy" there.

## The parts list

Every release has a parts list, `june-X.Y.Z.cdx.json`: a [CycloneDX](https://cyclonedx.org) 1.5 file naming every package the server uses, at the exact version in `server/uv.lock`, with the SHA-256 of every file the lock lists for it. The June entry carries the hash of the server wheel, the commit, the contract version and the hash of `server/uv.lock`. Packages that only some systems install (Windows, say) or that only the tests use are marked optional. The file is made from the lock alone, with no network: `tools/make-parts-list --help`.

To check what you got:

1. **The downloads.** `shasum -a 256 -c SHA256SUMS` in the folder with the release files (Linux: `sha256sum -c SHA256SUMS`).
2. **The lock.** `shasum -a 256 server/uv.lock` in the tagged checkout equals the `june:uv-lock-sha256` value in the parts list.
3. **The install.** In the checkout, run `cd server && uv sync --locked` (it checks each download against the lock's hashes), then from the top folder:

   ```bash
   tools/make-parts-list --check june-0.6.0.cdx.json --python server/.venv/bin/python
   ```

   Every line should be ✓. It reports a package that is missing, one at another version, and one that is installed but not in the list. Optional packages may be absent.
4. **The list itself.** Check out the tag and make it again without the wheel: `tools/make-parts-list --version 0.6.0 --commit <the tag's commit> --contract 0.8 --timestamp "$(git log -1 --format=%cI v0.6.0)"`. Everything except the wheel hash on the June entry is the same as the one in the release.

The signature on the tag is what the home server trusts. The parts list and the checksums are for someone who wants to see what is in a release before running it.

## The iPhone app

The app doesn't go out with a tag. `ios/release.sh` archives it and sends it to TestFlight (setup is in [`docs/app-store.md`](app-store.md)); it needs Xcode and your Apple account, so the workflow can't do it. The version people see is `MARKETING_VERSION` in `ios/Config/June.xcconfig`, which you change by hand; the build number is the date and time and goes up on its own.

Order for a change that touches the contract: release the server first, then the app. The contract keeps new fields optional, so an older app keeps working against a newer server, but not the other way round. The release notes and `CHANGELOG.md` name the contract version, which is what tells you which app builds fit a server.

## The changelog

`CHANGELOG.md` is kept by hand: a pull request that changes what June does adds a line under `## Unreleased`, and the release pull request renames that heading to the version and date.

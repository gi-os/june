# Commit privacy check

Run `tools/install-hooks` from a checkout to install the pre-push hook. If
you use another pre-push hook, have it run `tools/pre-push` with the same
arguments and input. The installer leaves shared hooks directories alone
and stores its own copy of the checker and allowlist in Git's metadata, so
it works when you switch to an older branch. Reinstall to update the copy.
The hook excludes only tracking refs for a named destination remote.
Fetch it before pushing if its tracking refs are stale. A new ref pushed
directly to a URL instead checks its full history. GitHub Actions checks
every pull request's base-to-head range (`privacy-pr-range` in the "Privacy
checker tests" workflow). It uses the base branch's checker and allowlist,
and the proposed checker only when no base copy exists yet. The workflow
file itself is read from the pull request, so a pull request that edits
`privacy-tests.yml` could weaken the check. That edit shows in the diff, so
review it. A second workflow that ran from the base branch (`pull_request_target`)
was removed: GitHub blocks that event on public repositories by default.
The same workflow also runs the proposed checker's tests on GitHub's merge
result, so branches that predate the checker inherit the base version.

Run the same check manually with `tools/privacy-check origin/main..HEAD`.
It checks every commit's author, committer and message, plus added text and
new or renamed paths, even if a later commit removes them. Identity findings
use the commit SHA and line 0. Message and filename findings identify the
commit and say `message` or `path`; added text findings use the path and line.

Only add invented examples to `privacy-allow.txt`: write the reported kind,
the SHA-256 digest of the exact match (without a trailing newline), and the
Git path, separated by tabs. Do not whitelist real personal data or secrets.
CI reads the base branch's allowlist, so land new exceptions in their own PR first.

## Releases

`tools/release-check` is what you run before tagging a release. It only reads: it checks the tree, `main`, the tag and version numbers, the lock, the fixtures, the privacy scan and CI, then prints the commands that sign and push the tag. `tools/make-parts-list` writes a release's parts list (CycloneDX JSON) from `server/uv.lock` and checks an install against one. How they fit together: [docs/releases.md](../docs/releases.md).

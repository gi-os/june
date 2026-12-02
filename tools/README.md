# Commit privacy check

Run `tools/install-hooks` from a checkout to install the pre-push hook. If
you use another pre-push hook, have it run `tools/pre-push` with the same
arguments and input. The hook checks commits not already tracked on the
destination remote. Fetch that remote before pushing if its tracking refs
are stale. GitHub Actions checks the pull request's base-to-head range
using the base branch's workflow, checker and allowlist. The separate
test workflow runs the proposed checker and also scans the pull request
that first introduces it, when no trusted copy is available yet.

Run the same check manually with `tools/privacy-check origin/main..HEAD`.
It checks every commit's author and committer and the text added by each
commit, even if a later commit removes it. Commit metadata findings use the
commit SHA and line 0; other findings use the path and line in the commit.

Only add invented examples to `privacy-allow.txt`: write the reported kind,
the SHA-256 digest of the exact match (without a trailing newline), and the
Git path, separated by tabs. Do not whitelist real personal data or secrets.

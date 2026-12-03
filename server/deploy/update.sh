#!/bin/sh
# Keeps June up to date on a Mac. It moves only to a release: the newest tag named v*
# whose signature checks out against a file of allowed signers. Whatever else lands on
# main is ignored. If the new version's tests fail it goes back to the version that was
# running. launchd runs it every 10 minutes (deploy/update.example.plist). The log is
# ~/Library/Logs/june-update.log. How to make the key and sign a tag: docs/deploy.md.
#
#   JUNE_ALLOWED_SIGNERS  the allowed-signers file (default ~/.june/allowed_signers).
#                         Keep it outside the checkout and out of June's reach (see deploy.md).
#   JUNE_UPDATE_STATE     where it remembers what it last said, so the log does not repeat
#                         itself every 10 minutes (default ~/.june/update-state).
set -u
cd "$(dirname "$0")/../.." || exit 1   # the repository
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

SIGNERS="${JUNE_ALLOWED_SIGNERS:-$HOME/.june/allowed_signers}"
STATE="${JUNE_UPDATE_STATE:-$HOME/.june/update-state}"

remember() { mkdir -p "$(dirname "$STATE")" 2>/dev/null && printf '%s\n' "$1" >"$STATE" 2>/dev/null; return 0; }

# Say something only when it differs from what was said last time.
# once KEY MESSAGE
once() {
  [ "$(cat "$STATE" 2>/dev/null)" = "$1" ] && return 0
  say "$2"
  remember "$1"
}

if [ ! -s "$SIGNERS" ]; then
  once "no-signers" "no allowed-signers file at $SIGNERS, so no release can be checked; staying on this version"
  exit 0
fi

# Tags only, by force so a moved tag is seen as it is now. The signature, not the name,
# decides what is trusted.
if ! git fetch --quiet --force origin '+refs/tags/*:refs/tags/*'; then
  say "can't reach GitHub; trying again later"
  exit 0
fi

before=$(git rev-parse HEAD)

# Newest release first. Each tag is looked at by the id of its tag object, so a tag that
# moves while this runs cannot swap in something that was not checked.
target=
refused=
for tag in $(git tag --list 'v*' --sort=-version:refname); do
  obj=$(git rev-parse --verify --quiet "refs/tags/$tag") || continue
  commit=$(git rev-parse --verify --quiet "$obj^{commit}") || continue
  # This version, or an older one: nothing to do for it.
  if [ "$commit" = "$before" ] || git merge-base --is-ancestor "$commit" "$before" 2>/dev/null; then
    continue
  fi
  # It must be a signed (annotated) tag, signed by an allowed key, and the name inside
  # the signed text must be the name it is published under. Without that last check an
  # old signed tag could be re-published as a new version number.
  inner=$(git cat-file tag "$obj" 2>/dev/null | sed -n 's/^tag //p' | head -n 1)
  if [ "$(git cat-file -t "$obj" 2>/dev/null)" = tag ] && [ "$inner" = "$tag" ] &&
     git -c gpg.ssh.allowedSignersFile="$SIGNERS" verify-tag "$obj" >/dev/null 2>&1; then
    target=$tag
    target_obj=$obj
    target_commit=$commit
    break
  fi
  refused="$refused $tag"
done

if [ -z "$target" ]; then
  if [ -n "$refused" ]; then
    once "refused$refused" "ignored$refused: no good signature from an allowed key; staying on this version"
  else
    once "idle $before" "no newer signed release; staying on this version"
  fi
  exit 0
fi

# If an earlier try at this release failed its tests, don't run it again every 10 minutes.
[ "$(cat "$STATE" 2>/dev/null)" = "failed $target_obj" ] && exit 0

if ! git merge-base --is-ancestor "$before" "$target_commit" 2>/dev/null; then
  once "diverged $before" "this copy has changes of its own and can't move to $target; leaving it as it is"
  exit 0
fi
if ! git merge --ff-only --quiet "$target_commit" 2>/dev/null; then
  once "diverged $before" "this copy has changes of its own and can't move to $target; leaving it as it is"
  exit 0
fi

say "new release $target ($(git log -1 --format='%h %s'))"
cd server || exit 1
# --locked: the exact versions in uv.lock, or stop. The tests are a sanity check; they
# cannot vouch for the code, which has already run by then.
if ! uv sync --quiet --locked || ! uv run --quiet --locked pytest -q -x >/dev/null 2>&1; then
  say "tests failed on $target; staying on $(git rev-parse --short "$before")"
  cd .. && git reset --quiet --hard "$before" && cd server && uv sync --quiet --locked
  remember "failed $target_obj"
  exit 1
fi
launchctl kickstart -k "gui/$(id -u)/io.github.gi-os.june-server"
remember "ok $target_obj"
say "restarted on $target"

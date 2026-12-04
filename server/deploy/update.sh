#!/bin/sh
# Keeps June up to date on a Mac. It moves only to a release: the newest tag named v*
# whose signature checks out against a file of allowed signers. Whatever else lands on
# main is ignored. launchd runs it every 10 minutes (deploy/update.example.plist). The log is
# ~/Library/Logs/june-update.log. How to make the key and sign a tag: docs/deploy.md.
#
# A release is tried before the running copy is touched: it is checked out into a folder of its
# own, installed there, its own config check is run against this machine's real config, and its
# tests are run. Only if all of that passes does this copy move to it, and June restart. After
# the restart the script waits for June to answer, and goes back to the version that was running
# if it doesn't. A failed run logs the last lines of what failed.
#
# It also writes down which commit June was last restarted on. If this copy is somewhere else (an
# update was cut off between moving and restarting), the next run finishes it or goes back.
#
#   JUNE_ALLOWED_SIGNERS  the allowed-signers file (default ~/.june/allowed_signers).
#                         Keep it outside the checkout and out of June's reach (see deploy.md).
#   JUNE_UPDATE_STATE     where it remembers what it last said, so the log does not repeat
#                         itself every 10 minutes (default ~/.june/update-state).
#   JUNE_UPDATE_RUNNING   where it remembers the commit June was last restarted on
#                         (default: the state file's name with .running added).
#   JUNE_UPDATE_WORK      the folder a release is tried in (default ~/.june/update-work).
#   JUNE_UPDATE_READY_SECONDS  how long to wait for June after a restart (default 90).
set -u
cd "$(dirname "$0")/../.." || exit 1   # the repository
repo=$(pwd)
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

SIGNERS="${JUNE_ALLOWED_SIGNERS:-$HOME/.june/allowed_signers}"
STATE="${JUNE_UPDATE_STATE:-$HOME/.june/update-state}"
RUNNING="${JUNE_UPDATE_RUNNING:-$STATE.running}"
WORK="${JUNE_UPDATE_WORK:-$HOME/.june/update-work}"
READY_SECONDS="${JUNE_UPDATE_READY_SECONDS:-90}"
SERVICE="gui/$(id -u)/io.github.gi-os.june-server"
LOG=

remember() { mkdir -p "$(dirname "$STATE")" 2>/dev/null && printf '%s\n' "$1" >"$STATE" 2>/dev/null; return 0; }

# Say something only when it differs from what was said last time.
# once KEY MESSAGE
once() {
  [ "$(cat "$STATE" 2>/dev/null)" = "$1" ] && return 0
  say "$2"
  remember "$1"
}

# The commit June was last restarted on.
running_commit() { cat "$RUNNING" 2>/dev/null; }
record_running() { mkdir -p "$(dirname "$RUNNING")" 2>/dev/null && printf '%s\n' "$1" >"$RUNNING" 2>/dev/null; return 0; }

short() { git rev-parse --short "$1" 2>/dev/null || echo "$1"; }

# The folder a release is tried in is a throwaway checkout, never the one June runs from.
drop_work() {
  git worktree remove --force "$WORK" >/dev/null 2>&1
  rm -rf "$WORK"
  git worktree prune >/dev/null 2>&1
  [ -n "$LOG" ] && rm -f "$LOG"
  LOG=
  return 0
}
# A file for the output of the run being looked at; nonzero if there is none to be had.
need_log() { [ -n "$LOG" ] || LOG=$(mktemp "${TMPDIR:-/tmp}/june-update.XXXXXX"); }
trap drop_work EXIT
trap 'exit 1' HUP INT TERM

# The last lines of a failed run, in the log, so it says what failed.
# show_tail FILE
show_tail() { tail -n 8 "$1" 2>/dev/null | while IFS= read -r line; do say "  $line"; done; }

# Try a release away from the running copy. gate COMMIT
#   returns 0: it passed. 1: its install or tests failed (the last lines are logged).
#   2: its own config check refuses this machine's config (GATE_LINE says why).
#   3: the folder to try it in couldn't be made.
GATE_LINE=
gate() {
  drop_work
  mkdir -p "$(dirname "$WORK")" 2>/dev/null
  if ! git worktree add --detach --quiet "$WORK" "$1" >/dev/null 2>&1; then
    return 3
  fi
  need_log || return 3
  # --locked: the exact versions in uv.lock, or stop. The tests are a sanity check; they
  # cannot vouch for the code, which has not run here yet.
  if ! ( cd "$WORK/server" && uv sync --quiet --locked ) >"$LOG" 2>&1; then
    show_tail "$LOG"
    return 1
  fi
  # The new version's own check of the real config (the one June starts with: run from this copy's
  # folder, so it is found the same way). Exit 1 means it refuses; another code means the check
  # itself couldn't run (a release that has none), which doesn't stop the update.
  ( cd "$repo/server" && uv run --quiet --locked --project "$WORK/server" june-server config-check ) >"$LOG" 2>&1
  case $? in
    0) ;;
    1) GATE_LINE=$(tail -n 1 "$LOG" | sed 's/^june-server: //'); return 2 ;;
    *) say "couldn't run the new version's config check; going on without it" ;;
  esac
  if ! ( cd "$WORK/server" && uv run --quiet --locked pytest -q -x ) >"$LOG" 2>&1; then
    show_tail "$LOG"
    return 1
  fi
  return 0
}

# Restart June and wait for it to answer. wait_for_june NAME
wait_for_june() {
  launchctl kickstart -k "$SERVICE"
  need_log || { say "couldn't make a temporary file to check June with; going on"; return 0; }
  ( cd "$repo/server" && uv run --quiet --locked june-server wait-ready --seconds "$READY_SECONDS" ) >"$LOG" 2>&1
  case $? in
    0) return 0 ;;
    1) say "June did not answer after the restart on $1: $(tail -n 1 "$LOG" | sed 's/^june-server: //')"; return 1 ;;
    *) say "$1 has no readiness check, so I can't tell whether June came back"; return 0 ;;
  esac
}

# Go back to a commit this copy was on, and restart June on it. go_back COMMIT
go_back() {
  if ! git reset --quiet --hard "$1" || ! ( cd "$repo/server" && uv sync --quiet --locked ) >/dev/null 2>&1; then
    say "couldn't go back to $(short "$1"); look at this copy by hand"
    return 1
  fi
  if wait_for_june "$(short "$1")"; then
    record_running "$1"
    say "back on $(short "$1")"
  else
    say "June is not answering on $(short "$1") either; look at its log"
  fi
  return 0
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

# Never update over changes that aren't committed: going back after a failure would wipe them.
if [ -n "$(git status --porcelain --untracked-files=no 2>/dev/null)" ]; then
  once "dirty $before" "this copy has changes that aren't committed (git status shows them), so I'm not updating it; commit or discard them"
  exit 0
fi

# An update that was cut off after this copy moved and before June restarted: this copy is ahead
# of the commit June runs. Without this, the next run takes it for "nothing newer" and June keeps
# the old code, then starts code that was never tried on this machine.
recorded=$(running_commit)
if [ -z "$recorded" ]; then
  record_running "$before"   # the first run of this script: nothing to compare with yet
elif [ "$recorded" != "$before" ] && [ "$(cat "$STATE" 2>/dev/null)" != "unfinished-failed $before" ]; then
  say "this copy is on $(short "$before") but June last restarted on $(short "$recorded"): an update didn't finish; finishing it"
  gate "$before"
  case $? in
    0)
      if ( cd "$repo/server" && uv sync --quiet --locked ) >/dev/null 2>&1 && wait_for_june "$(short "$before")"; then
        record_running "$before"
        remember "ok $before"
        say "restarted on $(short "$before")"
        exit 0
      fi
      say "restarting June on $(short "$before") failed"
      ;;
    1) say "tests failed on $(short "$before")" ;;
    2) say "$(short "$before") can't start on this machine's config: $GATE_LINE" ;;
    3) say "can't make a folder to try $(short "$before") in; trying again later"; exit 0 ;;
  esac
  if git merge-base --is-ancestor "$recorded" "$before" 2>/dev/null; then
    go_back "$recorded"
    exit 1
  fi
  remember "unfinished-failed $before"
  say "$(short "$recorded") isn't an earlier version of this copy, so I can't go back to it; leaving it as it is"
  exit 1
fi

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

# A newer tag that was refused is logged even when an older good one is taken: a forged tag
# should leave a trace.
[ -n "$refused" ] && say "ignored$refused: no good signature from an allowed key"

# If an earlier try at this release failed its tests, don't run it again every 10 minutes.
[ "$(cat "$STATE" 2>/dev/null)" = "failed $target_obj" ] && exit 0

if ! git merge-base --is-ancestor "$before" "$target_commit" 2>/dev/null; then
  once "diverged $before" "this copy has commits of its own and can't move to $target; leaving it as it is"
  exit 0
fi

# (Not again on every try while the config is what is holding it back.)
[ "$(cat "$STATE" 2>/dev/null)" = "config-refused $target_obj" ] ||
  say "new release $target ($(git log -1 --format='%h %s' "$target_commit"))"
gate "$target_commit"
case $? in
  0) ;;
  1)
    say "tests failed on $target; staying on $(short "$before")"
    remember "failed $target_obj"
    exit 1
    ;;
  2)
    # The config may well get fixed, so this is tried again; the line is only said once.
    once "config-refused $target_obj" "$target can't start on this machine's config: $GATE_LINE; staying on $(short "$before") until it is fixed"
    exit 0
    ;;
  3)
    say "can't make a folder to try $target in; trying again later"
    exit 0
    ;;
esac

# It passed, away from the running copy. Now move this copy, and restart.
if ! git merge --ff-only --quiet "$target_commit" 2>/dev/null; then
  once "diverged $before" "this copy has commits of its own and can't move to $target; leaving it as it is"
  exit 0
fi
if ! ( cd "$repo/server" && uv sync --quiet --locked ) >/dev/null 2>&1; then
  say "installing $target on this copy failed; going back to $(short "$before")"
  remember "failed $target_obj"
  go_back "$before"
  exit 1
fi
if ! wait_for_june "$target"; then
  say "$target didn't come up; going back to $(short "$before")"
  remember "failed $target_obj"
  go_back "$before"
  exit 1
fi
record_running "$target_commit"
remember "ok $target_obj"
say "restarted on $target"

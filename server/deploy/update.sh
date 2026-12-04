#!/bin/sh
# Keeps June up to date on a Mac. It moves only to a release: the newest tag named v*
# whose signature checks out against a file of allowed signers. Whatever else lands on
# main is ignored. launchd runs it every 10 minutes (deploy/update.example.plist). The log is
# ~/Library/Logs/june-update.log. How to make the key and sign a tag: docs/deploy.md.
#
# A release is tried before the running copy is touched: it is checked out into a folder of its
# own, installed there, its own config check is run against this machine's real config (the one the
# June service starts with, read from the service's own launchd file), and its tests are run. Only
# if all of that passes does this copy move to it, and June restart. After the restart the script
# waits for June to answer. If June doesn't, it goes back to the version that was running, unless
# the new version has already written its start stamp: then it may have changed its data, and the
# script leaves it in place and says so. A failed run logs the last lines of what failed.
#
# It only ever installs, tests or restarts the commit of a signed release tag. It also writes down
# which commit June was last restarted on. If this copy is on another signed release (an update
# was cut off between moving and restarting), the next run finishes it or goes back.
#
#   JUNE_ALLOWED_SIGNERS  the allowed-signers file (default ~/.june/allowed_signers).
#                         Keep it outside the checkout and out of June's reach (see deploy.md).
#   JUNE_UPDATE_STATE     where it remembers what it last said, so the log does not repeat
#                         itself every 10 minutes (default ~/.june/update-state).
#   JUNE_UPDATE_RUNNING   where it remembers the commit June was last restarted on
#                         (default: the state file's name with .running added).
#   JUNE_UPDATE_WORK      a folder it may make its own sub-folder "release" in, to try a release
#                         in (default ~/.june/update-work). It never removes anything else, and
#                         refuses the home folder, / and the repository.
#   JUNE_SERVER_PLIST     June's own launchd file, from which the config check and the wait find
#                         the config the way the service does
#                         (default ~/Library/LaunchAgents/io.github.gi-os.june-server.plist).
#   JUNE_UPDATE_READY_SECONDS      how long to wait for June after a restart, per try (default 90).
#   JUNE_UPDATE_READY_MAX_SECONDS  the most to wait in all while June is alive and still
#                         starting (default 600).
set -u
cd "$(dirname "$0")/../.." || exit 1   # the repository
repo=$(pwd -P)
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

SIGNERS="${JUNE_ALLOWED_SIGNERS:-$HOME/.june/allowed_signers}"
STATE="${JUNE_UPDATE_STATE:-$HOME/.june/update-state}"
RUNNING="${JUNE_UPDATE_RUNNING:-$STATE.running}"
WORK_BASE="${JUNE_UPDATE_WORK:-$HOME/.june/update-work}"
SERVICE_PLIST="${JUNE_SERVER_PLIST:-$HOME/Library/LaunchAgents/io.github.gi-os.june-server.plist}"
READY_SECONDS="${JUNE_UPDATE_READY_SECONDS:-90}"
READY_MAX="${JUNE_UPDATE_READY_MAX_SECONDS:-600}"
SERVICE="gui/$(id -u)/io.github.gi-os.june-server"
WORK=         # set once WORK_BASE has been checked; nothing is removed while it is empty
MARKER=.june-update-work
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

# The folder a release is tried in is a throwaway checkout, never the one June runs from. It is a
# sub-folder of its own under JUNE_UPDATE_WORK with a marker file in it, and only a folder with the
# marker is ever removed: whatever else the owner keeps in JUNE_UPDATE_WORK is never touched.
drop_work() {
  if [ -n "$WORK" ] && [ -f "$WORK/$MARKER" ]; then
    git worktree remove --force "$WORK" >/dev/null 2>&1
    [ -f "$WORK/$MARKER" ] && rm -rf "$WORK"
  fi
  git worktree prune >/dev/null 2>&1
  [ -n "$LOG" ] && rm -f "$LOG"
  LOG=
  return 0
}
trap drop_work EXIT
trap 'exit 1' HUP INT TERM

# Where a release may be tried: not the home folder, /, or this repository.
check_work_base() {
  if ! mkdir -p "$WORK_BASE" 2>/dev/null; then
    once "work-base" "can't make the folder $WORK_BASE to try a release in (JUNE_UPDATE_WORK); not updating"
    exit 0
  fi
  real=$(cd "$WORK_BASE" && pwd -P) || exit 0
  home=$(cd "$HOME" && pwd -P)
  if [ "$real" = / ] || [ "$real" = "$home" ] || [ "$real" = "$repo" ]; then
    once "work-base $real" "JUNE_UPDATE_WORK is $real, which is the home folder, / or this repository; the updater makes a folder of its own under it, so use another place; not updating"
    exit 0
  fi
  WORK="$real/release"
}

# A file for the output of the run being looked at; nonzero if there is none to be had.
need_log() { [ -n "$LOG" ] || LOG=$(mktemp "${TMPDIR:-/tmp}/june-update.XXXXXX"); }
trap drop_work EXIT
trap 'exit 1' HUP INT TERM

# The last lines of a failed run, in the log, so it says what failed.
# show_tail FILE
show_tail() { tail -n 8 "$1" 2>/dev/null | while IFS= read -r line; do say "  $line"; done; }

# The three checks for a release: an annotated tag, the name inside it is the name it is published
# under (without that an old signed tag could be re-published as a new version number), and a good
# signature from an allowed key. signed TAG TAG-OBJECT
signed() {
  inner=$(git cat-file tag "$2" 2>/dev/null | sed -n 's/^tag //p' | head -n 1)
  [ "$(git cat-file -t "$2" 2>/dev/null)" = tag ] && [ "$inner" = "$1" ] &&
    git -c gpg.ssh.allowedSignersFile="$SIGNERS" verify-tag "$2" >/dev/null 2>&1
}

# Is a commit the commit of a signed release? The updater installs, tests and restarts nothing else.
is_release() {
  for tag in $(git tag --list 'v*' --sort=-version:refname); do
    obj=$(git rev-parse --verify --quiet "refs/tags/$tag") || continue
    [ "$(git rev-parse --verify --quiet "$obj^{commit}")" = "$1" ] || continue
    signed "$tag" "$obj" && return 0
  done
  return 1
}

# Try a release away from the running copy. gate COMMIT
#   returns 0: it passed. 1: its install or tests failed (the last lines are logged).
#   2: its own config check refuses this machine's config (GATE_LINE says why).
#   3: the folder to try it in couldn't be made. 4: a folder is in the way that isn't the updater's.
GATE_LINE=
gate() {
  drop_work
  if [ -e "$WORK" ]; then
    return 4   # not made by the updater (it has no marker): never touched
  fi
  if ! git worktree add --detach --quiet "$WORK" "$1" >/dev/null 2>&1; then
    return 3
  fi
  if ! : >"$WORK/$MARKER"; then
    git worktree remove --force "$WORK" >/dev/null 2>&1
    return 3
  fi
  need_log || return 3
  # --locked: the exact versions in uv.lock, or stop. The tests are a sanity check; they
  # cannot vouch for the code, which has not run here yet.
  if ! ( cd "$WORK/server" && uv sync --quiet --locked ) >"$LOG" 2>&1; then
    show_tail "$LOG"
    return 1
  fi
  # The new version's own check of the real config, found the way the service finds it (from its
  # launchd file). Exit 78 means it refuses the config. Any other code means the check itself
  # couldn't run (uv failed, a release that has none): that is not a refusal, and it doesn't stop
  # the update, but it is said.
  ( cd "$repo/server" && uv run --quiet --locked --project "$WORK/server" june-server config-check --service-plist "$SERVICE_PLIST" ) >"$LOG" 2>&1
  code=$?
  case $code in
    0) ;;
    78) GATE_LINE=$(tail -n 1 "$LOG" | sed 's/^june-server: //'); return 2 ;;
    *) say "couldn't run the new version's config check (exit $code: $(tail -n 1 "$LOG")); going on without it" ;;
  esac
  if ! ( cd "$WORK/server" && uv run --quiet --locked pytest -q -x ) >"$LOG" 2>&1; then
    show_tail "$LOG"
    return 1
  fi
  return 0
}

# The process id launchd has for June, if it has one.
service_pid() { launchctl print "$SERVICE" 2>/dev/null | sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\).*/\1/p' | head -n 1; }

# Restart June and wait for it to answer. wait_for_june NAME
# A June that is alive (the same process, not one launchd keeps restarting) and not answering yet is
# still starting, not failed: it is waited for, up to JUNE_UPDATE_READY_MAX_SECONDS in all.
# Returns 0 when it answers (or when there is no way to tell), 1 when it doesn't.
wait_for_june() {
  launchctl kickstart -k "$SERVICE"
  need_log || { say "couldn't make a temporary file to check June with; going on"; return 0; }
  pid=$(service_pid)
  waited=0
  while :; do
    ( cd "$repo/server" && uv run --quiet --locked june-server wait-ready --service-plist "$SERVICE_PLIST" --seconds "$READY_SECONDS" ) >"$LOG" 2>&1
    code=$?
    case $code in
      0) return 0 ;;
      1|78)
        waited=$((waited + READY_SECONDS))
        now=$(service_pid)
        if [ -n "$now" ] && [ "$now" = "$pid" ] && kill -0 "$now" 2>/dev/null && [ "$waited" -lt "$READY_MAX" ]; then
          continue
        fi
        say "June did not answer after the restart on $1: $(tail -n 1 "$LOG" | sed 's/^june-server: //')"
        return 1
        ;;
      *) say "$1 has no readiness check, so I can't tell whether June came back"; return 0 ;;
    esac
  done
}

# Has the server written its start stamp for this commit? The new version writes it before it opens or
# changes anything, so a stamp means it may have changed its data. If the stamp can't be read, assume it has.
# started_on COMMIT
started_on() {
  stamp=$( cd "$repo/server" && uv run --quiet --locked june-server start-stamp --service-plist "$SERVICE_PLIST" 2>/dev/null ) || return 0
  [ "$stamp" = "$1" ]
}

# June is not answering on the new version. Go back to the one that ran, unless the new one has
# started: it may have changed its data, and old code over that data could loosen what the owner
# tightened. Then leave it and say so. gone_wrong NAME NEW-COMMIT OLD-COMMIT TAG-OBJECT
gone_wrong() {
  if started_on "$2"; then
    say "June $1 started and then stopped answering; not going back by myself because it may have changed its data; look at its log"
    record_running "$2"
    remember "held $4"
    return 0
  fi
  say "$1 didn't come up; going back to $(short "$3")"
  remember "failed $4"
  go_back "$3"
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
check_work_base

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
  # Only the commit of a signed release is ever finished: a copy somebody moved by hand is not.
  if ! is_release "$before"; then
    once "unsigned-copy $before" "this copy is on a commit that isn't a signed release; leaving it, look at it by hand"
    exit 0
  fi
  say "this copy is on $(short "$before") but June last restarted on $(short "$recorded"): an update didn't finish; finishing it"
  gate "$before"
  case $? in
    0)
      if ( cd "$repo/server" && uv sync --quiet --locked ) >/dev/null 2>&1; then
        if wait_for_june "$(short "$before")"; then
          record_running "$before"
          remember "ok $before"
          say "restarted on $(short "$before")"
          exit 0
        fi
        # Not answering. Go back only if the copy's version never started.
        if started_on "$before"; then
          say "June $(short "$before") started and then stopped answering; not going back by myself because it may have changed its data; look at its log"
          record_running "$before"
          remember "unfinished-failed $before"
          exit 1
        fi
      else
        say "installing $(short "$before") failed"
      fi
      ;;
    1) say "tests failed on $(short "$before")" ;;
    2) say "$(short "$before") can't start on this machine's config: $GATE_LINE" ;;
    3) say "can't make a folder to try $(short "$before") in; trying again later"; exit 0 ;;
    4) once "work-folder" "$WORK is already there and wasn't made by the updater, so I'm not touching it; not updating"; exit 0 ;;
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
  if signed "$tag" "$obj"; then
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
    # A June that was left in place after it stopped answering isn't "staying on this version".
    case "$(cat "$STATE" 2>/dev/null)" in held*) exit 0 ;; esac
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

# (Not again on every try while the config, or a folder in the way, is what is holding it back.)
case "$(cat "$STATE" 2>/dev/null)" in
  "config-refused $target_obj" | work-folder) ;;
  *) say "new release $target ($(git log -1 --format='%h %s' "$target_commit"))" ;;
esac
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
  4)
    once "work-folder" "$WORK is already there and wasn't made by the updater, so I'm not touching it; not updating"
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
  gone_wrong "$target" "$target_commit" "$before" "$target_obj"
  exit 1
fi
record_running "$target_commit"
remember "ok $target_obj"
say "restarted on $target"

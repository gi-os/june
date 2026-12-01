#!/bin/sh
# Keeps June up to date on a Mac: pulls the branch it runs (main), and if anything
# changed, installs, runs the server tests and restarts. If the tests fail it goes
# back to the version that was running. launchd runs it every 10 minutes
# (deploy/update.example.plist). The log is ~/Library/Logs/june-update.log.
set -u
cd "$(dirname "$0")/../.." || exit 1   # the repository
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

before=$(git rev-parse HEAD)
git fetch --quiet origin || { say "can't reach GitHub; trying again later"; exit 0; }
if ! git merge --ff-only --quiet '@{u}' 2>/dev/null; then
  say "this copy has changes of its own and can't fast-forward; leaving it as it is"
  exit 0
fi
after=$(git rev-parse HEAD)
[ "$before" = "$after" ] && exit 0

say "new version $(git log -1 --format='%h %s')"
cd server || exit 1
if ! uv sync --quiet || ! uv run --quiet pytest -q -x >/dev/null 2>&1; then
  say "tests failed on $after; staying on $before"
  cd .. && git reset --quiet --hard "$before" && cd server && uv sync --quiet
  exit 1
fi
launchctl kickstart -k "gui/$(id -u)/io.github.gi-os.june-server"
say "restarted on $after"

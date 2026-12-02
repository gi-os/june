#!/bin/sh
# Checks June's locked dependencies against known vulnerabilities (the OSV database).
# Exits 1 when it finds one, so CI and the updater can stop on it.
#
#   server/deploy/audit-deps.sh            # everything in uv.lock, dev tools too
#   server/deploy/audit-deps.sh --no-dev   # only what the server runs
#
# It reads uv.lock as it is (--frozen), so it audits exactly what update.sh installs.
# It needs the network, and sends only package names and versions.
set -eu
cd "$(dirname "$0")/.." || exit 1   # the server/ folder

if uv audit --help >/dev/null 2>&1; then
  exec uv audit --frozen --preview-features audit-command "$@"
fi

# An older uv: export the lock file and use pip-audit.
echo "uv audit is not available; using pip-audit." >&2
uv export --frozen --no-hashes --no-emit-project > "${TMPDIR:-/tmp}/june-requirements.$$"
trap 'rm -f "${TMPDIR:-/tmp}/june-requirements.$$"' EXIT
uvx pip-audit --disable-pip --no-deps -r "${TMPDIR:-/tmp}/june-requirements.$$"

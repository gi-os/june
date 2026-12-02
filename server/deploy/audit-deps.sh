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

# An older uv: export the lock file and use pip-audit. Only --no-dev is understood here.
echo "uv audit is not available; using pip-audit." >&2
EXPORT_ARGS=""
for arg in "$@"; do
  case "$arg" in
    --no-dev) EXPORT_ARGS="--no-dev" ;;
    *) echo "unsupported option without uv audit: $arg" >&2; exit 2 ;;
  esac
done
# A private temporary file, not a name another user could have planted a link at.
REQUIREMENTS="$(mktemp "${TMPDIR:-/tmp}/june-requirements.XXXXXX")"
trap 'rm -f "$REQUIREMENTS"' EXIT
# shellcheck disable=SC2086
uv export --frozen --no-hashes --no-emit-project $EXPORT_ARGS > "$REQUIREMENTS"
uvx pip-audit --disable-pip --no-deps -r "$REQUIREMENTS"

#!/bin/sh
# Installs June's home server on a Mac or Linux machine, then starts the guided setup.
#
#   curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh
#
# In order, it:
#   1. installs uv (the tool that installs June) if it is missing: a pinned version, and its
#      installer is checked against a checksum first. It goes in your home folder, and its
#      installer adds that folder to your shell's PATH.
#   2. installs June with `uv tool install`, from the newest release tag of the GitHub
#      repository, with the dependency versions in server/uv.lock. If no release tag exists
#      yet it installs main and says so. When an allowed-signers file exists (see
#      server/docs/deploy.md) the tag's signature must check out first.
#      It copies that release's SOUL.md (June's personality) to ~/.june, unless one is there.
#   3. downloads Chromium, which June's browser uses.
#   4. runs `june setup`.
#
# It never uses sudo. Run it again to update June; your settings and data stay.
# Other branch, tag or commit (for developers): JUNE_REF=<ref>. Other repository: JUNE_REPO=<url>.
# Allowed-signers file: JUNE_ALLOWED_SIGNERS (default ~/.june/allowed_signers).
# Skip the guided setup: JUNE_SKIP_SETUP=1.

set -eu

REPO="${JUNE_REPO:-https://github.com/gi-os/june}"
REF="${JUNE_REF:-}"
SIGNERS="${JUNE_ALLOWED_SIGNERS:-$HOME/.june/allowed_signers}"

say() { printf '%s\n' "$*"; }
stop() { printf 'Install stopped: %s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Darwin | Linux) ;;
  *) stop "June runs on macOS and Linux, and this is $(uname -s)." ;;
esac

# uv fetches June with git.
if ! git --version >/dev/null 2>&1; then
  if [ "$(uname -s)" = Darwin ]; then
    stop "git is missing. Run: xcode-select --install   Then run this again."
  fi
  stop "git is missing. Install it with your package manager (for example: sudo apt install git). Then run this again."
fi

# uv's own installer, pinned to one version and checked against the checksum of the file that
# was reviewed, so what runs is what we looked at, not whatever the site serves today.
UV_VERSION="0.13.9"
UV_INSTALLER_SHA256="ccc888115ac831bd9c30855c1d4abeae32fce679701d2aac8e72eb0beffb41c2"

sha256() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d ' ' -f 1
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | cut -d ' ' -f 1
  else
    stop "sha256sum or shasum is needed to check the uv installer, and neither is here."
  fi
}

if ! command -v uv >/dev/null 2>&1; then
  say "Installing uv ${UV_VERSION}..."
  UV_INSTALLER="$(mktemp)"
  curl -fsSL "https://astral.sh/uv/${UV_VERSION}/install.sh" -o "$UV_INSTALLER" || stop "could not download the uv installer."
  if [ "$(sha256 "$UV_INSTALLER")" != "$UV_INSTALLER_SHA256" ]; then
    rm -f "$UV_INSTALLER"
    stop "the uv installer is not the file we checked, so it was not run."
  fi
  sh "$UV_INSTALLER"
  rm -f "$UV_INSTALLER"
  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  export PATH
  command -v uv >/dev/null 2>&1 || stop "uv did not install. See docs.astral.sh/uv, then run this again."
fi

# Which version. The newest release tag (v1.2.3, highest number), unless JUNE_REF says otherwise.
if [ -z "$REF" ]; then
  REF="$(git ls-remote --tags --refs "$REPO" 'v*' 2>/dev/null | sed 's|.*refs/tags/||' | sort -V | tail -n 1)" || REF=
  if [ -z "$REF" ]; then
    REF=main
    say "No release exists yet, so this installs main, which is not signed or checked. Use a release once there is one."
  fi
fi

say "Installing June ($REF)..."
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT INT TERM
git clone --quiet "$REPO" "$WORK/june" || stop "could not download June from $REPO."
# A name that is both a tag and a branch means the tag: the tag is what gets checked, so it is
# also what gets installed.
if git -C "$WORK/june" rev-parse --verify --quiet "refs/tags/$REF" >/dev/null; then
  IS_TAG=1
  git -C "$WORK/june" checkout --quiet --detach "refs/tags/$REF" || stop "could not check out $REF."
else
  IS_TAG=
  git -C "$WORK/june" checkout --quiet "$REF" || stop "$REF is not a branch, tag or commit of $REPO."
fi

# A release tag has to be signed by an allowed key, under the name it is published as. Without
# an allowed-signers file this is skipped, and it says so, because the owner has not set
# signing up on this machine yet.
if [ -s "$SIGNERS" ]; then
  if [ -n "$IS_TAG" ]; then
    INNER="$(git -C "$WORK/june" cat-file tag "refs/tags/$REF" 2>/dev/null | sed -n 's/^tag //p' | head -n 1)"
    [ "$INNER" = "$REF" ] &&
      git -C "$WORK/june" -c gpg.ssh.allowedSignersFile="$SIGNERS" verify-tag "refs/tags/$REF" >/dev/null 2>&1 ||
      stop "the tag $REF has no good signature from an allowed key, so it was not installed."
  else
    say "$REF is not a release tag, so its signature was not checked."
  fi
else
  say "No allowed-signers file at $SIGNERS, so the signature of $REF was not checked."
fi
COMMIT="$(git -C "$WORK/june" rev-parse HEAD)"

# Dependencies at the versions in uv.lock, not whatever is newest today.
CONSTRAINTS=
if [ -f "$WORK/june/server/uv.lock" ]; then
  uv export --project "$WORK/june/server" --locked --no-dev --no-emit-project --no-hashes \
    --quiet --output-file "$WORK/constraints.txt" || stop "could not read server/uv.lock."
  CONSTRAINTS="$WORK/constraints.txt"
else
  say "This version has no uv.lock, so its dependencies are not pinned."
fi

# --compile-bytecode: the first `june` command then starts at once, not after a long compile.
if [ -n "$CONSTRAINTS" ]; then
  uv tool install --force --reinstall --compile-bytecode --constraints "$CONSTRAINTS" \
    "git+${REPO}@${COMMIT}#subdirectory=server"
else
  uv tool install --force --reinstall --compile-bytecode "git+${REPO}@${COMMIT}#subdirectory=server"
fi

# June's personality file comes from the release that was just checked and installed, never from the network.
# An edited copy stays. (`june setup` only looks for the file: it downloads nothing.)
JUNE_DIR="${JUNE_HOME:-$HOME/.june}"
if [ ! -f "$WORK/june/SOUL.md" ]; then
  say "This version has no SOUL.md, so June runs without a personality file."
elif [ -e "$JUNE_DIR/SOUL.md" ]; then
  say "Keeping the SOUL.md in $JUNE_DIR."
elif mkdir -p "$JUNE_DIR" && cp "$WORK/june/SOUL.md" "$JUNE_DIR/SOUL.md"; then
  say "Saved June's personality file to $JUNE_DIR/SOUL.md."
else
  say "Could not save SOUL.md to $JUNE_DIR. June works without it. Copy it from the repository later."
fi

rm -rf "$WORK"

# Where uv puts the june command. If your shell does not look there yet, add it.
BIN="$(uv tool dir --bin 2>/dev/null || printf '%s' "$HOME/.local/bin")"
NEW_TERMINAL=
case ":$PATH:" in
  *":$BIN:"*) ;;
  *)
    uv tool update-shell >/dev/null 2>&1 || true
    PATH="$BIN:$PATH"
    export PATH
    NEW_TERMINAL=1
    ;;
esac

say "Downloading the browser June uses..."
june install-browser || say "That did not work. Run this later: june install-browser"

if [ -n "$NEW_TERMINAL" ]; then
  say "To use june from any window, open a new terminal window after setup."
fi

if [ -n "${JUNE_SKIP_SETUP:-}" ]; then
  say "Installed. Next, run: june setup"
  exit 0
fi

# When this script comes from curl, its input is the script itself. Setup asks
# questions, so give it the keyboard.
if (exec </dev/tty) 2>/dev/null; then
  exec june setup </dev/tty
fi
say "Installed. To finish, run: june setup"

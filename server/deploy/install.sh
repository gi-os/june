#!/bin/sh
# Installs June's home server on a Mac or Linux machine, then starts the guided setup.
#
#   curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh
#
# In order, it:
#   1. installs uv (the tool that installs June) if it is missing: a pinned version, and its
#      installer is checked against a checksum first. It goes in your home folder, and its
#      installer adds that folder to your shell's PATH.
#   2. installs June with `uv tool install`, from the GitHub repository.
#   3. downloads Chromium, which June's browser uses.
#   4. runs `june setup`.
#
# It never uses sudo. Run it again to update June; your settings and data stay.
# Other branch: JUNE_REF=<branch>. Other repository: JUNE_REPO=<url>.
# Skip the guided setup: JUNE_SKIP_SETUP=1.

set -eu

REPO="${JUNE_REPO:-https://github.com/gi-os/june}"
REF="${JUNE_REF:-main}"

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

say "Installing June..."
# --compile-bytecode: the first `june` command then starts at once, not after a long compile.
uv tool install --force --reinstall --compile-bytecode "git+${REPO}@${REF}#subdirectory=server"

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

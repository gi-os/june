#!/bin/sh
# Prototype: run June's whole server as its own macOS account, not as yours.
#
# Why: today June's browser and her commands run as you. A bad web page that gets past the
# browser, or a command she runs, can read everything you can: Documents, Keychain items you
# unlocked, SSH keys, Mail, Messages. As a separate standard account (no admin, home folder
# closed to everyone else) they can reach only June's own folder. Same idea as the locked VM
# in Meta's Muse, without a VM. Chromium's own sandbox also works there (it is off under
# Playwright's default), so turn it on with chromium_sandbox=True.
#
# This script changes nothing unless you pass --apply. By default it prints what it would run.
# It needs sudo for the steps that make the account and the service. It does not touch
# your own files, and it does not install June: that is one command as the new account (below).
#
#   sh dedicated-user.sh                 # show the plan
#   sh dedicated-user.sh --apply         # do it
#   JUNE_USER=junebox sh dedicated-user.sh --apply
#
# After it: sudo -u "$JUNE_USER" -H sh -c 'cd; JUNE_SKIP_SETUP=1 sh deploy/install.sh && june setup'
# Then look for what it cannot reach:  sh dedicated-user.sh --check
#
# Not covered, and to check on the real machine: headless Chromium under a launch daemon with
# no one logged in; reading Mail and Messages (use the `machines.mac` ssh read, or a folder
# you export read-only, never a login to your account).
set -eu

NAME="${JUNE_USER:-junebox}"
LABEL="io.github.gi-os.june-server"
PLIST="/Library/LaunchDaemons/$LABEL.plist"
APPLY=0
CHECK=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --check) CHECK=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

[ "$(uname -s)" = Darwin ] || { echo "This is for macOS." >&2; exit 1; }
[ "$(id -u)" -ne 0 ] || { echo "Run it as yourself; it asks for sudo where it needs it." >&2; exit 1; }
OWNER="$(id -un)"
HOMEDIR="/Users/$NAME"

run() {
  if [ "$APPLY" = 1 ]; then "$@"; else printf '+ %s\n' "$*"; fi
}

if [ "$CHECK" = 1 ]; then
  id "$NAME" >/dev/null 2>&1 || { echo "There is no account named $NAME yet." >&2; exit 1; }
  # Ask for the password once, up front, so a probe that fails means the account was refused,
  # not that sudo had no password to work with.
  sudo -v || exit 1
  sudo -n -u "$NAME" true || { echo "Could not run a command as $NAME." >&2; exit 1; }
  OPEN=0
  echo "As $NAME, your private folders should all be refused:"
  for path in "$HOME/Documents" "$HOME/.ssh" "$HOME/Library/Keychains" "$HOME/Library/Messages" "$HOME/Library/Mail"; do
    if [ ! -e "$path" ]; then echo "none     $path (not there)"; continue; fi
    if sudo -n -u "$NAME" ls "$path" >/dev/null 2>&1; then echo "OPEN     $path"; OPEN=1; else echo "blocked  $path"; fi
  done
  echo "And these should work:"
  sudo -n -u "$NAME" -H sh -c 'cd && ls -d . >/dev/null' && echo "ok       its own home" || { echo "FAILED   its own home"; OPEN=1; }
  if sudo -n -u "$NAME" id -Gn | grep -qw admin; then echo "OPEN     the account is an admin"; OPEN=1; else echo "ok       not an admin"; fi
  exit "$OPEN"
fi

echo "Plan: account '$NAME', home $HOMEDIR, service $LABEL (owner: $OWNER)"
[ "$APPLY" = 1 ] || echo "(dry run: nothing is changed. Pass --apply to do it.)"

# 1. The account: a standard user, hidden from the login window. sysadminctl asks for its
#    password; use a long random one and do not keep it, nothing needs to log in as it.
if ! id "$NAME" >/dev/null 2>&1; then
  run sudo sysadminctl -addUser "$NAME" -fullName "June" -home "$HOMEDIR" -shell /bin/zsh -password -
  run sudo dscl . -create "/Users/$NAME" IsHidden 1
else
  echo "Account $NAME already exists; leaving it as it is."
fi

# 2. Closed doors. Its home is its own; yours must be closed to it (macOS keeps Documents and
#    Library closed already, but a folder you made, like ~/code, is open unless your home is).
run sudo chmod 700 "$HOMEDIR"
run chmod 700 "$HOME"
run sudo -u "$NAME" -H mkdir -p -m 700 "$HOMEDIR/june" "$HOMEDIR/june/config" "$HOMEDIR/june/data" "$HOMEDIR/Library/Logs"

# 3. The service: a launch daemon that runs as the account. It starts at boot, with nobody
#    logged in, and again if it stops. Limits so a runaway cannot take the whole Mac.
TMP="$(mktemp)"
cat > "$TMP" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>UserName</key><string>$NAME</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HOMEDIR/.local/bin/june-server</string>
    <string>--config</string><string>$HOMEDIR/june/config/june.local.toml</string>
  </array>
  <key>WorkingDirectory</key><string>$HOMEDIR/june</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key><string>$HOMEDIR</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$HOMEDIR/.local/bin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>SoftResourceLimits</key><dict><key>NumberOfFiles</key><integer>4096</integer></dict>
  <key>StandardOutPath</key><string>$HOMEDIR/Library/Logs/june-server.log</string>
  <key>StandardErrorPath</key><string>$HOMEDIR/Library/Logs/june-server.log</string>
</dict>
</plist>
PLIST
if [ "$APPLY" = 1 ]; then
  sudo install -o root -g wheel -m 644 "$TMP" "$PLIST"
  rm -f "$TMP"
else
  rm -f "$TMP"
  echo "+ write $PLIST (root:wheel 644): runs $HOMEDIR/.local/bin/june-server as $NAME"
fi
run sudo launchctl bootstrap system "$PLIST"

echo
echo "Next: install June as $NAME, then run setup there."
echo "  sudo -u $NAME -H sh -c 'cd; curl -fsSL <install.sh, pinned to a release tag> | JUNE_SKIP_SETUP=1 sh; june setup'"
echo "Then: sh $0 --check"

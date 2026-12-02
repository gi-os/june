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
#
# Zones (server/docs/zones.md). Once June runs as her own account, --zones moves her secrets and
# her Messages reader out of it too, into two more accounts: Keys (the Bitwarden session and the
# Claude key) and the reader (the one program with Full Disk Access). June's server is then left
# with no secret on disk and no Full Disk Access. --undo-zones moves them back. Both are dry runs
# unless you add --apply, like the rest of this script.
#
#   sh dedicated-user.sh --zones                # show the plan
#   sh dedicated-user.sh --zones --apply        # do it (sudo)
#   sh dedicated-user.sh --undo-zones --apply   # move everything back into June's own account
#   sh dedicated-user.sh --check                # what each account can and cannot reach
#
# JUNE_KEYS_USER (junekeys), JUNE_READER_USER (junereader) and JUNE_CORE_GROUP (junecore) change
# the names. JUNE_READER_USER="$(id -un)" runs the reader as you instead, with no read rules on
# your Messages folder (see zones.md for what that trades).
set -eu

NAME="${JUNE_USER:-junebox}"
KEYS="${JUNE_KEYS_USER:-junekeys}"
READER="${JUNE_READER_USER:-junereader}"
GROUP="${JUNE_CORE_GROUP:-junecore}"
LABEL="io.github.gi-os.june-server"
PLIST="/Library/LaunchDaemons/$LABEL.plist"
KEYS_LABEL="io.github.gi-os.june-keys"
READER_LABEL="io.github.gi-os.june-reader"
APPLY=0
CHECK=0
ZONES=0
UNDO=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --check) CHECK=1 ;;
    --zones) ZONES=1 ;;
    --undo-zones) UNDO=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

[ "$(uname -s)" = Darwin ] || { echo "This is for macOS." >&2; exit 1; }
[ "$(id -u)" -ne 0 ] || { echo "Run it as yourself; it asks for sudo where it needs it." >&2; exit 1; }
OWNER="$(id -un)"
HOMEDIR="/Users/$NAME"

# Where the zones live.
CORE_DATA="${JUNE_CORE_DATA:-$HOMEDIR/june/data}"
CORE_CONFIG="${JUNE_CORE_CONFIG:-$HOMEDIR/june/config/june.local.toml}"
KEYS_HOME="/Users/$KEYS"
KEYS_DIR="$KEYS_HOME/keys"                     # Keys' own: secrets/, bitwarden/, ledger.json, keys.log (700)
RUNDIR="/var/june"                            # the sockets: keys/ and readers/ (710, group $GROUP)
LIBEXEC="/usr/local/libexec/june"             # the copy of June that Keys and the reader run (root, 755)
ETC="/Library/Application Support/June"       # keys.toml (root, 644: nothing in it is a secret)
PY="$LIBEXEC/venv/bin/python"
SITE="$LIBEXEC/venv/lib/python3.12/site-packages"
SOURCE="$(cd "$(dirname "$0")/.." && pwd)"     # this checkout's server/: what gets installed for them
DEPLOY="$SOURCE/deploy"
MESSAGES="$HOME/Library/Messages"
BW="$(command -v bw || echo /opt/homebrew/bin/bw)"
DAILY=""
EACH=""

run() {
  if [ "$APPLY" = 1 ]; then "$@"; else printf '+ %s\n' "$*"; fi
}

# Fill in an example from deploy/ and install it, owned by root.
install_from() {  # example, destination, mode[, what to call it]
  if [ "$APPLY" = 1 ]; then
    tmp="$(mktemp)"
    sed -e "s|JUNE_KEYS_USER|$KEYS|g" -e "s|JUNE_READER_USER|$READER|g" -e "s|JUNE_CORE_USER|$NAME|g" \
        -e "s|JUNE_KEYS_HOME|$KEYS_HOME|g" -e "s|JUNE_LIBEXEC|$LIBEXEC|g" -e "s|JUNE_ETC|$ETC|g" \
        -e "s|JUNE_OWNER_HOME|$HOME|g" -e "s|JUNE_SITE_PACKAGES|$SITE|g" -e "s|JUNE_CORE_DATA|$CORE_DATA|g" \
        -e "s|JUNE_BW|$BW|g" -e "s|JUNE_DAILY_CAP|$DAILY|g" -e "s|JUNE_PER_PURCHASE_CAP|$EACH|g" "$1" > "$tmp"
    sudo install -o root -g wheel -m "$3" "$tmp" "$2"
    rm -f "$tmp"
  else
    printf '+ write %s (root:wheel %s) from deploy/%s\n' "$2" "$3" "${4:-$(basename "$1")}"
  fi
}

# June's settings, changed as June's account with June's own writer (it keeps a .bak of the file).
core_settings() {  # a Python dict of changes
  run sudo -u "$NAME" "$PY" -I -c "from pathlib import Path; from june_server.tomlwrite import update_file, DELETE; update_file(Path('$CORE_CONFIG'), $1)"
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
  # With the zones on: each account reaches its own things and nothing of the others'.
  refused() {  # account, path
    if [ ! -e "$2" ] && ! sudo -n test -e "$2"; then echo "none     $2 (not there)"; return; fi
    if sudo -n -u "$1" ls "$2" >/dev/null 2>&1; then echo "OPEN     $2 (as $1)"; OPEN=1; else echo "blocked  $2 (as $1)"; fi
  }
  if id "$KEYS" >/dev/null 2>&1; then
    echo "Zones: June's server must not reach Keys' secrets or your Messages, and Keys not June's settings:"
    refused "$NAME" "$KEYS_DIR/secrets"
    refused "$NAME" "$MESSAGES"
    refused "$KEYS" "$HOMEDIR/june/config"
    refused "$KEYS" "$MESSAGES"
    if id "$READER" >/dev/null 2>&1 && [ "$READER" != "$OWNER" ]; then
      refused "$READER" "$KEYS_DIR/secrets"
      refused "$READER" "$HOMEDIR/june"
    fi
    if sudo -n -u "$NAME" test -w "$RUNDIR/keys/keys.sock"; then echo "ok       June's server can reach Keys"; else echo "FAILED   June's server can't reach $RUNDIR/keys/keys.sock"; OPEN=1; fi
    for who in "$KEYS" "$READER"; do
      if [ "$who" != "$OWNER" ] && sudo -n -u "$who" id -Gn | grep -qw admin; then echo "OPEN     $who is an admin"; OPEN=1; fi
    done
    if sudo -n -u "$NAME" test -w "$PY"; then echo "OPEN     June's server can change the program Keys runs"; OPEN=1; else echo "ok       Keys' program is out of June's reach"; fi
  fi
  exit "$OPEN"
fi

if [ "$ZONES" = 1 ]; then
  echo "Plan: Keys as '$KEYS', the Messages reader as '$READER', both reachable only by '$NAME' (group $GROUP)"
  [ "$APPLY" = 1 ] || echo "(dry run: nothing is changed. Pass --apply to do it.)"
  if ! id "$NAME" >/dev/null 2>&1; then
    [ "$APPLY" = 0 ] || { echo "Make June's own account first: sh $0 --apply" >&2; exit 1; }
    echo "(June's own account $NAME isn't there yet: make it first with sh $0 --apply)"
  fi
  UV="$(command -v uv || true)"
  [ -n "$UV" ] || [ "$APPLY" = 0 ] || { echo "Install uv first (https://docs.astral.sh/uv/)." >&2; exit 1; }
  UV="${UV:-uv}"

  # 1. Two more standard accounts, hidden, no admin, no shell. A group with only June's server in it.
  for who in "$KEYS" "$READER"; do
    [ "$who" != "$OWNER" ] || continue
    if ! id "$who" >/dev/null 2>&1; then
      run sudo sysadminctl -addUser "$who" -fullName "June ($who)" -home "/Users/$who" -shell /usr/bin/false -password -
      run sudo dscl . -create "/Users/$who" IsHidden 1
      run sudo createhomedir -c -u "$who"
    fi
    run sudo chmod 700 "/Users/$who"
  done
  dseditgroup -o read "$GROUP" >/dev/null 2>&1 || run sudo dseditgroup -o create -r "June's server" "$GROUP"
  run sudo dseditgroup -o edit -a "$NAME" -t user "$GROUP"

  # 2. Folders: who owns which, with which mode.
  run sudo install -d -o "$KEYS" -g staff -m 700 "$KEYS_DIR" "$KEYS_DIR/secrets" "$KEYS_DIR/bitwarden"
  run sudo install -d -o root -g wheel -m 755 "$RUNDIR" "$LIBEXEC" "$LIBEXEC/bin" "$ETC"
  run sudo install -d -o "$KEYS" -g "$GROUP" -m 710 "$RUNDIR/keys"
  run sudo install -d -o "$READER" -g "$GROUP" -m 710 "$RUNDIR/readers"

  # 3. June's own copy for Keys and the reader, owned by root, so June's server can't change the code
  #    they run. Only June's packages: they use the standard library and nothing else.
  run sudo env UV_PYTHON_INSTALL_DIR="$LIBEXEC/python" "$UV" venv --python 3.12 --python-preference only-managed "$LIBEXEC/venv"
  run sudo "$UV" pip install --python "$PY" --no-deps "$SOURCE"
  #    The reader's own Python: a copy only the reader runs, signed for this Mac alone, so the Full Disk
  #    Access you give it names this program and no other (not the Python June's server runs).
  if [ "$APPLY" = 1 ]; then
    REAL="$(readlink -f "$PY")"
    sudo cp "$REAL" "$(dirname "$REAL")/june-reader-python"
    sudo codesign --force --sign - --identifier io.github.gi-os.june-reader "$(dirname "$REAL")/june-reader-python"
    sudo ln -sf "$(dirname "$REAL")/june-reader-python" "$LIBEXEC/bin/june-reader-python"
  else
    echo "+ copy the venv's Python to june-reader-python beside it, sign it (codesign -s -), link it as $LIBEXEC/bin/june-reader-python"
  fi

  # 4. Keys' settings, with the spending caps June's settings have.
  CAPS=""
  if [ "$APPLY" = 1 ]; then
    CAPS="$(sudo -u "$NAME" "$PY" -I -c "import sys, tomllib; a = tomllib.load(open(sys.argv[1], 'rb')).get('actions', {}); print(str(a.get('daily_spending_cap', '')).strip(), str(a.get('per_purchase_cap', '')).strip())" "$CORE_CONFIG" 2>/dev/null || true)"
  fi
  DAILY="$(echo "$CAPS" | awk '{print $1}')"
  EACH="$(echo "$CAPS" | awk '{print $2}')"
  install_from "$DEPLOY/keys.example.toml" "$ETC/keys.toml" 644 "keys.example.toml, with the caps under [actions] in June's settings"
  if [ "$APPLY" = 1 ] && { [ -z "$DAILY" ] || [ -z "$EACH" ]; }; then
    echo "Note: June's settings lack daily_spending_cap or per_purchase_cap, so Keys gives out no card until both are set in $ETC/keys.toml."
  fi

  # 5. The secrets move to Keys: the Claude key, and the Bitwarden session goes (you unlock it again as Keys).
  run sudo sh -c "if [ -f '$CORE_DATA/secrets/anthropic_key' ]; then mv '$CORE_DATA/secrets/anthropic_key' '$KEYS_DIR/secrets/anthropic_key' && chown '$KEYS' '$KEYS_DIR/secrets/anthropic_key' && chmod 600 '$KEYS_DIR/secrets/anthropic_key'; fi"
  run sudo rm -f "$CORE_DATA/secrets/bw_session"

  # 6. Read rules. Keys reads June's audit log (to check the gate's records) and nothing else of hers.
  run sudo -u "$NAME" sh -c "umask 077; touch '$CORE_DATA/audit.jsonl'"
  run sudo chmod +a "user:$KEYS allow search" "$HOMEDIR" "$HOMEDIR/june" "$CORE_DATA"
  run sudo chmod +a "user:$KEYS allow read,readattr" "$CORE_DATA/audit.jsonl"
  #    The reader reads your Messages folder and nothing else of yours. Your Terminal needs Full Disk
  #    Access for this step (System Settings, Privacy & Security), since macOS guards that folder.
  if [ "$READER" != "$OWNER" ]; then
    run chmod +a "user:$READER allow search" "$HOME" "$HOME/Library"
    run chmod +a "user:$READER allow list,search,readattr" "$MESSAGES"
    run chmod +a "user:$READER allow read,readattr,file_inherit,only_inherit" "$MESSAGES"
    for file in "$MESSAGES/chat.db" "$MESSAGES/chat.db-wal" "$MESSAGES/chat.db-shm"; do
      [ "$APPLY" = 0 ] || [ -e "$file" ] || continue
      run chmod +a "user:$READER allow read,readattr" "$file"
    done
  fi

  # 7. The two services, as launch daemons under their accounts.
  install_from "$DEPLOY/june-keys.example.plist" "/Library/LaunchDaemons/$KEYS_LABEL.plist" 644
  install_from "$DEPLOY/june-reader.example.plist" "/Library/LaunchDaemons/$READER_LABEL.plist" 644
  run sudo launchctl bootstrap system "/Library/LaunchDaemons/$KEYS_LABEL.plist"
  run sudo launchctl bootstrap system "/Library/LaunchDaemons/$READER_LABEL.plist"

  # 8. June's settings: ask Keys and the reader. Then restart June.
  core_settings "{'zones': {'keys_socket': '$RUNDIR/keys/keys.sock', 'claude_key': 'anthropic'}, 'inbox': {'chat_db': '$RUNDIR/readers/messages.sock'}}"
  run sudo launchctl kickstart -k "system/$LABEL"

  echo
  echo "Then, yourself:"
  echo "  1. Unlock Bitwarden for Keys (it logs in on its own; June's server no longer can):"
  echo "     sudo -u $KEYS -H sh -c 'export BITWARDENCLI_APPDATA_DIR=\$HOME/keys/bitwarden; bw login && bw unlock --raw > \$HOME/keys/secrets/bw_session && chmod 600 \$HOME/keys/secrets/bw_session'"
  echo "  2. Give Full Disk Access to $LIBEXEC/bin/june-reader-python (System Settings, Privacy & Security,"
  echo "     Full Disk Access, +). Take it away from what ran June before (Terminal, uv, python)."
  echo "  3. sudo launchctl kickstart -k system/$READER_LABEL"
  echo "  4. sudo -u $NAME -H june doctor     # Zones: on, and the Hardening lines"
  echo "  5. sh $0 --check"
  exit 0
fi

if [ "$UNDO" = 1 ]; then
  echo "Plan: move June's secrets and Messages back into '$NAME', and stop Keys and the reader"
  [ "$APPLY" = 1 ] || echo "(dry run: nothing is changed. Pass --apply to do it.)"
  # 1. June's settings first, so nothing asks a zone that is about to stop.
  core_settings "{'zones': DELETE, 'inbox': {'chat_db': DELETE}}"
  # 2. Stop the services and take them away.
  run sudo launchctl bootout "system/$KEYS_LABEL"
  run sudo launchctl bootout "system/$READER_LABEL"
  run sudo rm -f "/Library/LaunchDaemons/$KEYS_LABEL.plist" "/Library/LaunchDaemons/$READER_LABEL.plist"
  # 3. The Claude key back to June's folder; the Bitwarden session is dropped (unlock it again as June).
  run sudo sh -c "if [ -f '$KEYS_DIR/secrets/anthropic_key' ]; then mv '$KEYS_DIR/secrets/anthropic_key' '$CORE_DATA/secrets/anthropic_key' && chown '$NAME' '$CORE_DATA/secrets/anthropic_key' && chmod 600 '$CORE_DATA/secrets/anthropic_key'; fi"
  run sudo rm -f "$KEYS_DIR/secrets/bw_session"
  # 4. The read rules off.
  run sudo chmod -a "user:$KEYS allow read,readattr" "$CORE_DATA/audit.jsonl"
  run sudo chmod -a "user:$KEYS allow search" "$CORE_DATA" "$HOMEDIR/june" "$HOMEDIR"
  if [ "$READER" != "$OWNER" ]; then
    for file in "$MESSAGES/chat.db" "$MESSAGES/chat.db-wal" "$MESSAGES/chat.db-shm"; do
      [ "$APPLY" = 0 ] || [ -e "$file" ] || continue
      run chmod -a "user:$READER allow read,readattr" "$file"
    done
    run chmod -a "user:$READER allow read,readattr,file_inherit,only_inherit" "$MESSAGES"
    run chmod -a "user:$READER allow list,search,readattr" "$MESSAGES"
    run chmod -a "user:$READER allow search" "$HOME/Library" "$HOME"
  fi
  # 5. Restart June, reading her secrets herself again.
  run sudo launchctl kickstart -k "system/$LABEL"
  echo
  echo "Then, yourself: unlock Bitwarden for June again, as $NAME:"
  echo "  sudo -u $NAME -H sh -c 'bw unlock --raw > $CORE_DATA/secrets/bw_session && chmod 600 $CORE_DATA/secrets/bw_session'"
  echo "The accounts $KEYS and $READER, the group $GROUP, $LIBEXEC and $ETC stay. To remove them too:"
  echo "  sudo sysadminctl -deleteUser $KEYS; sudo sysadminctl -deleteUser $READER; sudo dseditgroup -o delete $GROUP"
  echo "  sudo rm -rf $LIBEXEC '$ETC' $RUNDIR"
  exit 0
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

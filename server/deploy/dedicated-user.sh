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

# A read rule, added once (running again adds no second copy), and taken off however many there are.
# The first word is the account whose files they are, and the rule is set as that account, never as
# root: a link June's account put in place can only lead to what that account could change anyway.
allow() {  # files-owner account rights path...
  as=""; [ "$1" = "$OWNER" ] || as="sudo -u $1"
  who="$2"; rights="$3"; shift 3
  for path in "$@"; do
    if [ "$APPLY" = 1 ] && $as ls -led "$path" 2>/dev/null | grep -q "user:$who allow $rights\$"; then continue; fi
    run $as chmod +a "user:$who allow $rights" "$path"
  done
}
disallow() {  # files-owner account rights path...
  as=""; [ "$1" = "$OWNER" ] || as="sudo -u $1"
  who="$2"; rights="$3"; shift 3
  for path in "$@"; do
    if [ "$APPLY" = 1 ]; then
      while $as chmod -a "user:$who allow $rights" "$path" 2>/dev/null; do :; done
    else
      printf '+ %s chmod -a "user:%s allow %s" %s\n' "${as:-}" "$who" "$rights" "$path"
    fi
  done
}

# Copy a secret from one account to another without root ever opening either path: read as the one,
# written as the other into a new file of its own beside the target (600), and put in place only when
# it isn't empty.
WRITE_PRIVATE='
umask 077
staged="$(mktemp "$(dirname "$1")/.june-handover.XXXXXX")" || exit 1
if cat > "$staged" && [ -s "$staged" ]; then mv "$staged" "$1"; else rm -f "$staged"; exit 1; fi
'
hand_over() {  # from-account from-path to-account to-path
  sudo -u "$1" cat "$2" | sudo -u "$3" sh -c "$WRITE_PRIVATE" _ "$4"
}

# A launch daemon, loaded again if it already is (running --zones again after an update).
load() {  # label
  if [ "$APPLY" = 1 ] && sudo launchctl print "system/$1" >/dev/null 2>&1; then
    sudo launchctl bootout "system/$1" || true
  fi
  run sudo launchctl bootstrap system "/Library/LaunchDaemons/$1.plist"
}

# June's settings, changed as June's account with June's own writer (it keeps a .bak of the file).
# Turning zones on keeps a chat_db that was set as [zones] chat_db_before; turning them off puts it back.
ZONES_ON='
import sys
from pathlib import Path
from june_server.tomlwrite import read, update_file
path = Path(sys.argv[1])
before = str(read(path).get("inbox", {}).get("chat_db") or "")
zones = {"keys_socket": sys.argv[2], "claude_key": "anthropic"}
if before and not before.endswith(".sock"):
    zones["chat_db_before"] = before
update_file(path, {"zones": zones, "inbox": {"chat_db": sys.argv[3]}})
'
ZONES_OFF='
import sys
from pathlib import Path
from june_server.tomlwrite import DELETE, read, update_file
path = Path(sys.argv[1])
before = read(path).get("zones", {}).get("chat_db_before")
update_file(path, {"zones": DELETE, "inbox": {"chat_db": before or DELETE}})
'
# The spending caps in June's settings, as plain amounts ("-" when one isn't an amount).
CAPS_OF='
import sys, tomllib
from decimal import Decimal, InvalidOperation
actions = tomllib.load(open(sys.argv[1], "rb")).get("actions", {})
def amount(value):
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return "-"
    return format(number.normalize(), "f") if number.is_finite() and number >= 0 else "-"
print(amount(actions.get("daily_spending_cap", "")), amount(actions.get("per_purchase_cap", "")))
'
# The Claude key file June's settings name ([claude] api_key_file, under the data folder when relative), or "".
KEY_FILE='
import sys, tomllib
from pathlib import Path
name = str(tomllib.load(open(sys.argv[1], "rb")).get("claude", {}).get("api_key_file") or "").strip()
path = Path(name).expanduser() if name else None
print("" if path is None else path if path.is_absolute() else Path(sys.argv[2]) / path)
'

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
  [ "$APPLY" = 1 ] && [ -x "$PY" ] || run sudo env UV_PYTHON_INSTALL_DIR="$LIBEXEC/python" "$UV" venv --python 3.12 --python-preference only-managed "$LIBEXEC/venv"
  run sudo "$UV" pip install --python "$PY" --no-deps --reinstall "$SOURCE"
  #    The reader's own Python: a copy only the reader runs, signed for this Mac alone, so the Full Disk
  #    Access you give it names this program and no other (not the Python June's server runs).
  #    Made once: a new copy would be a new program to macOS, and would need Full Disk Access again.
  if [ "$APPLY" = 1 ] && [ -e "$LIBEXEC/bin/june-reader-python" ]; then
    :
  elif [ "$APPLY" = 1 ]; then
    REAL="$(readlink -f "$PY")"
    sudo cp "$REAL" "$(dirname "$REAL")/june-reader-python"
    sudo codesign --force --sign - --identifier io.github.gi-os.june-reader "$(dirname "$REAL")/june-reader-python"
    sudo ln -sf "$(dirname "$REAL")/june-reader-python" "$LIBEXEC/bin/june-reader-python"
  else
    echo "+ copy the venv's Python to june-reader-python beside it, sign it (codesign -s -), link it as $LIBEXEC/bin/june-reader-python"
  fi

  #    Before anything else changes: the Claude key file June's settings name must be a plain file.
  #    June's settings are hers to write, so nothing read from them goes into a command line here.
  CLAUDE_FILE=""
  if [ "$APPLY" = 1 ]; then
    CLAUDE_FILE="$(sudo -u "$NAME" "$PY" -I -c "$KEY_FILE" "$CORE_CONFIG" "$CORE_DATA")"
    if [ -n "$CLAUDE_FILE" ] && sudo -u "$NAME" test -L "$CLAUDE_FILE"; then
      echo "The Claude key file June's settings name is a link. Put the key itself there (a plain file, chmod 600), then run this again." >&2
      exit 1
    fi
    if [ -n "$CLAUDE_FILE" ] && sudo -u "$NAME" test -f "$CLAUDE_FILE" && ! sudo -u "$NAME" test -w "$(dirname "$CLAUDE_FILE")"; then
      echo "June's account can't remove the Claude key file from its folder, so it can't be moved to Keys. Move it by hand (server/docs/zones.md), then run this again." >&2
      exit 1
    fi
  fi

  # 4. Keys' settings, made once, with the spending caps June's settings have. Later runs leave them.
  if [ "$APPLY" = 1 ] && [ -f "$ETC/keys.toml" ]; then
    echo "$ETC/keys.toml is there already; left as it is (deploy/keys.example.toml shows any new settings)."
  else
    if [ "$APPLY" = 1 ]; then
      CAPS="$(sudo -u "$NAME" "$PY" -I -c "$CAPS_OF" "$CORE_CONFIG" 2>/dev/null || true)"
      DAILY="$(echo "$CAPS" | awk 'NR == 1 {print $1}')"
      EACH="$(echo "$CAPS" | awk 'NR == 1 {print $2}')"
      # Only an amount goes into Keys' settings: anything else is dropped.
      case "$DAILY" in ''|*[!0-9.]*) DAILY="" ;; esac
      case "$EACH" in ''|*[!0-9.]*) EACH="" ;; esac
    fi
    install_from "$DEPLOY/keys.example.toml" "$ETC/keys.toml" 644 "keys.example.toml, with the caps under [actions] in June's settings"
    if [ "$APPLY" = 1 ] && { [ -z "$DAILY" ] || [ -z "$EACH" ]; }; then
      echo "Note: June's settings have no daily_spending_cap or per_purchase_cap amount, so Keys gives out no card until both are set in $ETC/keys.toml."
    fi
  fi

  # 5. The secrets move to Keys: the Claude key file June's settings name, and the Bitwarden session goes
  #    (you unlock it again as Keys).
  if [ "$APPLY" = 1 ]; then
    if [ -n "$CLAUDE_FILE" ] && sudo -u "$NAME" test -f "$CLAUDE_FILE"; then
      hand_over "$NAME" "$CLAUDE_FILE" "$KEYS" "$KEYS_DIR/secrets/anthropic_key"
      sudo -u "$NAME" rm -f "$CLAUDE_FILE"
    elif ! sudo -u "$KEYS" test -s "$KEYS_DIR/secrets/anthropic_key"; then
      echo "Note: Keys has no Claude key, and June's settings name no key file (it may come from an environment variable). Give it to Keys by hand: see server/docs/zones.md."
    fi
  else
    echo "+ copy the Claude key file that [claude] api_key_file names (under $CORE_DATA when relative) to $KEYS_DIR/secrets/anthropic_key, read as $NAME and written as $KEYS, then delete it as $NAME"
  fi
  run sudo -u "$NAME" rm -f "$CORE_DATA/secrets/bw_session"

  # 6. Read rules. Keys reads June's audit log (to check the gate's records) and nothing else of hers.
  run sudo -u "$NAME" sh -c 'umask 077; touch "$1"' _ "$CORE_DATA/audit.jsonl"
  allow "$NAME" "$KEYS" search "$HOMEDIR" "$HOMEDIR/june" "$CORE_DATA"
  allow "$NAME" "$KEYS" read,readattr "$CORE_DATA/audit.jsonl"
  #    The reader reads your Messages folder and nothing else of yours. Your Terminal needs Full Disk
  #    Access for this step (System Settings, Privacy & Security), since macOS guards that folder.
  if [ "$READER" != "$OWNER" ]; then
    allow "$OWNER" "$READER" search "$HOME" "$HOME/Library"
    allow "$OWNER" "$READER" list,search,readattr "$MESSAGES"
    allow "$OWNER" "$READER" read,readattr,file_inherit,only_inherit "$MESSAGES"
    for file in "$MESSAGES/chat.db" "$MESSAGES/chat.db-wal" "$MESSAGES/chat.db-shm"; do
      [ "$APPLY" = 0 ] || [ -e "$file" ] || continue
      allow "$OWNER" "$READER" read,readattr "$file"
    done
  fi

  #    Out of Time Machine: Keys' folder, and June's browser profile and secrets folder. The browser's
  #    cookies are locked with a key anyone can know, so a backup copy of the profile signs in as you.
  #    June's two folders are made now (as June's account, 700) if the browser hasn't run yet, so the
  #    mark is there before anything is in them. Each is marked by the account it belongs to; running
  #    again changes nothing.
  if [ "$APPLY" = 0 ] || sudo -u "$NAME" test -d "$CORE_DATA"; then
    run sudo -u "$NAME" mkdir -p -m 700 "$CORE_DATA/browser" "$CORE_DATA/secrets"
  fi
  for spot in "$KEYS:$KEYS_DIR" "$NAME:$CORE_DATA/browser" "$NAME:$CORE_DATA/secrets"; do
    who="${spot%%:*}"; path="${spot#*:}"
    if [ "$APPLY" = 1 ] && ! sudo -u "$who" test -e "$path"; then continue; fi
    run sudo -u "$who" tmutil addexclusion "$path" || printf "Note: couldn't keep %s out of Time Machine. Run: sudo -u %s tmutil addexclusion '%s'\n" "$path" "$who" "$path"
  done

  # 7. The two services, as launch daemons under their accounts.
  install_from "$DEPLOY/june-keys.example.plist" "/Library/LaunchDaemons/$KEYS_LABEL.plist" 644
  install_from "$DEPLOY/june-reader.example.plist" "/Library/LaunchDaemons/$READER_LABEL.plist" 644
  load "$KEYS_LABEL"
  load "$READER_LABEL"

  # 8. June's settings: ask Keys and the reader. Then restart June.
  if [ "$APPLY" = 1 ]; then
    sudo -u "$NAME" "$PY" -I -c "$ZONES_ON" "$CORE_CONFIG" "$RUNDIR/keys/keys.sock" "$RUNDIR/readers/messages.sock"
  else
    echo "+ set [zones] keys_socket = \"$RUNDIR/keys/keys.sock\" and [inbox] chat_db = \"$RUNDIR/readers/messages.sock\" in $CORE_CONFIG (as $NAME; a chat_db set before is kept as [zones] chat_db_before)"
  fi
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
  if [ "$APPLY" = 1 ]; then
    sudo -u "$NAME" "$PY" -I -c "$ZONES_OFF" "$CORE_CONFIG"
  else
    echo "+ take [zones] out of $CORE_CONFIG and put back the chat_db it replaced (as $NAME)"
  fi
  # 2. Stop the services and take them away.
  run sudo launchctl bootout "system/$KEYS_LABEL" || true
  run sudo launchctl bootout "system/$READER_LABEL" || true
  run sudo rm -f "/Library/LaunchDaemons/$KEYS_LABEL.plist" "/Library/LaunchDaemons/$READER_LABEL.plist"
  # 3. The Claude key back to June's folder; the Bitwarden session is dropped (unlock it again as June).
  if [ "$APPLY" = 1 ]; then
    CLAUDE_FILE="$(sudo -u "$NAME" "$PY" -I -c "$KEY_FILE" "$CORE_CONFIG" "$CORE_DATA")"
    CLAUDE_FILE="${CLAUDE_FILE:-$CORE_DATA/secrets/anthropic_key}"
    if sudo -u "$KEYS" test -s "$KEYS_DIR/secrets/anthropic_key"; then
      sudo -u "$NAME" mkdir -p -m 700 "$(dirname "$CLAUDE_FILE")"
      hand_over "$KEYS" "$KEYS_DIR/secrets/anthropic_key" "$NAME" "$CLAUDE_FILE"
      sudo -u "$KEYS" rm -f "$KEYS_DIR/secrets/anthropic_key"
    fi
  else
    echo "+ copy $KEYS_DIR/secrets/anthropic_key back to the file [claude] api_key_file names, read as $KEYS and written as $NAME, then delete it as $KEYS"
  fi
  run sudo -u "$KEYS" rm -f "$KEYS_DIR/secrets/bw_session"
  # Outlook's tokens: nothing can use them once Keys is gone, so they go too (June asks you to sign in to Outlook again).
  run sudo -u "$KEYS" rm -f "$KEYS_DIR/secrets/outlook.json" "$KEYS_DIR/secrets/outlook.floor"
  # 4. The read rules off.
  disallow "$NAME" "$KEYS" read,readattr "$CORE_DATA/audit.jsonl"
  disallow "$NAME" "$KEYS" search "$CORE_DATA" "$HOMEDIR/june" "$HOMEDIR"
  if [ "$READER" != "$OWNER" ]; then
    for file in "$MESSAGES/chat.db" "$MESSAGES/chat.db-wal" "$MESSAGES/chat.db-shm"; do
      [ "$APPLY" = 0 ] || [ -e "$file" ] || continue
      disallow "$OWNER" "$READER" read,readattr "$file"
    done
    disallow "$OWNER" "$READER" read,readattr,file_inherit,only_inherit "$MESSAGES"
    disallow "$OWNER" "$READER" list,search,readattr "$MESSAGES"
    disallow "$OWNER" "$READER" search "$HOME/Library" "$HOME"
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

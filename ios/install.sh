#!/bin/zsh
# Builds June and installs it on the iPhone plugged into this Mac.
#
# Once: sign in to Xcode with your Apple ID (Xcode > Settings > Accounts), plug the iPhone in
# by cable, tap Trust, and turn on Developer Mode (Settings > Privacy & Security > Developer Mode).
#
# Then: ios/install.sh            (or: JUNE_TEAM=ABCDE12345 ios/install.sh to pick a team)
#
# This is for your own phone, signed with a free Apple ID. It ignores the team and bundle ID in
# Config/Signing.xcconfig, which are for TestFlight and the App Store (ios/release.sh, docs/app-store.md).
# It builds without the Push Notifications entitlement, which a free Apple ID can't sign.
# It uses the bundle ID from Config/June.xcconfig, or JUNE_BUNDLE_ID if you set one.
set -euo pipefail
cd "${0:A:h}"

# Use full Xcode even when the command line tools are selected system-wide.
if [[ "$(xcode-select -p)" != *Xcode.app* ]]; then
  export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
fi

say() { print -P "%B$1%b"; }
fail() { print -P "%F{red}$1%f"; exit 1; }

command -v xcodegen >/dev/null || fail "Install XcodeGen first: brew install xcodegen"

# Team: JUNE_TEAM, else the team of the first Apple Development certificate in the keychain.
# The team ID is the certificate's OU. The ID in brackets in its name is yours, not the team's.
team="${JUNE_TEAM:-}"
if [[ -z "$team" ]]; then
  cert=$(security find-identity -p codesigning 2>/dev/null | sed -nE 's/.*"(Apple Development: [^"]+)".*/\1/p' | head -1)
  if [[ -n "$cert" ]]; then
    team=$(security find-certificate -c "$cert" -p 2>/dev/null | openssl x509 -noout -subject -nameopt multiline 2>/dev/null \
      | sed -nE 's/^ *organizationalUnitName *= *([A-Z0-9]{10}) *$/\1/p' | head -1)
  fi
fi
[[ -n "$team" ]] || fail "No signing team found. In Xcode, open Settings > Accounts, add your Apple ID, then run this again. Or set JUNE_TEAM to your team ID (shown there)."

# Device: JUNE_DEVICE (a UDID), else the first real iPhone or iPad this Mac can reach.
devices_json=$(mktemp)
trap 'rm -f "$devices_json"' EXIT
xcrun devicectl list devices --json-output "$devices_json" >/dev/null 2>&1 || true
read -r udid device_id name < <(python3 - "$devices_json" "${JUNE_DEVICE:-}" <<'PY'
import json, sys
try:
    devices = json.load(open(sys.argv[1]))["result"]["devices"]
except Exception:
    devices = []
want = sys.argv[2]
for d in devices:
    hw = d.get("hardwareProperties", {})
    if hw.get("reality") != "physical" or hw.get("platform") != "iOS":
        continue
    udid = hw.get("udid", "")
    if want and want not in (udid, d.get("identifier")):
        continue
    name = d.get("deviceProperties", {}).get("name", "iPhone").replace(" ", "_")
    print(udid, d.get("identifier", ""), name)
    break
PY
) || true
[[ -n "${udid:-}" ]] || fail "No iPhone found. Plug it in by cable, unlock it, tap Trust, and turn on Developer Mode."

# Bundle ID: JUNE_BUNDLE_ID, else the default in Config/June.xcconfig (not Signing.xcconfig, which is for the paid account).
bundle="${JUNE_BUNDLE_ID:-$(sed -nE 's/^JUNE_BUNDLE_ID *= *([^ ]+).*/\1/p' Config/June.xcconfig | head -1)}"
[[ -n "$bundle" ]] || fail "No bundle ID found. Set JUNE_BUNDLE_ID, or check Config/June.xcconfig."

say "Building June for ${name//_/ } (team $team)…"
xcodegen -q
rm -rf build/Build/Products/Release-iphoneos/June.app
xcodebuild -scheme June -configuration Release \
  -destination "id=$udid" -derivedDataPath build \
  -allowProvisioningUpdates DEVELOPMENT_TEAM="$team" JUNE_BUNDLE_ID="$bundle" CODE_SIGN_STYLE=Automatic \
  CODE_SIGN_ENTITLEMENTS= \
  build | grep -E "error:|warning: .*June/|BUILD (SUCCEEDED|FAILED)" || true
app=build/Build/Products/Release-iphoneos/June.app
[[ -d "$app" ]] || fail "The build failed. Open ios/June.xcodeproj in Xcode, pick your iPhone and press Run to see why."

say "Installing…"
xcrun devicectl device install app --device "$device_id" "$app" >/dev/null
xcrun devicectl device process launch --device "$device_id" "$bundle" >/dev/null 2>&1 || true
say "June is on ${name//_/ }."
print "With a free Apple ID the app works for 7 days; run this again to renew it."

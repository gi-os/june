#!/bin/zsh
# Archives June and uploads it to App Store Connect, where it shows up in TestFlight.
#
#   ios/release.sh              archive, export (app-store-connect) and upload
#   ios/release.sh --no-upload  archive and export an .ipa into ios/release-build/, upload nothing
#   ios/release.sh --check      archive unsigned, to prove the project builds for release; needs no account
#   ios/release.sh --doctor     check your setup and print what is missing; builds and uploads nothing
#
# One-time setup is in docs/app-store.md: Config/Signing.xcconfig (team and bundle ID) and an
# App Store Connect API key. The key's three values come from the environment, or from the macOS
# Keychain (service june-app-store-connect, accounts key-path, key-id and issuer-id):
#
#   ASC_KEY_PATH     path to the AuthKey_XXXXXXXXXX.p8 file
#   ASC_KEY_ID       the key's ID
#   ASC_ISSUER_ID    your issuer ID
#
# They are never printed or written anywhere. Output of the build tools goes to ios/release-build/*.log with
# the key ID and issuer ID blanked out.
#
# The build number goes up on its own: the UTC date and time, like 261201.1530. Set JUNE_BUILD to choose one.
# The version people see is MARKETING_VERSION in Config/June.xcconfig; change it by hand for a new release.
set -euo pipefail
cd "${0:A:h}"

mode=upload
case "${1:-}" in
  "") ;;
  --no-upload) mode=export ;;
  --check) mode=check ;;
  --doctor) mode=doctor ;;
  *) print "Usage: ios/release.sh [--no-upload | --check | --doctor]"; exit 2 ;;
esac

# Use full Xcode even when the command line tools are selected system-wide.
if [[ "$(xcode-select -p)" != *Xcode.app* ]]; then
  export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
fi

say() { print -P "%B$1%b"; }
fail() { print -P "%F{red}$1%f" >&2; exit 1; }

command -v xcodegen >/dev/null || fail "Install XcodeGen first: brew install xcodegen"

# --check works in its own folder, so it never clears a signed archive or .ipa from an earlier release.
out=release-build
[[ $mode == check ]] && out=release-build/check
archive="$out/June.xcarchive"
mkdir -p "$out"

# MARK: Settings

# The value of a build setting in the xcconfig files (Signing.xcconfig wins over June.xcconfig).
setting() {
  local name=$1 value="" found file
  for file in Config/June.xcconfig Config/Signing.xcconfig; do
    [[ -f $file ]] || continue
    found=$(sed -nE "s/^ *$name *= *([^ \/]*).*/\1/p" "$file" | tail -1)
    [[ -n $found ]] && value=$found
  done
  print -r -- "$value"
}

# MARK: Build number

# Dotted so it stays small and goes up on its own: 261201.1530 is 2026-12-01 15:30 UTC.
# The part after the dot has no leading zero, so 09:30 is 930 and still counts as less than 1000.
build="${JUNE_BUILD:-$(date -u +%y%m%d).$((10#$(date -u +%H%M)))}"
build_re='^[0-9]+(\.[0-9]+){0,2}$'
[[ $build =~ $build_re ]] || fail "JUNE_BUILD must be digits and dots, like 12 or 261201.1530."

# MARK: Checks

# Normally the first problem stops the script. --doctor lists them all, and prints only whether each value is
# set, never the value.
problems=0
problem() {
  local mark=""
  [[ $mode == doctor ]] && mark="✗ "
  print -P "%F{red}${mark}$1%f" >&2
  problems=$((problems + 1))
  [[ $mode == doctor ]] || exit 1
}
good() { [[ $mode != doctor ]] || print -P "%F{green}✓%f $1"; }

if [[ $mode != check ]]; then
  team=""; bundle=""
  if [[ -f Config/Signing.xcconfig ]]; then
    team=$(setting DEVELOPMENT_TEAM)
    bundle=$(setting JUNE_BUNDLE_ID)
    if [[ -n $team && $team != ABCDE12345 ]]; then good "Team ID is set in Config/Signing.xcconfig"
    else problem "Set DEVELOPMENT_TEAM in Config/Signing.xcconfig to your team ID."; fi
    if [[ -n $bundle && $bundle != com.example.* ]]; then good "Bundle ID is set in Config/Signing.xcconfig"
    else problem "Set JUNE_BUNDLE_ID in Config/Signing.xcconfig to your bundle ID."; fi
  else
    problem "No Config/Signing.xcconfig. Copy Config/Signing.example.xcconfig and fill it in (docs/app-store.md)."
  fi

  if [[ -n "$(git status --porcelain)" && -z "${JUNE_ALLOW_DIRTY:-}" ]]; then
    problem "There are uncommitted changes. Commit or stash them so the build can be found again, or set JUNE_ALLOW_DIRTY=1."
  elif [[ -n "$(git status --porcelain)" ]]; then
    good "Uncommitted changes are allowed (JUNE_ALLOW_DIRTY is set)"
  else
    good "Nothing uncommitted"
  fi
fi

if [[ $mode == upload || $mode == doctor ]]; then
  # From the environment first, else the Keychain. The values go into variables and nowhere else.
  keychain() { security find-generic-password -s june-app-store-connect -a "$1" -w 2>/dev/null || true; }
  key_path="${ASC_KEY_PATH:-$(keychain key-path)}"
  key_id="${ASC_KEY_ID:-$(keychain key-id)}"
  issuer_id="${ASC_ISSUER_ID:-$(keychain issuer-id)}"
  key_path="${key_path/#\~/$HOME}"
  if [[ -z $key_path ]]; then problem "No App Store Connect key path. Set ASC_KEY_PATH or store it in the Keychain (docs/app-store.md)."
  elif [[ ! -f $key_path ]]; then problem "The App Store Connect key file isn't where the key path says."
  else good "Key file is where the key path says"; fi
  if [[ -n $key_id ]]; then good "Key ID is set"
  else problem "No App Store Connect key ID. Set ASC_KEY_ID or store it in the Keychain (docs/app-store.md)."; fi
  if [[ -n $issuer_id ]]; then good "Issuer ID is set"
  else problem "No App Store Connect issuer ID. Set ASC_ISSUER_ID or store it in the Keychain (docs/app-store.md)."; fi
fi

if [[ $mode == doctor ]]; then
  if xcode_version=$(xcodebuild -version 2>/dev/null); then
    good "${xcode_version%%$'\n'*}"
  else
    problem "Xcode could not run. Install full Xcode and complete its first-launch setup."
  fi
  good "XcodeGen is installed"
  if (( problems )); then
    print -P "%B$problems thing(s) to fix before ios/release.sh can upload.%b" >&2
    exit 1
  fi
  say "Ready. ios/release.sh will upload June $(setting MARKETING_VERSION), build $build."
  exit 0
fi

# Build tool output goes to a log with the key ID and issuer ID blanked out.
scrub() {
  if [[ -n ${key_id:-} ]]; then sed "s/$key_id/***/g; s/$issuer_id/***/g"; else cat; fi
}

# Runs a build tool, keeps its output in $out/<name>.log, and shows only what matters.
run() {
  local name=$1; shift
  local log="$out/$name.log" rc=0
  "$@" > "$log.raw" 2>&1 || rc=$?
  scrub < "$log.raw" > "$log"
  rm -f "$log.raw"
  if [[ $rc -ne 0 ]]; then
    grep -E "error:|\*\* .* FAILED \*\*" "$log" | head -8 || true
    fail "Failed at $name. The full output is in ios/$log."
  fi
  grep -E "\*\* .* SUCCEEDED \*\*|Upload succeeded|Uploaded " "$log" || true
}

# Signing for the paid team: automatic, with certificate and profile made through the API key.
# Without a key (--no-upload) it uses whatever account Xcode on this Mac is signed in to.
auth=(-allowProvisioningUpdates)
if [[ $mode == upload ]]; then
  auth+=(-authenticationKeyPath "$key_path" -authenticationKeyID "$key_id" -authenticationKeyIssuerID "$issuer_id")
fi

# MARK: Archive

say "Archiving June $(setting MARKETING_VERSION) (build $build)…"
xcodegen -q
rm -rf "$archive" "$out/export"

if [[ $mode == check ]]; then
  run archive xcodebuild archive -scheme June -configuration Release -destination 'generic/platform=iOS' \
    -archivePath "$archive" -derivedDataPath "$out/derived" \
    CURRENT_PROJECT_VERSION="$build" CODE_SIGNING_ALLOWED=NO CODE_SIGN_IDENTITY=""
  [[ -d "$archive" ]] || fail "No archive was made."
  say "Check passed: June archives for release (unsigned, so it can't be uploaded)."
  exit 0
fi

run archive xcodebuild archive -scheme June -configuration Release -destination 'generic/platform=iOS' \
  -archivePath "$archive" -derivedDataPath "$out/derived" "${auth[@]}" \
  CURRENT_PROJECT_VERSION="$build" DEVELOPMENT_TEAM="$team" JUNE_BUNDLE_ID="$bundle"
[[ -d "$archive" ]] || fail "No archive was made."

# MARK: Export (and upload)

# `upload` sends the build to App Store Connect as part of the export; `export` only writes the .ipa.
destination=upload
[[ $mode == export ]] && destination=export
cat > "$out/ExportOptions.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>method</key><string>app-store-connect</string>
	<key>destination</key><string>$destination</string>
	<key>teamID</key><string>$team</string>
	<key>signingStyle</key><string>automatic</string>
	<key>uploadSymbols</key><true/>
	<key>manageAppVersionAndBuildNumber</key><false/>
</dict>
</plist>
PLIST

if [[ $mode == export ]]; then say "Exporting…"; else say "Exporting and uploading…"; fi
run export xcodebuild -exportArchive -archivePath "$archive" -exportPath "$out/export" \
  -exportOptionsPlist "$out/ExportOptions.plist" "${auth[@]}"

if [[ $mode == export ]]; then
  say "Exported June $(setting MARKETING_VERSION) ($build) to ios/$out/export. Nothing was uploaded."
else
  say "Uploaded June $(setting MARKETING_VERSION) ($build). It appears in TestFlight after App Store Connect processes it, usually within 30 minutes."
fi

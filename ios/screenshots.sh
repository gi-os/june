#!/bin/zsh
# Makes the App Store screenshots: the main screens on sample data, at each size App Store Connect asks for.
#
#   ios/screenshots.sh              every device below
#   ios/screenshots.sh iphone-6.3   one device, by its folder name
#
# The pictures go to ios/screenshots/<folder>/NN-name.png. Git ignores them.
# Each device is a simulator this script makes and deletes, so it doesn't touch the ones you use.
# The JuneScreenshots scheme runs the tests in JuneScreenshots/, which launch the app and save the screen.
set -euo pipefail
cd "${0:A:h}"

# Use full Xcode even when the command line tools are selected system-wide.
if [[ "$(xcode-select -p)" != *Xcode.app* ]]; then
  export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
fi

say() { print -P "%B$1%b"; }
fail() { print -P "%F{red}$1%f" >&2; exit 1; }

command -v xcodegen >/dev/null || fail "Install XcodeGen first: brew install xcodegen"

# folder   simulator   pixels (portrait; the iPad is shot in landscape)
devices=(
  "iphone-6.3|iPhone 18 Pro|1206x2622"
  "iphone-6.9|iPhone 18 Pro Max|1320x2868"
  "ipad-13|iPad Pro 13-inch (M5)|2752x2064"
)

only="${1:-}"
if [[ -n $only ]] && ! print -l -- "${devices[@]}" | grep -q "^$only|"; then
  fail "No device called $only. Folders: iphone-6.3, iphone-6.9, ipad-13."
fi
runtime=$(xcrun simctl list runtimes -j | python3 -c "
import json, sys
runtimes = [r for r in json.load(sys.stdin)['runtimes'] if r['platform'] == 'iOS' and r['isAvailable']]
print(runtimes[-1]['identifier'] if runtimes else '')")
[[ -n $runtime ]] || fail "No iOS simulator runtime is installed. Add one in Xcode > Settings > Components."

work=$(mktemp -d)
udid=""
cleanup() {
  [[ -n $udid ]] && xcrun simctl delete "$udid" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

xcodegen -q
mkdir -p screenshots

for entry in "${devices[@]}"; do
  folder=${entry%%|*}; rest=${entry#*|}; model=${rest%%|*}; size=${rest#*|}
  [[ -z $only || $only == $folder ]] || continue

  type=$(xcrun simctl list devicetypes -j | python3 -c "
import json, sys
name = sys.argv[1]
print(next((t['identifier'] for t in json.load(sys.stdin)['devicetypes'] if t['name'] == name), ''))" "$model")
  [[ -n $type ]] || fail "This Xcode has no simulator called $model."

  say "$model ($size)…"
  udid=$(xcrun simctl create "june-screenshots-$folder" "$type" "$runtime")
  xcrun simctl boot "$udid"
  xcrun simctl bootstatus "$udid" -b >/dev/null
  # A clean status bar: 9:41, full battery and signal.
  xcrun simctl status_bar "$udid" override --time 9:41 --batteryState charged --batteryLevel 100 \
    --wifiMode active --wifiBars 3 --cellularMode active --cellularBars 4 --operatorName "" >/dev/null

  result="$work/$folder.xcresult"
  if ! xcodebuild test -scheme JuneScreenshots -destination "id=$udid" -derivedDataPath build \
      -resultBundlePath "$result" > "$work/$folder.log" 2>&1; then
    grep -E "error:|failed" "$work/$folder.log" | head -8 || true
    fail "The screenshot run failed on $model."
  fi

  attachments="$work/$folder-attachments"
  xcrun xcresulttool export attachments --path "$result" --output-path "$attachments" >/dev/null

  rm -rf "screenshots/$folder"
  mkdir -p "screenshots/$folder"
  python3 - "$attachments" "screenshots/$folder" <<'PY'
import json, re, shutil, sys
src, dest = sys.argv[1], sys.argv[2]
manifest = json.load(open(f"{src}/manifest.json"))
count = 0
for test in manifest:
    for item in test.get("attachments", []):
        match = re.match(r"(\d\d-[a-z-]+)", item.get("suggestedHumanReadableName", ""))
        if match:
            shutil.copy(f"{src}/{item['exportedFileName']}", f"{dest}/{match.group(1)}.png")
            count += 1
print(count, "pictures")
PY

  for picture in screenshots/$folder/*.png; do
    # XCUIScreen gives the display as it sits in the device, so a landscape iPad comes out turned a quarter.
    # The tests rotate to landscape left, so turn it back (counterclockwise).
    got="$(sips -g pixelWidth -g pixelHeight "$picture" | awk '/pixelWidth/ {w=$2} /pixelHeight/ {h=$2} END {print w "x" h}')"
    if [[ $got != $size && $got == ${size#*x}x${size%x*} ]]; then
      sips -r 270 "$picture" --out "$picture" >/dev/null
    fi
    # App Store Connect refuses pictures with an alpha channel; a round trip through BMP drops it.
    if [[ "$(sips -g hasAlpha "$picture" | awk '/hasAlpha/ {print $2}')" == yes ]]; then
      sips -s format bmp "$picture" --out "$work/flat.bmp" >/dev/null
      sips -s format png "$work/flat.bmp" --out "$picture" >/dev/null
    fi
    got="$(sips -g pixelWidth -g pixelHeight "$picture" | awk '/pixelWidth/ {w=$2} /pixelHeight/ {h=$2} END {print w "x" h}')"
    [[ $got == $size ]] || print -P "%F{yellow}${picture:t} is $got, not $size.%f"
  done
  say "Saved to ios/screenshots/$folder"

  xcrun simctl shutdown "$udid" >/dev/null 2>&1 || true
  xcrun simctl delete "$udid" >/dev/null 2>&1 || true
  udid=""
done

say "Done. Upload what's in ios/screenshots/ to App Store Connect (docs/app-store.md)."

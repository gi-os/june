#!/bin/bash
# Sends real notifications to the app on a simulator that exists only for this run, with `xcrun simctl push`, while
# JuneUITests/PushNotificationUITests taps them. Screenshots of each step go to ios/push-demo-shots/.
#
#   ios/Scripts/push-demo.sh                      iPhone 18 Pro
#   ios/Scripts/push-demo.sh "iPad Pro 13-inch (M5)"
#
# The payloads are in ios/Scripts/push-demo/ (invented). The test and this script hand over through files in a folder:
# the test writes ready-N when it is waiting for push N, and this script then sends it.
set -uo pipefail
export DEVELOPER_DIR="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"
device="${1:-iPhone 18 Pro}"
cd "$(dirname "$0")/.."
bundle="${JUNE_BUNDLE_ID:-$(sed -nE 's/^JUNE_BUNDLE_ID *= *([^ ]+).*/\1/p' Config/June.xcconfig | head -1)}"

read -r type runtime < <(DEVICE="$device" python3 -I -c '
import json, os, subprocess, sys
name = os.environ["DEVICE"]
out = lambda *a: json.loads(subprocess.check_output(["xcrun", "simctl", *a, "-j"]))
types = {t["name"]: t["identifier"] for t in out("list", "devicetypes")["devicetypes"]}
if name not in types: sys.exit(f"No simulator named {name}.")
runtimes = [r for r in out("list", "runtimes")["runtimes"]
            if r["isAvailable"] and r["platform"] == "iOS"
            and any(t["identifier"] == types[name] for t in r.get("supportedDeviceTypes", []))]
if not runtimes: sys.exit(f"No iOS runtime runs {name}.")
runtimes.sort(key=lambda r: [int(p) for p in r["version"].split(".")])
print(types[name], runtimes[-1]["identifier"])
') || exit 1

xcodegen >/dev/null || exit 1
shots="$PWD/push-demo-shots"; rm -rf "$shots"; mkdir -p "$shots"
udid="$(xcrun simctl create "june-push-demo-$$" "$type" "$runtime")" || exit 1
cleanup() { xcrun simctl shutdown "$udid" >/dev/null 2>&1; xcrun simctl delete "$udid" >/dev/null 2>&1; }
trap cleanup EXIT
xcrun simctl boot "$udid" && xcrun simctl bootstatus "$udid" -b >/dev/null && sleep 20

TEST_RUNNER_JUNE_PUSH_DEMO="$shots" xcodebuild test -scheme June -destination "platform=iOS Simulator,id=$udid" \
  -derivedDataPath "${DERIVED_DATA_PATH:-build/derived}" -only-testing:JuneUITests/PushNotificationUITests 2>&1 | tee "$shots/xcodebuild.log" &
test_pid=$!
for n in 1 2 3; do
  payload=$(ls Scripts/push-demo/$n-*.json)
  while [ ! -f "$shots/ready-$n" ]; do
    kill -0 $test_pid 2>/dev/null || { wait $test_pid; exit $?; }
    sleep 1
  done
  xcrun simctl push "$udid" "$bundle" "$payload" && echo "push-demo: sent $payload"
done
wait $test_pid

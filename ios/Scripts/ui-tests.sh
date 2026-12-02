#!/bin/bash
# Runs the June tests on a simulator that exists only for this run, then deletes it.
#
#   ios/Scripts/ui-tests.sh                                   all tests on iPhone 18 Pro
#   ios/Scripts/ui-tests.sh "iPad Pro 13-inch (M5)"           all tests on an iPad
#   ios/Scripts/ui-tests.sh "iPhone 18 Pro" -only-testing:JuneUITests/AccessibilityAuditTests
#
# Why a new simulator: the accessibility audit runs inside the simulator's testmanagerd, and an audit that times out
# keeps running there, using a core. They pile up on a simulator that has run many tests and slow every later audit
# down until it times out too. A fresh simulator starts without them.
#
# Why a rerun: about one fresh simulator in three comes up in a state where the audit hangs at the end of the Today list
# (and reports noise on Days). Nothing in the app or the tests can fix that. A test that failed is run again, alone, on
# another new simulator, up to two more times, and the exit status is that of the last run. Every run is printed. When
# anything else failed too (a Swift Testing test, a crash), the whole selection goes again instead.
#
# Set DEVELOPER_DIR to pick another Xcode, DERIVED_DATA_PATH for the build folder, and RERUNS=0 to turn the reruns off.
set -uo pipefail

export DEVELOPER_DIR="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"
device="iPhone 18 Pro"
if [ $# -gt 0 ] && [[ "$1" != -* ]]; then device="$1"; shift; fi
cd "$(dirname "$0")/.."

# The device type by name, and the newest iOS runtime that runs it.
read -r type runtime < <(DEVICE="$device" python3 -I -c '
import json, os, subprocess, sys
name = os.environ["DEVICE"]
out = lambda *a: json.loads(subprocess.check_output(["xcrun", "simctl", *a, "-j"]))
types = {t["name"]: t["identifier"] for t in out("list", "devicetypes")["devicetypes"]}
if name not in types: sys.exit(f"No simulator named {name}. Try one of: " + ", ".join(sorted(types)))
runtimes = [r for r in out("list", "runtimes")["runtimes"]
            if r["isAvailable"] and r["platform"] == "iOS"
            and any(t["identifier"] == types[name] for t in r.get("supportedDeviceTypes", []))]
if not runtimes: sys.exit(f"No iOS runtime runs {name}.")
runtimes.sort(key=lambda r: [int(p) for p in r["version"].split(".")])
print(types[name], runtimes[-1]["identifier"])
') || exit 1

xcodegen >/dev/null || exit 1

# What the caller asked for, apart from the tests to run: those change when a test is run again.
asked=(); other=()
for arg in "$@"; do
  if [[ "$arg" == -only-testing:* ]]; then asked+=("$arg"); else other+=("$arg"); fi
done

log="$(mktemp -t june-ui-tests)"
udid=""
cleanup() {
  rm -f "$log"
  if [ -n "$udid" ]; then
    xcrun simctl shutdown "$udid" >/dev/null 2>&1
    xcrun simctl delete "$udid" >/dev/null 2>&1
  fi
}
trap cleanup EXIT

# One run on a new simulator. The arguments are the tests to run (none: all of them).
run_once() {
  udid="$(xcrun simctl create "june-ui-tests-$$" "$type" "$runtime")" || return 1
  # Boot it and wait until the first boot is really finished (data migration, system services). Tests that start while
  # a new simulator is still busy with that get slow audits.
  xcrun simctl boot "$udid" && xcrun simctl bootstatus "$udid" -b >/dev/null && sleep 20
  xcodebuild test -scheme June -destination "platform=iOS Simulator,id=$udid" \
    -derivedDataPath "${DERIVED_DATA_PATH:-build/derived}" "$@" ${other[@]+"${other[@]}"} 2>&1 | tee "$log"
  local status=${PIPESTATUS[0]}
  xcrun simctl shutdown "$udid" >/dev/null 2>&1
  xcrun simctl delete "$udid" >/dev/null 2>&1
  udid=""
  return "$status"
}

tests=(${asked[@]+"${asked[@]}"})
status=0
for run in $(seq 0 "${RERUNS:-2}"); do
  [ "$run" -gt 0 ] && echo "ui-tests: run $((run + 1)): ${tests[*]:-the same tests} on a new simulator"
  run_once ${tests[@]+"${tests[@]}"}
  status=$?
  echo "ui-tests: run $((run + 1)): $(grep -c "^Test Case .* passed" "$log") passed, $(grep -c "^Test Case .* failed" "$log") failed"
  [ "$status" -eq 0 ] && break
  # Only the tests that failed go again: "Test Case '-[JuneUITests.AccessibilityAuditTests testToday]' failed".
  failed=()
  while IFS= read -r spec; do
    [ -n "$spec" ] && failed+=("-only-testing:$spec")
  done < <(sed -nE "s/^Test Case '-\[([A-Za-z0-9_]+)\.([A-Za-z0-9_]+) (test[A-Za-z0-9_]+)\]' failed.*/\1\/\2\/\3/p" "$log")
  # Narrow the rerun only when those are all the failures. Swift Testing (the unit tests) marks a failed test with "✘",
  # which the line above does not read; with one of those in the log, or no XCTest failure at all (a crash before the
  # tests ran), the whole selection goes again.
  if [ "${#failed[@]}" -gt 0 ] && ! grep -q "✘" "$log"; then tests=("${failed[@]}"); else tests=(${asked[@]+"${asked[@]}"}); fi
done
exit "$status"

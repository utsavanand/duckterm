#!/bin/bash
# Ducky's joined acceptance run: the Debug iPhone app, unmodified apart from Apple's
# sheet, signs in with GitHub and then Apple against a real local account service,
# is allowed on a real Mac bridge reached only through the relay, shows its agent,
# and deletes the account. tests/fixtures/ducky_journey.py replaces GitHub, Apple
# and Touch ID; nothing else.
#
#   scripts/ducky_journey.sh [python]     # python: 3.11+ with duckterm's dependencies
#
# Uses one scratch simulator, deleted afterwards with the fixture's files.
# Results: the .xcresult path printed at the end (screenshots of each step inside).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
PYTHON=${1:-python3}
WORK=$(mktemp -d "${TMPDIR:-/tmp}/ducky-journey.XXXXXX")
PORT=$("$PYTHON" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
SIM="" FIXTURE=""

cleanup() {
  [ -n "$FIXTURE" ] && kill "$FIXTURE" 2>/dev/null && wait "$FIXTURE" 2>/dev/null
  if [ -n "$SIM" ]; then
    xcrun simctl spawn "$SIM" log show --last 15m --style compact \
      --predicate 'process == "Ducky" OR subsystem == "com.apple.network"' >"$WORK/device.log" 2>&1
    xcrun simctl delete "$SIM" 2>/dev/null
  fi
  rm -rf "$WORK/fixture"
}
trap cleanup EXIT

mkdir "$WORK/fixture"
# The fixture is a DuckTerm instance of its own; nothing from this session's leaks in.
env $(env | cut -d= -f1 | grep '^DUCKTERM' | sed 's/^/-u /') PYTHONPATH="$ROOT/src:$ROOT" \
  "$PYTHON" "$ROOT/tests/fixtures/ducky_journey.py" "$PORT" "$WORK/fixture" >"$WORK/control" 2>"$WORK/fixture.log" &
FIXTURE=$!
for _ in $(seq 60); do [ -s "$WORK/control" ] && break; sleep 0.5; done
CONTROL=$(head -1 "$WORK/control")
[ -n "$CONTROL" ] || { cat "$WORK/fixture.log" >&2; exit 1; }

RUNTIME=$(xcrun simctl list runtimes -j | "$PYTHON" -c 'import json,sys; print([r["identifier"] for r in json.load(sys.stdin)["runtimes"] if r["platform"] == "iOS" and r["isAvailable"]][-1])')
SIM=$(xcrun simctl create "Ducky journey (scratch)" com.apple.CoreSimulator.SimDeviceType.iPhone-16 "$RUNTIME")
xcrun simctl boot "$SIM"
xcrun simctl keychain "$SIM" add-root-cert "$WORK/fixture/ca.pem"

status=0
TEST_RUNNER_DUCKY_JOURNEY_CONTROL="$CONTROL" xcodebuild test -project "$ROOT/ios/Ducky.xcodeproj" -scheme Ducky \
  -destination "id=$SIM" -derivedDataPath "$WORK/derived" -resultBundlePath "$WORK/journey.xcresult" \
  -only-testing:DuckyUITests/AccountJourneyTests DUCKY_CLOUD_URL="https://localhost:$PORT" \
  >"$WORK/xcodebuild.log" 2>&1 || status=$?
echo "xcodebuild exit $status. Log: $WORK/xcodebuild.log  Fixture log: $WORK/fixture.log  Device log: $WORK/device.log  Results: $WORK/journey.xcresult"
exit "$status"

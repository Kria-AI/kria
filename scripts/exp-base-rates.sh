#!/usr/bin/env bash
# Throwaway (KRI-1604): each named UI test alone, N passes, one xcodebuild call per test per pass, no retries.
# usage: exp-base-rates.sh <passes> <Class/test>...
set -uo pipefail
passes="$1"; shift
cd src/apps/ios
common=(-project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation -derivedDataPath .derived-data CODE_SIGNING_ALLOWED=NO -destination "platform=iOS Simulator,id=$SIM")
xcodebuild "${common[@]}" build-for-testing > build.log 2>&1 || { grep -E "error:" build.log | head -20; echo "BUILD FAILED"; exit 1; }
for pass in $(seq "$passes"); do
  for id in "$@"; do
    began=$(date +%s)
    xcodebuild "${common[@]}" -parallel-testing-enabled NO -test-timeouts-enabled YES -default-test-execution-time-allowance 180 -maximum-test-execution-time-allowance 300 "-only-testing:KriaUITests/$id" test-without-building > pass.log 2>&1
    status=$?
    waits=$(grep -c "App animations complete notification not received" pass.log || true)
    echo "[pass $pass] $id exit $status in $(( $(date +%s) - began ))s, 60 s waits $waits"
    grep -E "error: -\[" pass.log | sed -E "s/^.*KriaUITests\///" | cut -c1-300 | head -3 | sed "s/^/[pass $pass]   /"
  done
done

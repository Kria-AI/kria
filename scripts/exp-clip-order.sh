#!/usr/bin/env bash
# Throwaway (KRI-1604): the two clip-order tests that needed a retry, one xcodebuild call per pass, no retries.
set -uo pipefail
passes="$1"
cd src/apps/ios
common=(-project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation -derivedDataPath .derived-data CODE_SIGNING_ALLOWED=NO -destination "platform=iOS Simulator,id=$SIM")
xcodebuild "${common[@]}" build-for-testing > build.log 2>&1 || { grep -E "error:" build.log | head -20; echo "BUILD FAILED"; exit 1; }
only=(-only-testing:KriaUITests/ClipOrderUITests/testClosingTheSheetWithoutConfirmingSendsNothing -only-testing:KriaUITests/ClipOrderUITests/testARebasedAnswerShowsTheServersCardWithoutAnError -only-testing:KriaUITests/ClipOrderUITests/testStripThenSheetReorderConfirmsOneWholeOrderTurnAndAddsNoChatMessage)
for pass in $(seq "$passes"); do
  began=$(date +%s)
  xcodebuild "${common[@]}" -parallel-testing-enabled NO -test-timeouts-enabled YES -default-test-execution-time-allowance 180 -maximum-test-execution-time-allowance 300 "${only[@]}" test-without-building > pass.log 2>&1
  status=$?
  grep -E "EXPDRAG2|error: -\[|Test Case '.*' (passed|failed)" pass.log | sed -E "s/^.*(EXPDRAG2|error: |Test Case)/\\1/" | cut -c1-260 | sed "s/^/[pass $pass] /"
  echo "[pass $pass] exit $status in $(( $(date +%s) - began ))s"
done

#!/usr/bin/env bash
# Throwaway (KRI-1604): the clip-order drag tests, one xcodebuild call per pass, no retries.
# Probe 4: keep the result bundle and the whole log of every failed pass, to see what was on screen.
set -uo pipefail
passes="$1"
out="$GITHUB_WORKSPACE/exp-out"; mkdir -p "$out"
cd src/apps/ios
common=(-project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation -derivedDataPath .derived-data CODE_SIGNING_ALLOWED=NO -destination "platform=iOS Simulator,id=$SIM")
xcodebuild "${common[@]}" build-for-testing > build.log 2>&1 || { grep -E "error:" build.log | head -20; echo "BUILD FAILED"; exit 1; }
only=(-only-testing:KriaUITests/ClipOrderUITests/testClosingTheSheetWithoutConfirmingSendsNothing -only-testing:KriaUITests/ClipOrderUITests/testARebasedAnswerShowsTheServersCardWithoutAnError -only-testing:KriaUITests/ClipOrderUITests/testStripThenSheetReorderConfirmsOneWholeOrderTurnAndAddsNoChatMessage)
for pass in $(seq "$passes"); do
  began=$(date +%s)
  bundle="$out/pass-$pass.xcresult"; rm -rf "$bundle"
  xcodebuild "${common[@]}" -parallel-testing-enabled NO -test-timeouts-enabled YES -default-test-execution-time-allowance 180 -maximum-test-execution-time-allowance 300 -resultBundlePath "$bundle" "${only[@]}" test-without-building > pass.log 2>&1
  status=$?
  grep -E "EXPDRAG[23]|error: -\[|Test Case '.*' (passed|failed)" pass.log | sed -E "s/^.*(EXPDRAG[23]|error: |Test Case)/\\1/" | cut -c1-260 | sed "s/^/[pass $pass] /"
  echo "[pass $pass] exit $status in $(( $(date +%s) - began ))s"
  if [ "$status" = 0 ]; then
    rm -rf "$bundle"
  else
    cp pass.log "$out/pass-$pass.log"
    (cd "$out" && zip -qr "pass-$pass.xcresult.zip" "pass-$pass.xcresult" && rm -rf "pass-$pass.xcresult")
    echo "[pass $pass] kept $(du -sh "$out/pass-$pass.xcresult.zip" | cut -f1) result bundle"
  fi
done
exit 0

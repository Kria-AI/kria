#!/usr/bin/env bash
# Temporary probe (never merged). Runs the two-batch/reopen replay of KRI-1941 on the exact head of #2962, three times,
# no retries, on the build verify.sh prepared. It must pass every time.
set -uo pipefail
root="$GITHUB_WORKSPACE"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
count=3
t=testFailedUploadsOfTwoBatchesStayInTheirOwnStripAfterReopening
out="$root/test-results/ios/probe/two-batches"
mkdir -p "$out"
cd "$root/src/apps/ios"
# The simulator can still start a replaced copy, so both apps are installed afresh.
for app in com.kria.app.dev com.emirerben.kria.uitests.xctrunner; do xcrun simctl uninstall "$sim" "$app" || true; done
status=0
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
  -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
  -test-timeouts-enabled YES -default-test-execution-time-allowance 600 -maximum-test-execution-time-allowance 900 \
  -test-iterations "$count" "-only-testing:KriaUITests/CreationUITests/$t" \
  -resultBundlePath "$out/ui.xcresult" test-without-building > "$out/ui.log" 2>&1 || status=$?
cat "$out/ui.log"
p="$(grep -cE "^Test Case .*[ ]$t\]' passed \(" "$out/ui.log")"; f="$(grep -cE "^Test Case .*[ ]$t\]' failed \(" "$out/ui.log")"
verdict="as expected"
[[ $status == 0 && "$p" == "$count" && "$f" == 0 ]] || verdict="NOT as expected"
{ echo "### two-batch replay, $count times: $p passed, $f failed, xcodebuild exit $status, $verdict"; echo '```'
  grep -E "^Test Case .*[ ]$t\]' (passed|failed)" "$out/ui.log"; grep -E "error: -\[KriaUITests" "$out/ui.log" | cut -c1-600; echo '```'; } | tee -a "$summary"
[[ "$verdict" == "as expected" ]]

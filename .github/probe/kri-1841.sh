#!/usr/bin/env bash
# Temporary probe (never merged). Runs the song-range test with the manual Retry tap (KRI-1841), no retries, on the
# build verify.sh prepared.
#   green: five times on the exact code of #2917. Every one must pass.
#   red:   twice with the chat view from #2917's branch point. Every one must fail.
set -uo pipefail
mode="$1"
root="$GITHUB_WORKSPACE"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
test=testUnconfirmedRangeRetryKeepsTheRejectionOnTheCard
case "$mode" in green) count=5; want="5 passed, 0 failed" ;; red) count=2; want="0 passed, 2 failed" ;; *) echo "unknown mode $mode"; exit 1 ;; esac
out="$root/test-results/ios/probe/$mode"
mkdir -p "$out"
cd "$root/src/apps/ios"
# After a rebuild the simulator can still start the replaced copy, so both apps are installed afresh.
for app in com.kria.app.dev com.emirerben.kria.uitests.xctrunner; do xcrun simctl uninstall "$sim" "$app" || true; done
status=0
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
  -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
  -test-timeouts-enabled YES -default-test-execution-time-allowance 180 -maximum-test-execution-time-allowance 300 \
  -test-iterations "$count" "-only-testing:KriaUITests/SongRangeQuestionUITests/$test" \
  -resultBundlePath "$out/ui.xcresult" test-without-building > "$out/ui.log" 2>&1 || status=$?
cat "$out/ui.log"
got="$(grep -cE "^Test Case .*$test\]' passed \(" "$out/ui.log") passed, $(grep -cE "^Test Case .*$test\]' failed \(" "$out/ui.log") failed"
verdict="NOT as expected"
if [[ "$got" == "$want" ]] && { [[ "$mode" == green && $status == 0 ]] || [[ "$mode" == red && $status != 0 ]]; }; then verdict="as expected"; fi
{ echo "### $mode: $got, xcodebuild exit $status, $verdict"; echo '```'
  grep -E "^Test Case .*(passed|failed) \(|error: -\[KriaUITests" "$out/ui.log" | cut -c1-400; echo '```'; } | tee -a "$summary"
[[ "$verdict" == "as expected" ]]

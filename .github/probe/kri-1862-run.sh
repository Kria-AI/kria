#!/usr/bin/env bash
# Temporary probe (never merged): runs the two KRI-1862 ClipOrderUITests on the simulator verify.sh prepared and
# checks the outcome each arm expects. Usage: kri-1862-run.sh <fence|no-fence> <iterations>
#   fence:    every iteration of both tests passes.
#   no-fence: (the PR's fence patched out) the "wait for each other" test fails and the "card comes back" test passes.
set -uo pipefail
arm="$1" iterations="$2"
root="$GITHUB_WORKSPACE"
out="$root/test-results/ios/probe-$arm"
mkdir -p "$out"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
back=testUseThisOrderAfterChangeDirectionBringsTheCreateCardBack
wait=testChangeDirectionAndTheOrderButtonsWaitForEachOther
cd "$root/src/apps/ios"
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
  -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
  -test-timeouts-enabled YES \
  -default-test-execution-time-allowance 180 -maximum-test-execution-time-allowance 180 \
  -test-iterations "$iterations" \
  -only-testing:KriaUITests/ClipOrderUITests/$back \
  -only-testing:KriaUITests/ClipOrderUITests/$wait \
  -resultBundlePath "$out/ui.xcresult" test-without-building > "$out/ui.log" 2>&1
status=$?
count() { grep -c "Test Case '-\[KriaUITests.ClipOrderUITests $1\]' $2" "$out/ui.log"; }
bp=$(count $back passed) bf=$(count $back failed) wp=$(count $wait passed) wf=$(count $wait failed)
if [[ "$arm" == fence ]]; then
  ok=$([[ $status -eq 0 && $bp -eq $iterations && $wp -eq $iterations && $bf -eq 0 && $wf -eq 0 ]] && echo yes || echo no)
else
  ok=$([[ $bp -eq $iterations && $bf -eq 0 && $wf -eq $iterations && $wp -eq 0 ]] && echo yes || echo no)
fi
{
  echo "## $arm: $iterations iteration(s), xcodebuild exit $status, expected outcome: $ok"
  echo '```'
  grep -E "Test Case '-\[KriaUITests.ClipOrderUITests .*\]' (passed|failed)" "$out/ui.log"
  grep -E "error: -\[KriaUITests" "$out/ui.log" | head -10
  echo '```'
} | tee -a "$GITHUB_STEP_SUMMARY"
[[ "$ok" == yes ]]

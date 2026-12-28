#!/usr/bin/env bash
# Temporary probe (never merged): runs this PR's five "Plan hidden" ClipOrderUITests on the simulator verify.sh prepared,
# with no retries. Every iteration of every test has to pass. Usage: kri-1862-undo-run.sh <iterations, 2 or more>
set -uo pipefail
iterations="$1"
root="$GITHUB_WORKSPACE"
out="$root/test-results/ios/probe-undo"
mkdir -p "$out"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
tests=(
  testUndoAfterIDontWantThisPlanBringsTheCreateCardBack
  testAHiddenPlanCanStillComeBackAfterLeavingAndReopeningTheChat
  testALostUndoAnswerStillBringsTheSamePlanBackOnce
  testANewMessageTakesThePlanHiddenLineAwayForGood
  testAnUndoThatFailsAfterTheCardIsBackSaysNothing
)
only=()
for t in "${tests[@]}"; do only+=("-only-testing:KriaUITests/ClipOrderUITests/$t"); done
cd "$root/src/apps/ios"
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
  -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
  -test-timeouts-enabled YES -default-test-execution-time-allowance 240 -maximum-test-execution-time-allowance 240 \
  -test-iterations "$iterations" "${only[@]}" \
  -resultBundlePath "$out/ui.xcresult" test-without-building > "$out/ui.log" 2>&1
status=$?
ok=yes
[[ $status -eq 0 ]] || ok=no
{
  echo "## Plan hidden / Undo: $iterations iterations each, no retries, xcodebuild exit $status"
  for t in "${tests[@]}"; do
    p=$(grep -c "Test Case '-\[KriaUITests.ClipOrderUITests $t\]' passed" "$out/ui.log")
    f=$(grep -c "Test Case '-\[KriaUITests.ClipOrderUITests $t\]' failed" "$out/ui.log")
    echo "- $t: $p passed, $f failed"
    [[ $p -eq $iterations && $f -eq 0 ]] || ok=no
  done
  echo "All passed: $ok"
  echo '```'
  grep -E "Test Case '-\[KriaUITests.ClipOrderUITests .*\]' (passed|failed)|error: -\[KriaUITests" "$out/ui.log" | head -40
  echo '```'
  if [[ "$ok" != yes ]]; then echo "Last lines of ui.log:"; echo '```'; tail -40 "$out/ui.log"; echo '```'; fi
} > "$out/summary.md"
tee -a "$GITHUB_STEP_SUMMARY" < "$out/summary.md"
[[ "$ok" == yes ]]

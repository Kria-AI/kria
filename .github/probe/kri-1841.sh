#!/usr/bin/env bash
# Temporary probe (never merged). Runs the five song-range card tests of #2917 that had no hosted run yet (KRI-1841),
# three times each, no retries, on the build verify.sh prepared. Every one must pass every time.
set -uo pipefail
root="$GITHUB_WORKSPACE"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
count=3
tests=(
  testARefusedRangeShowsTheServersReasonOnTheCardAndKeepsItOpen
  testAStaleAnswerClosesTheCardWithoutAnAlert
  testDraggingAcrossTheCardDoesNotOpenTheProjectsDrawer
  testUnderFiveSecondsDisablesUseThisPartAndSaysWhy
  testUseTheWholeSongSendsNullEndsAndShowsWholeSong
)
filters=()
for t in "${tests[@]}"; do filters+=("-only-testing:KriaUITests/SongRangeQuestionUITests/$t"); done
out="$root/test-results/ios/probe/five"
mkdir -p "$out"
cd "$root/src/apps/ios"
# The simulator can still start a replaced copy, so both apps are installed afresh.
for app in com.kria.app.dev com.emirerben.kria.uitests.xctrunner; do xcrun simctl uninstall "$sim" "$app" || true; done
status=0
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
  -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
  -test-timeouts-enabled YES -default-test-execution-time-allowance 180 -maximum-test-execution-time-allowance 300 \
  -test-iterations "$count" "${filters[@]}" \
  -resultBundlePath "$out/ui.xcresult" test-without-building > "$out/ui.log" 2>&1 || status=$?
cat "$out/ui.log"
verdict="as expected"
[[ $status == 0 ]] || verdict="NOT as expected"
lines=""
for t in "${tests[@]}"; do
  p="$(grep -cE "^Test Case .*[ ]$t\]' passed \(" "$out/ui.log")"; f="$(grep -cE "^Test Case .*[ ]$t\]' failed \(" "$out/ui.log")"
  lines+="$t: $p passed, $f failed"$'\n'
  [[ "$p" == "$count" && "$f" == 0 ]] || verdict="NOT as expected"
done
{ echo "### five song-range cards, $count times each: xcodebuild exit $status, $verdict"; echo '```'; printf '%s' "$lines"
  grep -E "error: -\[KriaUITests" "$out/ui.log" | cut -c1-400; echo '```'; } | tee -a "$summary"
[[ "$verdict" == "as expected" ]]

#!/usr/bin/env bash
# Temporary probe (never merged). Runs the three plan feed tests of KRI-1845 with no retry on the build verify.sh prepared.
#   green: all three, three times, on the exact code of #2895. Every one must pass.
#   red:   all three, once, with main's PlanBlockFeed.swift. Every one must fail.
set -uo pipefail
mode="$1"
root="$GITHUB_WORKSPACE"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
cd "$root/src/apps/ios"
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
class=KriaUITests/PlanFeedReplyUITests
run() { # name
  local name="$1" status=0
  local out="$root/test-results/ios/probe/$name"
  mkdir -p "$out"
  xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
    -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
    -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
    -test-timeouts-enabled YES -default-test-execution-time-allowance 180 -maximum-test-execution-time-allowance 300 \
    "-only-testing:$class" -resultBundlePath "$out/ui.xcresult" test-without-building > "$out/ui.log" 2>&1 || status=$?
  passed="$(grep -cE "^Test Case .*PlanFeedReplyUITests .*passed \(" "$out/ui.log")"
  failed="$(grep -cE "^Test Case .*PlanFeedReplyUITests .*failed \(" "$out/ui.log")"
  cat "$out/ui.log"
  { echo "### $name: exit $status, $passed passed, $failed failed"; echo '```'
    grep -E "^Test Case .*(passed|failed) \(|error: -\[KriaUITests|^KRI-1845 |^  (closed|opened|last detail) " "$out/ui.log" | cut -c1-400; echo '```'; } | tee -a "$summary"
  return $status
}
bad=0
if [[ "$mode" == green ]]; then
  for i in $(seq 1 "${PROBE_ROUNDS:-3}"); do run "green-$i"; [[ $? == 0 && "$passed" == 3 && "$failed" == 0 ]] || bad=1; done
elif [[ "$mode" == red ]]; then
  run red-main-panel; [[ "$passed" == 0 && "$failed" == 3 ]] || bad=1
else
  echo "unknown mode $mode"; bad=1
fi
echo "PROBE $mode: $([[ $bad == 0 ]] && echo as expected || echo NOT as expected)" | tee -a "$summary"
exit $bad

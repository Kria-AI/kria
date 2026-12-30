#!/usr/bin/env bash
# Temporary probe (never merged). On the build verify.sh prepared from the exact head of #2988 it runs the retained title
# test, the second pinch before the redraw (slow redraw) and the second pinch after it (fast redraw), three times each,
# without retries. Every run must pass. Their results on the old code are in run 52729576993.
set -uo pipefail
mode=green
root="$GITHUB_WORKSPACE"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
out="$root/test-results/ios/probe/$mode"
mkdir -p "$out"
cd "$root/src/apps/ios"
# After a rebuild the simulator can still start the replaced copy, so both apps are installed afresh.
for app in com.kria.app.dev com.emirerben.kria.uitests.xctrunner; do xcrun simctl uninstall "$sim" "$app" || true; done
bad=0
run() { # test, count, wanted result ("any" = record only)
  local test="$1" count="$2" want="$3" status=0 got verdict="as expected" times=(-parallel-testing-enabled NO)
  # xcodebuild refuses -test-iterations 1 (exit 64), so a single run goes without the flag.
  if (( count > 1 )); then times+=(-test-iterations "$count"); fi
  xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
    -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
    -destination "platform=iOS Simulator,id=$sim" \
    -test-timeouts-enabled YES -default-test-execution-time-allowance 240 -maximum-test-execution-time-allowance 400 \
    "${times[@]}" "-only-testing:KriaUITests/NativeEditorInspectorUITests/$test" \
    -resultBundlePath "$out/$test.xcresult" test-without-building > "$out/$test.log" 2>&1 || status=$?
  cat "$out/$test.log"
  got="$(grep -cE "^Test Case .*$test\]' passed \(" "$out/$test.log") passed, $(grep -cE "^Test Case .*$test\]' failed \(" "$out/$test.log") failed"
  if [[ "$want" == any ]]; then verdict="recorded only"; elif [[ "$got" != "$want" ]]; then verdict="NOT as expected, wanted $want"; bad=1; fi
  { echo "### $mode, $test: $got, xcodebuild exit $status, $verdict"; echo '```'
    grep -E "^Test Case .*(passed|failed) \(|error: -\[KriaUITests" "$out/$test.log" | cut -c1-400; echo '```'; } | tee -a "$summary"
}
retained=testSourcePreviewTextCreationAndAnimations
before=testASecondPinchBeforeTheRedrawStartsFromTheTitleAsTheEditDrawsIt
after=testASecondPinchAfterTheRedrawStartsFromTheTitleAsTheEditDrawsIt
echo "### Head under test: ${PR_2988_HEAD:?}" | tee -a "$summary"
for test in "$retained" "$before" "$after"; do run "$test" 3 "3 passed, 0 failed"; done
exit "$bad"

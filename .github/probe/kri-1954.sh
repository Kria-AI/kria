#!/usr/bin/env bash
# Temporary probe (never merged). Runs the two-pinch tests of KRI-1954, no retries, on the build verify.sh prepared.
#   green: the exact code of #2988. Every run must pass.
#   red:   the app code of its branch point. The held-back-redraw test must fail every time; the retained test depends
#          on how fast the redraw is, so its result is recorded and decides nothing.
set -uo pipefail
mode="$1"
case "$mode" in green|red) ;; *) echo "unknown mode $mode"; exit 1 ;; esac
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
  local test="$1" count="$2" want="$3" status=0 got verdict="as expected"
  xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
    -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
    -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
    -test-timeouts-enabled YES -default-test-execution-time-allowance 240 -maximum-test-execution-time-allowance 400 \
    -test-iterations "$count" "-only-testing:KriaUITests/NativeEditorInspectorUITests/$test" \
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
if [[ "$mode" == green ]]; then
  run "$retained" 3 "3 passed, 0 failed"; run "$before" 2 "2 passed, 0 failed"; run "$after" 1 "1 passed, 0 failed"
else
  run "$retained" 3 any; run "$before" 2 "0 passed, 2 failed"
fi
# A failure counts only if it is the one #2988 fixes: in every run the first error is the box that kept the fingers'
# size (so the app was built, started and pinched), and the false safe-area warning follows. Anything else is not proof.
if [[ "$mode" == red ]]; then
  python3 "$root/.github/probe/kri-1954-intended.py" "$out/$before.log" 2 > "$out/intended.txt" || bad=1
  { echo "### red, $before: is it the intended failure?"; cat "$out/intended.txt"; } | tee -a "$summary"
fi
exit "$bad"

#!/usr/bin/env bash
# Temporary probe (never merged). Runs chat UI tests with no retry on the build verify.sh prepared.
#   tap: the tap on "Open editor" as soon as it shows, 10 times. Every one must pass.
#   journeys: the ways into and out of the editor, the question jump, and normal scroll and keyboard use, 3 times each.
#   main: the same tap test 8 times on main's chat scroll code. Its misses are counted, not required.
set -uo pipefail
mode="$1"
root="$GITHUB_WORKSPACE"
sim="$(cat "$root/test-results/ios/simulator-id.txt")"
cd "$root/src/apps/ios"
c=KriaUITests/CreationUITests; s=KriaUITests/EditorChatSheetUITests; b=KriaUITests/ChatBlankViewportUITests
tap=$c/testOpenEditorTappedAsSoonAsItShowsOpensTheEditor
passed=0; failed=0; status=0
run() { # name, times, tests...
  local name="$1" times="$2"; shift 2
  local out="$root/test-results/ios/probe/$name" filters=()
  mkdir -p "$out"; status=0
  for test in "$@"; do filters+=("-only-testing:$test"); done
  xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
    -derivedDataPath "$root/src/apps/ios/.derived-data" CODE_SIGNING_ALLOWED=NO \
    -destination "platform=iOS Simulator,id=$sim" -parallel-testing-enabled NO \
    -test-timeouts-enabled YES -default-test-execution-time-allowance 240 -maximum-test-execution-time-allowance 300 \
    -test-iterations "$times" "${filters[@]}" -resultBundlePath "$out/ui.xcresult" test-without-building > "$out/ui.log" 2>&1 || status=$?
  passed=$(grep -cE "^Test Case .* passed \(" "$out/ui.log"); failed=$(grep -cE "^Test Case .* failed \(" "$out/ui.log")
  { echo "### $name: $passed passed, $failed failed of $(( times * $# )) runs, no retries (xcodebuild exit $status)"; echo '```'
    grep -E "^Test Case .*(passed|failed) \(|error: -\[KriaUITests" "$out/ui.log" | cut -c1-400
    grep -oE "open editor tap: .*" "$out/ui.log" | sort | uniq -c; echo '```'; } | tee -a "$GITHUB_STEP_SUMMARY"
  wanted=$(( times * $# ))
}
case "$mode" in
  tap) run tap 10 "$tap" ;;
  journeys)
    run journeys 3 "$c/testEditorAIHaloWorkingAndOpaqueAccessibilitySurfaces" \
      "$c/testOpenEditorInsideTheEditorsKriaSheetReturnsToTheEditor" \
      "$c/testOpenEditorInsideTheEditorsKriaSheetWithKeyboardOpenReturnsToTheEditor" \
      "$c/testEditorChatDraftPersistsWhenReturningToTheMainChat" \
      "$c/testEditorAIActivityCompletingReducedMotionCapture" \
      "$c/testEditorAIActivityStopsOnRejectedPromptAndKeepsTheDraft" \
      "$c/testEditorAIActivityUsesTheLiveRequestAcrossRepeatedPromptsAndBackgrounding" \
      "$c/testChangedEditorPreviewRetainsOldPictureAndBlocksExportThenSupportsManualUndo" \
      "$c/testChatUsesTheRequestedUploadAndReturnsToItsTimelinePlacement" \
      "$c/testDiscardingChangesInAChatOpenedEditorKeepsThemOutOfTheNextEditorStateTurn" \
      "$s/testComingBackFromTheEditorAfterASendKeepsTheMainChatDrawn" \
      "$b/testViewQuestionBringsAnOldQuestionOnScreenAndKeepsItThere" \
      "$b/testRaisingTheKeyboardInALongMixedChatKeepsTheRowsDrawn" \
      "$c/testIncomingResponseDoesNotPullReaderFromScrolledHistory" \
      "$c/testJumpingToLatestTwiceAtTheSameHeightRestsAtTheEnd" ;;
  main) run main-control 8 "$tap"
    echo "main's scroll code missed $failed of $wanted taps" | tee -a "$GITHUB_STEP_SUMMARY"
    # A control that ran short proves nothing either way.
    [[ $(( passed + failed )) -eq $wanted ]]; exit ;;
  *) echo "unknown mode $mode" >&2; exit 2 ;;
esac
# Every run counted: a test that did not run is not a pass.
[[ "$status" -eq 0 && "$failed" -eq 0 && "$passed" -eq "$wanted" ]]

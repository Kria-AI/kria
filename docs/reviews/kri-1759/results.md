# KRI-1759 verification results

Offline fixtures only. No live model, image or provider calls, no device, no export.

Environment: Xcode 27.2, iPhone 17 Pro simulator on iOS 26.5.

Commands, from `src/apps/ios`:

```
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -destination "platform=iOS Simulator,id=$UDID" CODE_SIGNING_ALLOWED=NO build-for-testing
xcodebuild <same options> -parallel-testing-enabled NO test-without-building -only-testing:<target/class>
```

## Final run

App code at commit `25e62a1143`, one run: KriaTests GeneratedMediaTests,
OverlayAskCardsTests, OverlayGenerationTests, OverlayBatchTests and KriaUITests
OverlayChatUITests, OverlayGenerationUITests, GeneratedMediaUITests.

```
Test Suite 'GeneratedMediaTests' passed at 2026-12-04 14:00:33.493.
	 Executed 10 tests, with 0 failures (0 unexpected) in 0.033 (0.036) seconds
Test Suite 'OverlayAskCardsTests' passed at 2026-12-04 14:00:33.566.
	 Executed 28 tests, with 0 failures (0 unexpected) in 0.066 (0.073) seconds
Test Suite 'OverlayBatchTests' passed at 2026-12-04 14:00:33.756.
	 Executed 7 tests, with 0 failures (0 unexpected) in 0.187 (0.189) seconds
Test Suite 'OverlayGenerationTests' passed at 2026-12-04 14:00:36.174.
	 Executed 7 tests, with 0 failures (0 unexpected) in 2.417 (2.418) seconds
Test Case '-[KriaUITests.GeneratedMediaUITests testApprovedNarrationPreviewThenUseAttachesAudioWithoutImageAsset]' passed (22.767 seconds).
Test Case '-[KriaUITests.GeneratedMediaUITests testDisabledCapabilitiesPreserveRecordImportAndHideGeneration]' passed (15.779 seconds).
Test Case '-[KriaUITests.GeneratedMediaUITests testImageRecoveryAfterProcessRelaunchNeverPostsAgain]' passed (36.138 seconds).
Test Case '-[KriaUITests.GeneratedMediaUITests testRejectedImageEditRequiresEditAndExplicitNewSubmission]' passed (38.278 seconds).
Test Case '-[KriaUITests.GeneratedMediaUITests testRejectedOverlayKeepsItsPromptAndTryAgainRunsAtOnce]' passed (26.345 seconds).
Test Case '-[KriaUITests.GeneratedMediaUITests testTwoOverlaysEachWithTheirOwnPromptAreUsedTogether]' passed (34.590 seconds).
Test Suite 'GeneratedMediaUITests' passed at 2026-12-04 14:03:31.515.
	 Executed 6 tests, with 0 failures (0 unexpected) in 173.897 (173.901) seconds
Test Case '-[KriaUITests.OverlayChatUITests testAPartlyFailedSetKeepsTheReadyOnesRetriesOnlyTheFailedOneAndReviewOpensTheSheetAtResults]' passed (32.292 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testCancellingTheComposeCardLeavesNoCardAndAFlagOffServerKeepsTheOldSheet]' passed (18.999 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testLetKriaDecideFromTheEditorsOwnChatSheetClosesItOntoTheEditor]' passed (46.755 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testLetKriaDecideInTheChatCardOpensTheEditorsLetKriaChoose]' passed (45.122 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testLetKriaDecideInTheSheetOpensTheEditorsLetKriaChooseWithAPlan]' passed (57.510 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testReduceTransparencyDrawsSolidCardsAndSheet]' passed (30.395 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testRelaunchingMidGenerationMakesTheRestWithoutChargingAgain]' passed (35.337 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testTheGenerateTileAsksInTheChatAndTheCreatorCanDescribeTwoOverlays]' passed (27.128 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testTheResultsSheetAlsoSendsLetKriaDecideToTheEditor]' passed (48.209 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testTheWholeFlowFromAskThroughAFailedOverlayToReview]' passed (31.040 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testTurkishCardsFitAndSayTheSameThings]' passed (18.179 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testWithTheCapabilityOffAndNoVideoTheSheetOffersOnlyDescribing]' passed (17.173 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testWithTheCapabilityOffTheEditorGenerateMediaOpensItsPanelAndAddsToTheTimeline]' passed (46.060 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testWithTheCapabilityOnTheEditorGenerateMediaStillOpensItsPanelAndAddsToTheTimeline]' passed (46.029 seconds).
Test Suite 'OverlayChatUITests' passed at 2026-12-04 14:11:51.756.
	 Executed 14 tests, with 0 failures (0 unexpected) in 500.227 (500.241) seconds
Test Case '-[KriaUITests.OverlayGenerationUITests testAvailabilityCheckFailureCanBeRetriedWithoutLeavingThePanel]' passed (12.535 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testInlineImageApprovalUsesNormalVisualControlsUndoAndSavedReopen]' passed (40.661 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testMakeAllThenPlaceOnlyThePickedPicturesAsOneUndo]' passed (60.954 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testMixedPlanShowsTheLogoNoticeNextToTheKeptOverlay]' passed (12.484 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testNewLookCanBeAddedAfterAcceptedSourceRegistrationResponseIsLost]' passed (28.222 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testVisualsPlansAndAddsAnEditableNumberOverlay]' passed (20.170 seconds).
Test Suite 'OverlayGenerationUITests' passed at 2026-12-04 14:14:46.788.
	 Executed 6 tests, with 0 failures (0 unexpected) in 175.026 (175.031) seconds
** TEST EXECUTE SUCCEEDED **
```

## Red control: the new tests on the app code before this change

Run on base `50ae60dee5` plus the test commit, before this branch was rebased.
Every failure happens before any plan is requested, so the later correction to
the fixture's planned picture row does not change them.

```
src/apps/ios/Tests/KriaTests/GeneratedMediaTests.swift:100: error: -[KriaTests.GeneratedMediaTests testASavedOldLetKriaDecideSetDropsItsFixedPromptsAndKeepsPaidPictures] : XCTAssertEqual failed: ("["Trip, soft morning light", "Trip, golden hour, long shadows"]") is not equal to ("[]")
src/apps/ios/Tests/KriaTests/GeneratedMediaTests.swift:101: error: -[KriaTests.GeneratedMediaTests testASavedOldLetKriaDecideSetDropsItsFixedPromptsAndKeepsPaidPictures] : XCTAssertEqual failed: ("["Trip, soft morning light", "Trip, golden hour, long shadows"]") is not equal to ("["Trip, soft morning light"]")
Test Case '-[KriaTests.GeneratedMediaTests testASavedOldLetKriaDecideSetDropsItsFixedPromptsAndKeepsPaidPictures]' failed (0.184 seconds).
	 Executed 1 test, with 2 failures (0 unexpected) in 0.184 (0.185) seconds
src/apps/ios/Tests/KriaUITests/OverlayChatUITests.swift:380: error: -[KriaUITests.OverlayChatUITests testLetKriaDecideInTheChatCardOpensTheEditorsLetKriaChoose] : XCTAssertTrue failed - Let Kria decide opens the editor's Generate media panel
Test Case '-[KriaUITests.OverlayChatUITests testLetKriaDecideInTheChatCardOpensTheEditorsLetKriaChoose]' failed (57.288 seconds).
src/apps/ios/Tests/KriaUITests/OverlayChatUITests.swift:359: error: -[KriaUITests.OverlayChatUITests testLetKriaDecideInTheSheetOpensTheEditorsLetKriaChooseWithAPlan] : XCTAssertFalse failed - no fixed prompts: nothing about them came from the video
Test Case '-[KriaUITests.OverlayChatUITests testLetKriaDecideInTheSheetOpensTheEditorsLetKriaChooseWithAPlan]' failed (37.370 seconds).
src/apps/ios/Tests/KriaUITests/OverlayChatUITests.swift:420: error: -[KriaUITests.OverlayChatUITests testTheResultsSheetAlsoSendsLetKriaDecideToTheEditor] : XCTAssertTrue failed - Let Kria decide opens the editor's Generate media panel
Test Case '-[KriaUITests.OverlayChatUITests testTheResultsSheetAlsoSendsLetKriaDecideToTheEditor]' failed (64.403 seconds).
src/apps/ios/Tests/KriaUITests/OverlayChatUITests.swift:310: error: -[KriaUITests.OverlayChatUITests testWithTheCapabilityOffAndNoVideoTheSheetOffersOnlyDescribing] : XCTAssertFalse failed - there is no video to plan from, so Kria is not offered
Test Case '-[KriaUITests.OverlayChatUITests testWithTheCapabilityOffAndNoVideoTheSheetOffersOnlyDescribing]' failed (16.547 seconds).
	 Executed 5 tests, with 5 failures (0 unexpected) in 221.620 (221.625) seconds
** TEST EXECUTE FAILED **
```

The editor chat sheet test first failed on its own selector. Corrected, on the
same old app code:

```
src/apps/ios/Tests/KriaUITests/OverlayChatUITests.swift:427: error: -[KriaUITests.OverlayChatUITests testLetKriaDecideFromTheEditorsOwnChatSheetClosesItOntoTheEditor] : XCTAssertTrue failed - Let Kria decide opens the editor's Generate media panel
Test Case '-[KriaUITests.OverlayChatUITests testLetKriaDecideFromTheEditorsOwnChatSheetClosesItOntoTheEditor]' failed (62.420 seconds).
** TEST EXECUTE FAILED **
```

## Other checks

- `python3 scripts/ios/localization.py check`, `scan` and `built`: OK.
- `make check-test-registries`: OK.
- `pytest scripts/ios/tests` plus `scripts/ci/` `test_select_tests.py`,
  `test_journey_gate.py`, `test_render_evidence.py` and `test_ci_throughput.py`: 328 passed, 1448 subtests
  passed (before the rebase). `test_api_lint.py` and `test_api_tests.py`, also in
  the `/verify` selection, were not run.
- gstack `/verify`: `ENV`, not green. Its selected pytest runner expects
  `src/apps/api/.venv`, which this worktree does not have. The line above runs
  script tests with another checkout's virtualenv.

## Not covered

- No live plan from a real transcript and no physical iPhone.
- Hiding "Let Kria decide" is exercised only with no video at all. Offline, Low
  Data Mode and a still-loading editor are not tested separately.
- Leaving Visuals before the availability check answers, which drops the request,
  has no automated test: the fixture answers at once.
- A set already answered "Let Kria decide" by an older build is covered by the
  existing `OverlayAskCardsTests` planning tests, not by a UI test.
- Turkish and German reuse existing strings; the new path was not screenshotted
  in either language.
- iOS 27.2 and the full iOS suite were not run.

# KRI-1754 verification results

Offline fixtures and stubbed requests only. No live model, image or provider calls, no device, no export.

Environment: Xcode 27.2, iPhone 17 Pro simulator on iOS 26.5. App code at commit `96dd561911`.

Commands, from `src/apps/ios`:

```
xcodebuild -project Kria.xcodeproj -scheme Kria -destination "platform=iOS Simulator,id=$UDID" \
  -skipPackagePluginValidation CODE_SIGNING_ALLOWED=NO -parallel-testing-enabled NO build-for-testing
xcodebuild <same options> test-without-building -only-testing:<target/class[/test]>
```

## Unit: KriaTests/OverlayBatchTests, OverlayGenerationTests, GeneratedMediaTests

```
Test Case '-[KriaTests.GeneratedMediaTests testDefiniteRejectionClearsReceiptAndRequiresExplicitReset]' passed (0.006 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testImageEditCarriesSourceGenerationAndStableEvent]' passed (0.002 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testNarrationReadyUsesOperationReceiptWithoutVisualPoolAsset]' passed (0.003 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testOldServersKeepGenerationHidden]' passed (0.003 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testReadyRequiresPreviewAndAssetBeforeUse]' passed (0.000 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testResumedImageEditRequiresOriginalSourceGeneration]' passed (0.001 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testResumedNarrationRefusesChangedScript]' passed (0.001 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testUncertainFailuresKeepStableReceiptForStatusOnlyRecovery]' passed (0.004 seconds).
Test Case '-[KriaTests.GeneratedMediaTests testUnknownAndFailedOperationsNeverPollOrBecomeUsable]' passed (0.000 seconds).
	 Executed 9 tests, with 0 failures (0 unexpected) in 0.019 (0.034) seconds
Test Case '-[KriaTests.OverlayBatchTests testAMadePictureRemovedFromVisualsIsForgotten]' passed (0.020 seconds).
Test Case '-[KriaTests.OverlayBatchTests testAPickedPictureThatCannotBeAddedPlacesNothing]' passed (0.035 seconds).
Test Case '-[KriaTests.OverlayBatchTests testAPictureIsPaidForOnceAcrossRetryPlacingSomeAndMakingAgain]' passed (0.033 seconds).
Test Case '-[KriaTests.OverlayBatchTests testAPlanForAnEarlierEditPlacesNothing]' passed (0.004 seconds).
Test Case '-[KriaTests.OverlayBatchTests testMakingMakesEveryPictureAndPlacesNothing]' passed (0.001 seconds).
Test Case '-[KriaTests.OverlayBatchTests testPicturesAreMadeAndPickedOnlyUpToTheRoomTheEditHas]' passed (0.010 seconds).
Test Case '-[KriaTests.OverlayBatchTests testPlacingPlacesExactlyThePickedRowsAsOneEdit]' passed (0.003 seconds).
	 Executed 7 tests, with 0 failures (0 unexpected) in 0.106 (0.108) seconds
Test Case '-[KriaTests.OverlayGenerationTests testAppliedNumberKeepsAuthoredTimeSurvivesReopenAndUndoesOnce]' passed (0.002 seconds).
Test Case '-[KriaTests.OverlayGenerationTests testFingerprintChangesForUnsavedCaptionAndTimelineEdits]' passed (0.001 seconds).
Test Case '-[KriaTests.OverlayGenerationTests testGeneratedImageUsesOrdinaryVisualCustomizationAndSnapshotPersistence]' passed (0.006 seconds).
Test Case '-[KriaTests.OverlayGenerationTests testPlanPersistsStableProposalIdentityAndManualReviewChanges]' passed (0.002 seconds).
Test Case '-[KriaTests.OverlayGenerationTests testTimingRejectsInvalidAndOutOfBoundsProposals]' passed (0.000 seconds).
Test Case '-[KriaTests.OverlayGenerationTests testTransparentFixtureOverlayExportsAtItsPlannedWindow]' passed (2.769 seconds).
Test Case '-[KriaTests.OverlayGenerationTests testUnsavedChangeRejectsAPlanWithoutAddingAnything]' passed (0.004 seconds).
	 Executed 7 tests, with 0 failures (0 unexpected) in 2.785 (2.787) seconds
	 Executed 23 tests, with 0 failures (0 unexpected) in 2.910 (2.929) seconds
	 Executed 23 tests, with 0 failures (0 unexpected) in 2.910 (2.930) seconds
** TEST EXECUTE SUCCEEDED **
```

## UI: KriaUITests/OverlayGenerationUITests

```
Test Case '-[KriaUITests.OverlayGenerationUITests testAvailabilityCheckFailureCanBeRetriedWithoutLeavingThePanel]' passed (12.663 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testInlineImageApprovalUsesNormalVisualControlsUndoAndSavedReopen]' passed (39.866 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testMakeAllThenPlaceOnlyThePickedPicturesAsOneUndo]' passed (53.549 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testMixedPlanShowsTheLogoNoticeNextToTheKeptOverlay]' passed (11.856 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testNewLookCanBeAddedAfterAcceptedSourceRegistrationResponseIsLost]' passed (26.656 seconds).
Test Case '-[KriaUITests.OverlayGenerationUITests testVisualsPlansAndAddsAnEditableNumberOverlay]' passed (19.260 seconds).
	 Executed 6 tests, with 0 failures (0 unexpected) in 163.850 (163.855) seconds
	 Executed 6 tests, with 0 failures (0 unexpected) in 163.850 (163.857) seconds
	 Executed 6 tests, with 0 failures (0 unexpected) in 163.850 (163.858) seconds
** TEST EXECUTE SUCCEEDED **
```

## UI: the other tests that drive this panel or its request records

These ran on the same app code, before a test-only cleanup in OverlayGenerationUITests.

```
Test Case '-[KriaUITests.GeneratedMediaUITests testApprovedNarrationPreviewThenUseAttachesAudioWithoutImageAsset]' passed (23.760 seconds).
Test Case '-[KriaUITests.GeneratedMediaUITests testDisabledCapabilitiesPreserveRecordImportAndHideGeneration]' passed (15.025 seconds).
Test Case '-[KriaUITests.GeneratedMediaUITests testImageRecoveryAfterProcessRelaunchNeverPostsAgain]' passed (34.789 seconds).
Test Suite 'GeneratedMediaUITests' passed at 2026-12-04 09:41:21.956.
Test Case '-[KriaUITests.OverlayChatUITests testWithTheCapabilityOffTheEditorGenerateMediaOpensItsPanelAndAddsToTheTimeline]' passed (46.281 seconds).
Test Case '-[KriaUITests.OverlayChatUITests testWithTheCapabilityOnTheEditorGenerateMediaStillOpensItsPanelAndAddsToTheTimeline]' passed (45.433 seconds).
Test Suite 'OverlayChatUITests' passed at 2026-12-04 09:42:53.673.
```

## Red control: the new UI test on the app code before this change

```
src/apps/ios/Tests/KriaUITests/OverlayGenerationUITests.swift:145: error: -[KriaUITests.OverlayGenerationUITests testMakeAllThenPlaceOnlyThePickedPicturesAsOneUndo] : XCTAssertTrue failed
src/apps/ios/Tests/KriaUITests/OverlayGenerationUITests.swift:140: error: -[KriaUITests.OverlayGenerationUITests testMakeAllThenPlaceOnlyThePickedPicturesAsOneUndo] : XCTAssertTrue failed - "overlay-generation-make-all" Button can be reache
src/apps/ios/Tests/KriaUITests/OverlayGenerationUITests.swift:148: error: -[KriaUITests.OverlayGenerationUITests testMakeAllThenPlaceOnlyThePickedPicturesAsOneUndo] : Failed to tap "overlay-generation-make-all" Button: No matches found for 
Test Case '-[KriaUITests.OverlayGenerationUITests testMakeAllThenPlaceOnlyThePickedPicturesAsOneUndo]' failed (141.899 seconds).
	 Executed 1 test, with 3 failures (0 unexpected) in 141.899 (141.900) seconds
	 Executed 1 test, with 3 failures (0 unexpected) in 141.899 (141.901) seconds
** TEST EXECUTE FAILED **
```

## Known environment failure

On an iOS 27.2 simulator, `testAvailabilityCheckFailureCanBeRetriedWithoutLeavingThePanel`,
`testMixedPlanShowsTheLogoNoticeNextToTheKeptOverlay` and
`testNewLookCanBeAddedAfterAcceptedSourceRegistrationResponseIsLost` fail on the untouched base `3e61350c6c`:
"Planning waits for the account gate" times out. With this change on 27.2 the same step failed, and the screen
recording shows the tap on "Let Kria choose" not selecting the segment. The same tests pass on iOS 26.5 (above).

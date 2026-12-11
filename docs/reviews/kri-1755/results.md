# KRI-1755 verification results

Offline only: fixtures and stubbed requests, no model or provider calls, no device.

## Ran locally

```
$ python3 scripts/ios/localization.py check
localization check: OK
$ python3 scripts/ios/localization.py scan
localization scan: OK
$ CI_EVENT=pull_request CI_BASE=<origin/main> CI_HEAD=<HEAD> python3 scripts/ci/select-tests.py
Classified 4 changed paths against the PR merge base. Multiple native feature groups changed.
ios_ui=true
ios_ui_groups=full
journey_ids=native-generated-overlay-review
```

The segment titles reuse the catalog keys the system Picker used: "Follow my prompt" (de "Meinem Prompt folgen",
tr "Yazdığıma uy"), "Let Kria choose" (de "Kria entscheiden lassen", tr "Kria seçsin"), "Generation mode".

## Ran in CI

The iOS build, unit tests and UI tests did not run on this Mac. A local arm64 build-for-testing was started on an
iOS 26.5 simulator and stopped when the shared disk reached 0 bytes free. The coordinator of the parallel sessions
then ruled out local app and UI-test builds.

PR CI ([run 47540403251](https://github.com/Kria-AI/kria/actions/runs/47540403251), iOS 26.2) built the app with
this change and passed the unit tests, the 3 named `OverlayGenerationTests` of journey
`native-generated-overlay-review` and 5 smoke UI tests. It did not run the UI tests that tap the control: the change
touches two UI groups (editor: the panel and `OverlayGenerationUITests`; creation: `OverlayChatUITests`), so the
selection is `full`, and `ci.yml` runs `full` as smoke on pull requests. `ios.yml` has no test filter, so they ran
in a manual full native run.

## Full native run (manual `ios.yml`)

[Run 47557381618](https://github.com/Kria-AI/kria/actions/runs/47557381618) on `b278fa0f4`, 5 shards, iPhone 17 Pro
simulator on iOS 26.2 (Xcode 26.3). Every test that touches the control passed:

- `OverlayGenerationUITests`: all six passed, including the three that fail on iOS 27.2 without this change
  (`testAvailabilityCheckFailureCanBeRetriedWithoutLeavingThePanel` shard 4,
  `testNewLookCanBeAddedAfterAcceptedSourceRegistrationResponseIsLost` shard 2,
  `testMixedPlanShowsTheLogoNoticeNextToTheKeptOverlay` shard 3). On 26.2 they also passed before the fix, so this
  shows no regression, not the 27.2 fix.
- `OverlayChatUITests`: all fourteen passed, including the single-tap `testWithTheCapability{Off,On}…` and the three
  "Let Kria decide" tests that read the new identifiers.

The run is red for tests on screens that do not use the Generate media panel:

- `SceneChatUITests`: 12 tests, the same 12 that failed in main's nightly
  [run 47458893549](https://github.com/Kria-AI/kria/actions/runs/47458893549) (`c7d15ae92`, an ancestor of this
  branch with the same iOS app code), plus `testNotNowMakesNothingAndTheOwnPromptStopsAtTheLimit` (the scene prompt
  field held 502 and 504 characters, not 500).
- `ClipOrderUITests.testAMovedClipSaysWhereItWasInTheStripAndInItsPreview`: the reorder drag did not move the row
  (3 of 3 tries); it passed in main's nightly. `CreationUITests.testDraggingComposerCaretToBeginningInsertsTextThere`
  (text drag), `CreationUITests.testEditorAIActivityStopsOnRejectedPromptAndKeepsTheDraft` (failed once, passed on
  retry) and `SlidePostUITests.testRichLayoutFromTheGalleryForEveryCapabilityState` (button not hittable).

## Not run anywhere yet

- iOS 27.2. Red on `3e61350c6c` per `docs/reviews/kri-1754/results.md`; this change needs a 27.2 run of
  `OverlayGenerationUITests` on a Mac with Xcode 27.2.
- VoiceOver reading of the new segments, and the German titles at the largest allowed text size, on a screen.

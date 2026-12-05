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

## Ran only in CI

The iOS build, unit tests and UI tests did not run on this Mac. A local arm64 build-for-testing was started on an
iOS 26.5 simulator and stopped when the shared disk reached 0 bytes free. The coordinator of the parallel sessions
then ruled out local app and UI-test builds. PR CI selects the full iOS UI suite for this change (above), which
includes every test that touches the control:

- `OverlayGenerationUITests` (all six; five tap "Let Kria choose" through `chooseLetKria`)
- `OverlayChatUITests.testWithTheCapability{Off,On}…EditorGenerateMedia…` (single tap, then wait for selected)
- `OverlayChatUITests.testLetKriaDecide…` and `testTheResultsSheetAlsoSendsLetKriaDecideToTheEditor`
  (selected from code by "Let Kria decide", read through the new identifier)

CI runs `macos-15` with Xcode `latest-stable`, so an iOS 26.x simulator. The CI run is linked in the PR.

## Not run anywhere yet

- iOS 27.2. Red on `3e61350c6c` per `docs/reviews/kri-1754/results.md`; this change needs a 27.2 run of
  `OverlayGenerationUITests` on a Mac with Xcode 27.2.
- VoiceOver reading of the new segments, and the German titles at the largest allowed text size, on a screen.

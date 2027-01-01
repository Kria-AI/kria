# KRI-1952 follow-up: reply chips are tapped only inside the chat's visible band

The change is test-only (`CreationUITests.swift`): `scrollIntoView` measures the band between the workspace header and the
composer. It drags the element fully inside that band before it requires `isHittable`. The reply-option test also checks
"View question" and that the chip's answer is sent exactly once. Background and failure modes are in the PR description.

## How it was run

- Local Mac, Xcode 26.6 (17F113), simulator "iPhone 17 Pro" on the iOS 26.5 runtime, one simulator, one run at a time.
- Head `a3feb2117`: the fix `e3290940e` plus a merge of `origin/main` `c5198d916`.
- Build: `xcodebuild build-for-testing` with `verify.sh`'s project, scheme and derived-data arguments.
- Test: `xcodebuild test-without-building -parallel-testing-enabled NO -test-timeouts-enabled YES -default-test-execution-time-allowance 600 -maximum-test-execution-time-allowance 900 [-test-iterations 3] -only-testing:KriaUITests/CreationUITests/<test>`.
  - **No `-retry-tests-on-failure`.** Every iteration counts.
  - The first attempt used `verify.sh`'s 180/300 s allowance. It timed out because another app was loading the Mac. Every later run used 600/900 s. The allowance only stops hung tests; no assertion or wait in the test changes.
- Red control: `CreationUITests.swift` replaced by the merge base's version (`git show c5198d916:…`), rebuilt, run, then restored with `git checkout HEAD --`.

## Results

| Run | Build | Iterations | Result |
| --- | --- | --- | --- |
| Target, allowance 180/300 s | fix | 1 of 3 ran | **Timed out** at 180 s. The app took 115 s to launch (load average 60–80). The test had reached the chips and "Type my own", and was in its first drag of `reply-option-1`. XCTest then restarted and ran 0 tests. |
| Target, allowance 600/900 s | fix | 3 | 2 passed (83.4 s, 164.0 s). **1 failed before any chip**: `createFreshChat`, `CreationUITests.swift:5355` (`drawer-new-chat` not there within 3 s), then `:5357` and `:5358`. This helper is unchanged by the fix. On `main` the same helper failed the same way in another test on this Mac under the same load. |
| 8 neighbouring `scrollIntoView` tests, once each | fix | 1 each | **8 of 8 passed** (see below). |
| Target with the fix reverted (red control), 600/900 s | merge base's test file | 3 | **3 of 3 failed** at `CreationUITests.swift:4113`: `XCTAssertTrue failed - reply-option-1 must be on screen before it is tapped` (30.8, 29.4, 28.4 s). |
| Target, second run, 600/900 s (load average about 15) | fix, rebuilt | 3 | **3 of 3 passed** (35.8, 34.7, 36.4 s). |

Neighbouring tests, one pass each:
- `testFinishedEditLearningChatAcceptAndDismiss` (59.9 s)
- `testReceiptChipsAndGuessedNamesStartACorrection` (53.8 s)
- `testReplyWithReceiptsShowsOneLeadAndStaticRowsOnce` (19.6 s)
- `testCollapsedReplyShowsTheLeadAndKeepsTheRestBehindDetails` (30.0 s)
- `testCollapsedReplyAtAccessibilityTextSize` (48.7 s)
- `testCreativeCopyQuestionShowsOneQuestionAndCompactReturnLink` (27.6 s)
- `testStoryQuestionSendsEachPartsWordsOnce` (28.6 s)
- `testStoryQuestionLetKriaDecideSendsTheRecommendedOption` (17.6 s)

A first neighbour run was started by mistake while the target run was still writing its results. It was stopped within seconds, discarded and run again alone; only that second run is counted.

All fix iterations that reached the chips passed: 5 of 5. The other two iterations failed before or outside the fix's steps, both while the Mac was heavily loaded.

## What the passing runs recorded

The before-tap note, after "View question" (identical in both passes of the 600 s run):

> before the tap: reply-option-1 x 16.0–386.0 y 252.3–300.3, inside the band true, hittable true, enabled true; band y 106.0–728.0; header x 0.0–402.0 y 62.0–106.0; composer top 728.0; … Latest pill x 157.2–245.2 y 647.5–692.5; keyboard none; element is in the transcript

- The band starts at the header's bottom (106 pt), which the old helper ignored.
- On the merge base the chip sits under the header and the old helper never scrolls, which is why the control fails.
- In each pass, the chat order after the tap held exactly one `You: About 0.8 seconds` and one server echo. The test's exactly-once assertions passed.

Result bundles, logs and exported attachments were kept locally (not committed) under
`test-results/reply-chips/20270101-1858/`:
- `fix-target-x3`, `fix-target-x3-allow600`, `fix-target-x3-second`;
- `fix-neighbours-x1`;
- `reverted-target-x3`;
- `aborted-overlap-neighbours.log`.

## Not covered

- Hosted CI has not run this head.
- The KRI-1952 recap bar above the composer has no container identifier, and none of these fixtures shows it.
- The `createFreshChat` setup failure under load is separate from this change. It is not fixed here.

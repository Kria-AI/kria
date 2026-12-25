# KRI-1379 step 2: flaky iOS unit tests, fixed at the cause

Four tests failed on `main` and passed on rerun. This records why each one failed, what changed and the
reproduction before and after. Simulator: a private clone of iPhone 17 Pro (iOS 26, Xcode 26.6), its own
`-derivedDataPath`, on a 15-core Mac. "Load" is `yes > /dev/null` on 13 cores (all but 2). Other sessions'
simulators ran on the same Mac throughout (1-minute load average about 145 during the first run).

Every run used:

```bash
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath <own> CODE_SIGNING_ALLOWED=NO -destination "platform=iOS Simulator,id=<own clone>" \
  -parallel-testing-enabled NO -test-iterations 30 -run-tests-until-failure \
  -only-testing:<test> test-without-building
```

Plain CPU load did not reproduce two of the four. CI shows the reason: the runner stalls the whole test
process, not only the CPU (`BackgroundUploadRetryTests.testARecoveredUploadWhoseStagedFileIsGoneReleasesItsClaim`,
a synchronous test, took 20.95 s in run 43026700447; the failing upload test took 16.9 s in run 42881213617).
So those runs add a stall model on top of the load: the test host is sent `SIGSTOP` for S seconds after
every R seconds of running (`kill -STOP` / `kill -CONT` on the `Kria.app/Kria` process of that simulator).

## 1. `LiveBackgroundPreviewTests.testTheLoopedBackgroundWrapsOnlyAtTheEndOfAPass`

CI: runs 42465245478, 42482060682, 42988132881, 43209538327.

Failure modes (written before editing):

1. The sampler is held back for longer than a frame, so neighbouring samples skip frames. A skip across the
   loop point lands mid-pass (`209, 60, 65`) and fails "after a wrap the next frames are the start of the pass".
2. The sampler is held back for about a second, so the sample before it (mid-pass, `129`) and the one after
   it (start of the next pass, `28`) read as "a wrap from the middle" of a pass.
3. The test counted 11 s of wall clock, not passes, so a slow runner sees fewer wraps.
4. App side, the regression it pins: the looper preloads the next copy, whose output reports frame 0 as new
   about 3 frames before the end of the pass; drawing it shows the first frame early, then resumes the
   pass, then holds a stale frame at the real loop point.
5. App side: an output attached late misses a pass's first frames (covered by
   `testEveryLoopedItemHasAnOutputWaitingAndFramesAreDecodedAtTheDrawnSize`).

Cause: modes 1 to 3. Holding the test process back for 1 s at a time reproduces both CI messages at once,
while the player keeps real time. Not proven: a timestamped copy of the old test ran 120 more times under the same
load without failing, so no failure was caught with sample times. A player that skipped to the next copy
mid-pass would read the same way, and the live-looper tests that remain would not catch such a skip.

Change: frame picking moved into `LoopedFramePicker` (same code, now taking the item on screen, the outputs
and the host time as inputs; `AVPlayerItemVideoOutput` conforms to a three-method protocol). The test drives
it through three looper copies on a scripted clock, twice a frame for two full rotations, with each copy's
output behaving as measured in mode 4. It asserts the exact frame due at every tick. It runs in 0.5 s
instead of 11 to 14 s. The two live-player tests above it still cover the real looper.

| Run | Condition | Result |
| --- | --- | --- |
| before | load | failed on iteration 20 (19 passed): `... 132, 136, 139, 27, 28 ...` "every wrap leaves from the last frames of a pass" |
| before (diagnostic build) | load + stall 1 s every 2.5 s | failed on iteration 1: `... 41, 46, 60, 136, 168 ...` "after a wrap the next frames are the start of the pass" |
| after | load | 30/30 |
| after | load + stall 1 s every 0.2 s | 30/30 (27 stalls) |
| red control | load, pre-fix picking (first output with a new frame) | fails: "at tick 115 (pass 0) frame 0 was drawn where frame 57 was due" |

## 2. `NativeEditorRenderCompilerTests.testPhotoAndVideoOverlayPlaybackAdvancesAfterScrubbing`

CI: runs 41632135036, 41721151965 (line 1618), 42915872402 (line 1773): `XCTAssertNotNil(session.scrubPreviewFrame)`.

Failure modes (written before editing):

1. The drag slept 60 ms per step. A composed still that takes longer than a step finishes after a newer
   request, and the session drops it on purpose (only the newest position is shown), so no still lands
   during the drag.
2. After the last seek the test waited 2.5 s of wall clock for a still; on a loaded runner one still (or two,
   with the one in flight) takes longer.
3. The newest still can still be rendering when Play is tapped, and must not cover playback when it lands.
4. Play must play on from the scrub position into the photo or video overlay.
5. A new scrub must pause playback.

Cause: modes 1 and 2. Under load the test failed on both kinds (image and video) in its first iteration.
After the change, iterations took 3.0 to 14.2 s under the same load, which no fixed 2.5 s budget covers.

Change: a DEBUG-only seam, `NativeEditorSession.finishScrubFramesForTesting()`, returns when the scrub
stills already asked for have been rendered and shown (or dropped). The slow drag awaits each still; the
fast drag and Play run without waiting, so mode 3 is still exercised. The playback wait (mode 4) is
unchanged: it counts 160 poll turns rather than a deadline, and it never failed in CI.

| Run | Condition | Result |
| --- | --- | --- |
| before | load | failed on iteration 1, both kinds, line 1773 (the CI failure) |
| after | load | 30/30 (3.0 to 14.2 s each) |

## 3. `BackgroundUploadRetryTests` (selection tests)

CI: run 42881213617 `testChoosingTheSameAssetAgainUploadsItOnlyOnce` (line 924, 16.9 s), run 43026700447
`testChoosingAnAssetWhoseClipWasRemovedElsewhereUploadsItAgain` (line 945, 8.2 s).

Failure modes (written before editing):

1. The tests polled for the selection's effects with a 5 s wall-clock deadline. A stall longer than what
   is left of it, with the selection still pending, fails the test although the work completes moments later
   (CI: the next assertions, 200 ms later, passed).
2. The negative checks slept 200 ms and then asserted nothing more was sent. A duplicate upload that had not
   run yet would pass them.
3. App side: a second choice of the same asset starts a second upload (guarded twice: `selectionTasks` and
   the ledger).
4. App side: a stale ledger entry blocks choosing an asset again.

Cause: mode 1. The CI durations above match it exactly: the deadline expired during a stall.

Change: `BackgroundUploadCoordinator.select` returns the selection work it started (`@discardableResult`,
nil when the choice started nothing; the picker ignores it). The harness keeps those tasks and the tests
await them, so a pass or a failure no longer depends on the runner's speed, and "nothing more was sent" is
checked after everything that was started has finished. The same change applies to the sibling tests that
polled selection work the same way (`testChoosingAnAssetStartsUploadingBeforeTheUserTapsDone`,
`testUnchoosingWhileUploadingCancelsItAndCleansUp`, `testAnAssetJustAttachedIsNotUploadedAgainBeforeTheAttachedListCatchesUp`
and the five KRI-180 failed-load tests). Tests that hold a reservation open still poll (`waitUntil`): their
selection work cannot finish until the test answers it, and none of them failed in CI.

| Run | Condition | Result |
| --- | --- | --- |
| before | load | 60/60 (not reproduced; slowest 0.5 s) |
| before | load + stall 6 s every 1.3 s | 60/60 (not reproduced) |
| before | load + stall 6 s every 0.05 s | failed after 36 passes: line 924, the CI failure |
| after | load + stall 6 s every 0.05 s | 60/60 (30 iterations of both tests) |
| red control | ledger dedupe removed (both guards) | 4 failures in 3 tests, including the two former sleep checks |

## Regression

Under load, 2 iterations: `BackgroundUploadRetryTests`, `RerecordUploadTests`, `LiveBackgroundAsyncSegmentationTests`,
`LiveBackgroundCompositingTests`, `LiveBackgroundPreviewTests`, `LiveBackgroundTuningTests`,
`NativeEditorRenderCompilerTests`, `TalkBenchVideoFixtureTests`, `TeleprompterBackgroundTests`,
`UploadFileSharingTests`: 454 passed, 0 failed.

## 4. `NativeEditorSessionTests.testEditorResume*`: left unchanged

CI: runs 41700098824 (2026-11-03) and 42412737860 (2026-11-07), both
`testEditorResumeWithPersistedAndServerStopTakesTwoTapsAndSurvivesRestoration`, both before #2270 merged
(2026-11-10). #2270 found the cause (the first tap queued behind the decline's status read, then discarded by
`stopAll()` in the test's teardown) and reproduced it by forcing that order (5/5 before, 20/20 after).

| Run | Condition | Result |
| --- | --- | --- |
| current `main`, all three `testEditorResume*` | load | 90/90 |
| current `main`, all three | load + stall 6 s every 0.05 s | 90/90 |
| test body before #2270 | load | 30/30 |
| test body before #2270 | load + stall 6 s every 0.05 s | 30/30 |

Neither model reproduces it, before or after #2270, and no `main` run has failed on it since. Its remaining
waits are a 5 s `waitUntil` added by #2270 and two 5 s poll loops. Making them event-driven needs a way to
await `DeviceRenderSessions`' queued re-reads, a change to a model-checked state machine
(`verify-phone-render`) that this flake does not justify without a reproduction.

## 5. KRI-1861: the scrub-follow and changed-scene tests

CI: job 155059097812 (scrub) and job 155113624638 (scene), both on PR #2790, which changed no iPhone code (same
iPhone tree as a green run). Job 155014462205 is a green run of the same code, for comparison. Each rerun cost about
45 minutes. No reproduction on a Mac: the evidence is those logs and the repeat runs below.

### `TimelineScrubFollowTests.testPreviewFollowsDragsAndReversalsAndSettlesOnTheCutFrame`

Failure modes (written before editing):

1. A back-and-forth leg with no new frame was excused only when shorter than two idle turn renders. On CI that limit
   was 166-286 ms (six drives in the three runs) against legs of 200 ms plus timer overshoot, so timer jitter decided
   the verdict.
2. The calibration is idle, but the first turn after the flick starts with the preview still catching up on the flick:
   it took 236 ms and 630 ms to show its new direction in two of those drives (about a second in earlier CI runs).
3. A longer leg or a looser rule lets a preview that stopped following pass: the fix makes the test unfailable.
4. App side: a turn's frames stop coming (the regression the rule exists for).

Cause of the CI failures: 1, with 2 behind the slow legs. In job 155059097812 the first turn after the flick showed
its first frame 236 ms after the turn, after its 200 ms leg had ended, and the limit was 212 ms. In job 155014462205
two legs had no frame and were excused (limit 286 ms).

Change in this PR: the report has a `legs` entry per leg (turn time, length, limit, first new frame, display and finger
frames, verdict) and the failure message names each failing leg. The pass/fail rule is unchanged.

What the repeat runs showed (2026-12-21, slower runners than on 2026-12-18):

- On the current rule the test passed 20 of 20, but only 50 of 240 legs were long enough to be held to it: limits were
  217-783 ms against 200 ms legs, and all 63 legs with no new frame were excused. On a slow runner the rule can hardly fail
  (mode 3 already holds today); on a runner whose limit is near 200 ms it is the coin toss of the CI failures.
- A candidate fix sized each leg `max(200 ms, 1.5 x two turn renders)` on the machine and gave the first turn after the
  flick its own budget (`max(1.5 s, three floors)`), with a red control that withholds frames through a DEBUG seam.
  Every leg was then held to the rule. It passed 40 of 40 drives with thumbnails off and 36 of 40 with thumbnails
  loading. In the 4 failing drives the preview showed no new frame for 0.4-1.1 s in legs 2-4, right after the flick.
  Those drives' flick frames took 0.9-1.6 s (95th percentile) against an idle two-render floor of 0.24-0.42 s.
- So the remaining failures are not jitter. While the flick's thumbnails decode (one shared tile decoder, software
  decode on the simulator), the preview sometimes stops following a turn for up to a second. An idle calibration
  cannot predict it, and the drive's own measures cannot either: at the first turn the flick's delays are not known
  yet (at most 0.45 s can be observed), and excusing legs shorter than the flick's delay afterwards makes the rule
  unfailable on a congested runner (its red control would then fail).

Follow-up, per review of the KRI-1861 PR (2026-12-21): this PR does not fix the stall. The app fix is separate work:
give preview updates priority over thumbnail decoding during a drag, then repeat the test with thumbnails on and off,
and replay on a physical iPhone. The stricter rule waits for that fix.

The candidate fix is commit 217ba704b on `claude/kri-1861-flaky-tests-b4be80`.

KRI-1895 (2026-12-21) brings the stricter rule, its red control
(`testTheBackAndForthRuleFailsWhenThePreviewStopsFollowing`) and the DEBUG withhold seam onto `main`, with the app fix:
while a timeline drag moves, `KriaSourceFilmstripLoader` holds tile decodes (`TimelineThumbnailDragGate`). Tiles off
screen wait for the release or a finger at rest (no sample for 250 ms); a tile on screen decodes at most once a second
counted from the drag's start or the last decode's end; the hold lapses on its own if a release never arrives. The gate
rule has its own clock-injected tests (`TimelineThumbnailDragGateTests`). The scrub test runs its drive with thumbnails
off and then loading in one iteration, so one repeat dispatch measures both:

```bash
gh workflow run ios.yml --repo Kria-AI/kria --ref <branch> \
  -f repeat_tests="KriaTests/TimelineScrubFollowTests/testPreviewFollowsDragsAndReversalsAndSettlesOnTheCutFrame" \
  -f repeat_count=20 -f repeat_runners=2
```

Pass rates and a replay on a physical iPhone are recorded on the KRI-1895 PR.

### `NativeEditorSessionTests.testAChangedSceneOnTheSameCardPlaysItsNewFileAndUndoPlaysTheEarlierOne`

Failure modes (written before editing):

1. The scene fixture (`istanbul.mp4`) is HLG HDR H.264. The preview converts any non-SDR source to SDR H.264 on first
   use (`NativeVP9Source.prepare`), with no time limit, and caches it by content hash, so the first test in a run to
   read it pays the whole conversion.
2. The test waited 20 s, against the file's 60 s default.
3. A failed test's rebuild is not cancelled and the conversion has no in-flight de-duplication, so it keeps converting
   during the next test (14.65 s in the failing run).
4. App side: the card keeps playing the old file, or Undo does not bring the earlier one back.
5. App side: a rebuild that never settles.

Cause: 1 and 2. This test, the first reader, took 6.17 s in the green run and was still `preparing` at 20.48 s in the
red one; the next scene test then took 14.65 s and the one after it 0.31 s (a warm cache). Slow, not stuck.

Change:

- The scene helper writes a small SDR H.264 clip (90x160, 6 s, a colour per scene so each is its own file), which
  plays without conversion. The tests are about which file plays; the conversion has its own tests
  (`NativeVP9SourceTests`). This also covers the sibling scene tests and KRI-1822's version tests, which use the
  same helper.
- A DEBUG seam, `NativeEditorSession.finishSourcePreviewForTesting()`, returns once the rebuild the last edit asked
  for has settled (or its task ended without settling it). The test awaits it and then the condition, both within the
  file's 60 s.
- The failure message carries `sourcePreviewProgressForTesting` (state, preparation step, last settled rebuild against
  the last one asked for) and the preview's own diagnostics record (`source-prepare` steps, downloads, failures),
  which is also attached to the failed test.

The duplicate conversion (mode 3) is a product improvement, proposed separately: it is not needed for these tests.

### Measuring a pass rate on CI

`ios.yml` has a manual repeat job. It builds like the unit leg and runs only the named unit tests `repeat_count` times
on each of 1 to 3 runners (at most 2 at once), with no retry and no stop at the first failure; each runner's summary
gives every test's passes out of runs. It replaces the regression for that dispatch. Each runner is one hosted Mac
for 30 to 60 minutes, so take a CI slot first and start one dispatch at a time.

```bash
gh workflow run ios.yml --repo Kria-AI/kria --ref <branch> \
  -f repeat_tests="KriaTests/TimelineScrubFollowTests/testPreviewFollowsDragsAndReversalsAndSettlesOnTheCutFrame,KriaTests/NativeEditorSessionTests/testAChangedSceneOnTheSameCardPlaysItsNewFileAndUndoPlaysTheEarlierOne" \
  -f repeat_count=20 -f repeat_runners=1
```

For the "before" run the scene test removed its converted copy before each run, so every iteration paid the cold
conversion the CI failures paid.

| Run | Code | Scrub follow | Changed scene |
| --- | --- | --- | --- |
| before | `main` at b5e9b647a + the per-leg report; the scene converted cold every run | 20/20 (50 of 240 legs held to the rule) | 20/20, median 10.1 s, slowest 19.9 s against the 20 s wait |
| after | the scene fix and the candidate scrub fix above | 36/40 (all 4 failures with thumbnails loading) | 40/40, median 2.0 s, slowest 14.9 s |

Runs: before https://github.com/Kria-AI/kria/actions/runs/50704656826, after
https://github.com/Kria-AI/kria/actions/runs/50704620831 (20 iterations per runner; 1 runner before, 2 after).

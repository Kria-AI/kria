# iPhone upload preparation recovery

## Scope

A long pick reportedly errored and the app quit. A later Talk to Camera batch reportedly showed three of eight uploads before a retry succeeded. The attempt grouping, app build, and termination reason are unverified. This change addresses two independently reproduced native preparation failures. It changes neither the video duration cap nor the speech or render route.

## Native path

- The Photos gallery calls `BackgroundUploadCoordinator.select` for each newly chosen asset. A selection ledger prevents repeat selections; the load gate limits concurrent Photos file exports to three.
- `enqueue` validates the file, stages a durable local copy, and waits for the preparation gate. Phone uploads use serial AVFoundation analysis proxy exports; the originals stay local.
- The coordinator reserves the proxy, persists an upload record, and starts a background URLSession PUT. The completed upload attaches to the project through a serialized request using the record's stable client event ID.
- A failed transfer keeps its record and is eligible for manual retry after one automatic retry where the recovery policy permits it. The retry keeps the client upload ID. An unreadable selection before reservation has no upload record and must be picked again.
- On workspace open, the coordinator restores both interrupted staged preparation and pending transfer records.

## Confirmed defects

1. The background assertion expiration callback set the persisted preparation state to `.expired` but did not end the assertion until the pending preparation returned. [UIKit requires the app to end an expired assertion](https://developer.apple.com/documentation/uikit/extending-your-app-s-background-execution-time); otherwise iOS can terminate it. Both intake and resumed preparation now reuse the same idempotent background assertion handle as the editor's Add Clip path.
2. All recent orphaned preparations were subject to the 60-second retry delay, even if a previous process had simply stopped. A workspace open could resume none of the clips. Only an explicit `.retryLater` entry now waits; a fresh `.preparing`, `.expired`, or `.interrupted` entry resumes immediately.

## Evidence

Environment: disposable iPhone 17 simulator, iOS 26.5, Xcode 27.2. Base `32385132ea25f90af3c2ba099aff812e77b0e23e`. All media and requests were synthetic. The test used no original user footage, production account, production API calls, or paid providers.

The first commit, `e137fdcbbd`, adds the failing checks without the fix. The simulator reported:

- `testExpirationMarksEntryExpiredWithoutDeletingStagedFile`: 0 assertion ends while the reservation was suspended; expected 1.
- `testRecentInterruptedPhotoPreparationsResumeOnFirstOpen`: 0 clips queued; expected 3. The inputs are three real generated videos staged under different interruption states, plus a fourth in explicit retry backoff.

After the fix, all 61 `BackgroundUploadRetryTests` passed. This covers the two red controls, real proxy preparation, overlapping admission, selection deduplication, cancellation, retry, and intact staged files. The first UI attempt failed before picking any clips because the simulator dismissed the launch-time Photos permission prompt. The second reached seven of eight picks, but a tap did not increment the counter. Neither run establishes batch recovery. The UI test now handles the permission prompt from launch and checks the selected state before repeating a missed test tap. The third run at `58cef8ab1bf3442b3d7631afc09052881bd2468d` passed:

- The native Photos gallery showed 8 of 10 selected, with Add 8 clips.
- Talk to Camera showed 3 clips ready and 5 files couldn't upload, with Retry.
- One Retry tap left 8 clips ready and removed the failure notice. All eight receipt identifiers were distinct analysis proxy identifiers, including the original three.

The three screenshots were exported and visually inspected. They show the actual synthetic fixture, whose eight assets are copies of the same two-second bundled video. Multi-codec real-device intake and the reported long clip remain unverified.

### Commands

From the isolated worktree, generate the project with `bash scripts/ios/generate-project.sh`. Set `SIM_ID` to a disposable iPhone simulator UDID.

```sh
xcodebuild -project src/apps/ios/Kria.xcodeproj -scheme Kria \
  -configuration Debug -derivedDataPath src/apps/ios/.derived-data \
  -destination "platform=iOS Simulator,id=$SIM_ID" \
  -skipPackagePluginValidation -parallel-testing-enabled NO \
  -only-testing:KriaTests/BackgroundUploadRetryTests \
  -resultBundlePath test-results/ios/upload-recovery.xcresult test
```

Run the eight-pick native UI case with the same command, replacing the test filter with `-only-testing:KriaUITests/CreationUITests/testTalkingBatchRetryKeepsThreeSuccessfulClipsAndAddsFiveMore` and use an unused result bundle path. Its Debug-only fixture accepts exactly three of eight initial transfers and injects connection loss on both automatic attempts for the other five. It verifies the failure copy, then taps Retry and checks the ready count and unique receipt IDs. It also checks that all eight attach as analysis proxies.

Local baseline and patched result bundles are under `test-results/ios/pick-recovery/`:

| Evidence | Bundle | Result |
| --- | --- | --- |
| Red controls | `red.xcresult` | Both failed on the unfixed code |
| Coordinator suite | `green.xcresult` | 61 tests passed; initial UI case failed at permission |
| Second UI attempt | `eight-picks.xcresult` | Eighth test tap did not register |
| Corrected native UI | `eight-picks-retest.xcresult` | Passed, including the 3/8 → 8/8 transition |

The final UI screenshots are in `test-results/ios/pick-recovery/screenshots/` and identified by the manifest. The local preship run passed file drift, release metadata, journey mapping, and test registry checks. Its PR evidence check remains blocked on obtaining a real issue ID. No CI has run.

## Remaining evidence

The iPhone report is not attributed to either reproduced defect. A device crash or watchdog report, or a JetsamEvent report if memory pressure was the termination cause, is needed alongside the TestFlight build and time of failure. No original tester footage is needed to collect the log. The relevant device menu is Settings > Privacy & Security > Analytics & Improvements > Analytics Data. See [Apple's crash report collection procedure](https://developer.apple.com/documentation/xcode/acquiring-crash-reports-and-diagnostic-logs).

No production changes, deployment, or full output render were performed. This is footage intake and recovery evidence, not video-creation fulfillment.

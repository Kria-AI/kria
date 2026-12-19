# KRI-1840: a full iPhone must not read as "couldn't be read"

Issue: [KRI-1840](https://linear.app/kria/issue/KRI-1840). Found during the
KRI-1801 phone runs. Decision on scope and proof: Emir, 2026-12-16 ("A, A").

## The incident

On 2026-12-16 a creator picked a 56 s, 390 MB camera take (HEVC Main 10,
1728x3072, 50 fps) from Photos in Talk to Camera on TestFlight. Kria answered
"1 file couldn't be read and won't be sent", twice, with no reason and no Retry.
Nothing reached the server.

What was established afterwards, on the same phone and build:

| Check | Result |
| --- | --- |
| Kria's proxy transcode and contract checks on the exact file (macOS copy of the app's code) | pass |
| Same file through Upload → Files | attached; the server's `original` is byte-identical (SHA-256, 390,428,893 bytes) |
| Same file through Upload → Photos with more than 2 GB free | attached; byte-identical again, so iOS did not convert it |
| Free space at the time of the two failures | low (reported by the creator; about 1.6 GB of footage had just been AirDropped) |

Best-supported cause: the phone ran out of free space while the video was being
handed over. It was not reproduced by filling the phone again.

## Acceptance

1. When the phone runs out of space while a file is being added, the creator
   reads that the iPhone has no free space and that freeing space and trying
   again will work. They are offered **Retry**.
2. Retry adds the same file again without picking it again. After space was
   freed it attaches; while the phone is still full it ends in the same single
   line.
3. Any other failure shows its own reason next to the count line.

What would still be wrong:

- "couldn't be read" for a file that is fine;
- "not enough free space" for a failure that has another known reason;
- a Retry button that does nothing;
- a second failure line for the same file after a retry;
- files left behind by the failed attempt.

## Ways this can fail (written before the code)

| # | Failure mode | Guard |
| --- | --- | --- |
| F1 | The out-of-space error arrives wrapped in another error (`NSUnderlyingErrorKey`, `NSMultipleUnderlyingErrorsKey`), so it is missed. | `testOutOfSpaceIsFoundInsideWrappedErrors` |
| F2 | It arrives in a domain the check does not know: Cocoa `NSFileWriteOutOfSpaceError`, POSIX `ENOSPC` / `EDQUOT`, Photos `notEnoughSpace`, AVFoundation `diskFull`, the media engine's `insufficientStorage`. | `testEveryOutOfSpaceDomainIsRecognised` |
| F3 | The system hands back an error with no space code at all, or no file and no error (the permission-free picker). | Free space is read at failure time: `testUnexplainedHandOverFailureOnANearlyFullPhoneNamesTheSpace`, `testAPickThatHandsOverNothingIsUnreadableUnlessThePhoneIsNearlyFull` |
| F4 | A failure with another reason is called out-of-space (too long, wrong type, server refusal, offline, unreadable with plenty of space). | `testOtherFailuresAreNeverCalledOutOfSpace`, `testUnexplainedFailureWithPlentyOfSpaceStaysUnreadable`, `testAKnownReasonIsNeverReplacedByTheLowSpaceLine` |
| F5 | Un-choosing a file while it fails shows a failure. | `testCancellingDuringAnOutOfSpaceFailureShowsNothing` |
| F6 | The server-busy path changes (it must stay "couldn't upload" with its own Retry). | existing `testPersistentReserve429BecomesOneRetryableUploadFailureNotUnreadable`, `testPhotosPickBusyFailureRetriesByReRunningTheSelection` |
| F7 | Retry does nothing: the failed attempt moved or deleted the file, or a Photos pick has to be fetched again. | `testOutOfSpaceInEnqueueNamesTheSpaceAndRetryAddsTheFile`, `testRetryAfterOutOfSpaceOnAPhotosPickFetchesItAgain`, `testAPhotosPickThatRunsOutOfSpaceWhileBeingPreparedRetriesByFetchingItAgain`, `testRetryAfterOutOfSpaceOnAPickWithNoIdentifierLoadsItAgain` |
| F8 | Retry while the phone is still full stacks a second line or keeps a slot against the clip limit. | `testRetryWhileStillFullKeepsOneLine` |
| F9 | The failed attempt leaves its staged copy behind and makes the phone fuller. | `testOutOfSpaceAfterTheFileWasTakenLeavesNothingBehindAndOffersNoDeadRetry` |
| F10 | The chat banner still shows the count line, hides Retry, or drops the reason of other failures. | `testUploadFailureBannerNamesAFullPhoneAndOffersRetry`, `testUploadFailureBannerShowsAFailuresOwnReason`, updated `testUploadFailureBannerCopyFollowsTheCause` |
| F11 | A Retry button is shown where nothing can re-run (the file is gone and cannot be fetched again). | The failure is only marked retryable when a re-run exists: `testOutOfSpaceAfterTheFileWasTakenLeavesNothingBehindAndOffersNoDeadRetry` |
| F12 | The provider's out-of-space error is replaced by the Photos fallback's "not found" (no library access). | `testProviderOutOfSpaceIsNotReplacedByTheFallbacksFailure` |
| F13 | A re-record that fails for space says "couldn't swap" with no way to try again. | `testRerecordOutOfSpaceKeepsTheTakeAndCanRetry` |
| F14 | The new lines are missing in German or Turkish. | `scripts/ios/localization.py check`, `scan`, `built` |

All tests are in `BackgroundUploadRetryTests`, `ChatTimelineTests` and
`LibraryAssetLoaderTests`. They force the error at the two places the app
receives it: the picker's hand-over (`select`, `enqueuePicked`) and the step
that puts the prepared file where the upload reads it (`linkIntoRecovery`).

## How a full phone is recognised

1. The error, or one it wraps, is one of the system's out-of-space codes.
2. Otherwise, the failure names no reason of its own (see
   `UploadIntakeFailure.namesItsOwnReason`) and the phone has less than 1 GB
   free (`UploadIntakeFailure.lowSpaceBytes`). The picker does not always say
   why a hand-over failed, so without this the incident above could still read
   "couldn't be read".

Rule 2 can blame space for an unexplained failure that had another cause. The
cost is a Retry that fails again with the same line.

## What the creator sees now

| Case | Chat notice | Buttons |
| --- | --- | --- |
| The phone had no room | **This iPhone is low on storage** / Free up space, then try again. | Retry, Dismiss |
| A file that really can't be read | 1 file couldn't be read and won't be sent (unchanged) | Dismiss |
| A file that was read and then refused (too long, wrong type, server refusal) | **1 file won't be sent** / the file's own reason | Dismiss |
| The upload failed on the way | 1 file couldn't upload (unchanged) | Retry, Dismiss |

In the Add media sheet the failed file's row reads "<file name>: This iPhone
is low on storage. Free up space, then try again." and has its own Retry.

![The chat notice for a full iPhone](kri-1840-full-phone-notice.png)

Simulator, iPhone Air, English, from
`CreationUITests/testAFullPhoneNamesTheStorageAndOffersRetry`. German and
Turkish reuse the wording of the existing "low on storage" line.

## Results (2026-12-17, local, simulator)

| Check | Result |
| --- | --- |
| `BackgroundUploadRetryTests`, `ChatTimelineTests`, `LibraryAssetLoaderTests` | 139 of 139 passed |
| `CreationUITests/testAFullPhoneNamesTheStorageAndOffersRetry` (new) | passed |
| `CreationUITests/testFailedUploadWithRecordDoesNotBlockSendAndOffersRetry`, `CreationUITests/testUnreadableAttachmentDoesNotBlockSend`, `AttachmentFlowUITests/testMontageKeepsTheNoticeForAnUnreadableFileWithoutAnUploadRow` (unchanged copy) | passed |
| Red control: the same unit tests with the full-phone check switched off | 10 of the new tests fail (38 assertions), nothing else does; restored afterwards |
| `scripts/ios/localization.py check`, `scan`, `built` | OK |

## Not covered

- The phone was not filled up to watch the real failure. The tests force the
  error where the app receives it.
- No free-space check before a file is added, and no change to how many
  temporary copies a Photos pick makes (options B and C, not chosen).
- The chat layout shift seen after the second failed pick.
- Slide posts show the new line on the failed tile but have no Retry there;
  the file is picked again.

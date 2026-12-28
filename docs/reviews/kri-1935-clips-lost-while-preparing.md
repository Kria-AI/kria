# KRI-1935: clips chosen as the connection drops are lost, and an added clip still counts as failed

## Report

Found on 2026-12-27 on a physical iPhone 14, TestFlight 2277, during the phone check of KRI-1924.

1. Four clips picked online, airplane mode about two seconds later, while they were still "Preparing". They left the
   strip one by one, and the notice said "3 files won't be sent. The Internet connection appears to be offline." with
   Dismiss only. Clips picked while already offline end the same way. The creator has to pick them again.
2. "6 files couldn't upload" with 5 unfinished tiles, and "Upload failed / Retry" in Add media for a clip the server had
   had for some time.
3. Two batches with failed clips and a reply between them, closed and reopened: too short a moment to do by hand.

## Acceptance

- A clip that cannot reach the server while it is being prepared stays in its place with Retry. Retry attaches it once,
  also after Kria was closed and opened again.
- A failed clip that the chat reads as added is not listed as failed any more, in the chat or in Add media, and it is not
  sent again.
- What a server refusal, a full iPhone and an unreadable file do today does not change.
- Still wrong: "won't be sent" for a missing connection; a tile that is gone; a clip attached twice; the notice and the
  tiles counting different numbers.

## Root cause

1. Not by design. `BackgroundUploadCoordinator.enqueue` asks the server for a place once the file is prepared. When that
   failed it gave Retry to a busy server and a full iPhone only. No connection fell in with unreadable files: Dismiss only,
   the prepared file deleted, the tick in the picker taken away. No document, test or commit chose that, and the same class
   already keeps the file when a clip is resumed after a relaunch without a connection.
2. The chat hides the tile of a failed upload once it reads that the clip was added. The upload itself stayed failed, so
   the notice and Add media kept counting it.
3. The place of failed clips after a relaunch (KRI-1924) holds for two batches as well.

## Fix

- A Photos or Files pick that is ready but cannot reach the server is kept as a failed upload, the same as one that
  failed on the way: its tile, its tick, Retry, and it goes on by itself when Kria is opened again with a connection.
  Retry uses the same upload ID, so the server sees one upload. The original is linked to the clip once it has a media ID.
- A clip resumed after a relaunch without a connection ends there too, instead of "Preparing" with no Retry.
- A failed upload that the chat reads as added is finished as the lost answer would have done. Nothing is sent. The same
  for a montage photo that the plan item lists.

## Failure modes (rows written before the fix)

UI tests: P = `testClipsThatLoseTheConnectionWhilePreparingStayWithRetry`, L = `testAClipTheServerAddedIsNotListedAsFailedWhenItsAnswerWasLost`,
B = `testFailedUploadsOfTwoBatchesStayInTheirOwnStripAfterReopening`. Unit tests, in `BackgroundUploadRetryTests`:
U1 = `testAPickThatCannotReachTheServerIsKeptThroughARelaunchAndRetryAttachesItOnce`, U2 = `testAPickTakenOutBeforeItWasReservedLeavesNoFiles`,
U3 = `testACallerThatKeepsItsOwnFileIsStillToldNo`, U4 = `testAClipResumedWithoutAConnectionOffersRetryInsteadOfPreparingForever`,
U5 = `testOnlyAFailedClipTheChatReadsAsAddedIsSettledAndNothingIsSent`, U6 = `testAFailedPhotoThePlanItemListsIsSettled`.

| # | Way it goes wrong | Checked by |
| --- | --- | --- |
| 1 | No connection when the upload is reserved: the clip leaves the strip and only Dismiss is offered | P, U1 |
| 2 | Retry attaches the clip twice, or in another strip | P (no message in between), U1 |
| 3 | The clip is lost when Kria is closed before Retry | P, U1 |
| 4 | Kria is opened again with a connection and the clip does not go on by itself | P |
| 5 | The clip is attached, but the phone no longer knows which original belongs to it, so a render on the phone misses it | U1 |
| 6 | A clip taken out before it was ever reserved leaves its files on the phone | U2 |
| 7 | The first reservation did reach the server and only its answer was lost: Retry makes a second one | U1: every try has the same upload ID, which the server renews |
| 8 | The date and place of the clip are forgotten before it is attached | U1 |
| 9 | A server refusal gets a Retry that cannot help | `testNonBusyReserveFailureStaysUnreadableAndIsNotRetried`, unchanged |
| 10 | A camera take, voiceover, song, overlay picture or editor source, whose own screen keeps the file and offers its own way back, is now kept twice | U3; by reading: only the Photos and Files picks ask for it |
| 11 | A clip that was still being prepared when Kria was closed, resumed without a connection, says "Preparing" with no Retry and holds up Send | U4 |
| 12 | A clip the server added, but whose answer was lost, is counted in the notice and listed in Add media | L, U5 |
| 13 | The same when the chat read that the clip is there before the phone gave up on the answer | by reading: checked on every change of either side |
| 14 | A clip that really failed is cleared with it, or one whose attach is still running | L, U5 |
| 15 | A clip cleared that way is no longer ticked in the picker and gets added a second time | U5 |
| 16 | The same lost answer for a photo of a montage | U6 |
| 17 | Two batches: after a relaunch the failed clips of one are drawn in the other's strip, or in one strip together | B |

## Evidence

Simulator, iPhone 17 Pro, iOS 26.5, 2026-12-27. Not run on a physical iPhone.

- Without the fix P and L fail where the report says: "3 files won't be sent" with Dismiss only, and "3 files couldn't
  upload" with two failed tiles. U1, U2, U4, U5 and U6 fail with the fix switched off. U1, U2 and U3 also fail when only
  the link to the original, only the clean-up of the files, or only the opt-in of the pickers is taken out.
- The two cases are tested on their own. With only the lost-clips part of the fix, P passes and L fails; with only the
  count part, L passes and P fails.
- With the fix all of them pass.
- B covers KRI-1924, not this fix. It passed 3 of 3 runs on the app code of main (`9d688246b`), whose upload and chat files
  are the same as in TestFlight 2277 (`69ff33810`), and it passes with the fix. After the relaunch, without and with a
  connection, every failed clip is in the strip of its own batch, and Retry adds each clip once.
- Unchanged and passing: the seven KRI-1916, KRI-1924 and montage upload UI tests, and the whole unit suite (4,179 tests, 47
  skipped). One guard for a late failed answer of a photo came after that run (U6 fails without it); the 116 upload unit
  tests and all ten UI tests were run again with it.

The connection goes while preparing: without the fix, with the fix, reopened without a connection after one Retry,
reopened with a connection.

![The connection goes while preparing](kri-1935/connection-lost.jpg)

One answer lost and two real failures: without the fix, with the fix, Add media with the fix.

![One answer lost](kri-1935/answer-lost.jpg)

Two batches: before closing, reopened without a connection, reopened with one, and after Retry on one clip of each batch.

![Two batches](kri-1935/two-batches.jpg)

## Found, not changed here

- A clip that is sent again after a later message moves to the end of the chat once it is added (last picture above). The
  chat draws an added clip where the server added it. It happens without a relaunch too and was so before KRI-1924, but the
  phone check of KRI-1924 expected the clip to stay with its batch. Changing it moves uploads of a normal session as well,
  so it is a decision of its own.

## Unchanged

- A video that is only in iCloud and is picked without a connection still cannot be added: the file is not on the phone.
- Server refusals, a full iPhone, unreadable files, camera takes, voiceovers, songs, overlay pictures and editor sources.
- A photo outside a montage whose answer was lost is still listed until Retry.

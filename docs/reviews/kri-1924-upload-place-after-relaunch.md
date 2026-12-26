# KRI-1924: failed uploads move above the first message when Kria is opened again

## Report

Found on 2026-12-26 on a physical iPhone, TestFlight 2273, while checking KRI-1916. A Talk to camera chat with eight
picked clips: four attached, four stopped by airplane mode and a force-quit. After Kria is opened again the four failed
clips are in a strip of their own at the very top of the chat, above Kria's first message, and it says "0 clips". The
attached clips are lower down, "4 clips · 4 videos". The top strip is still there after the phone is back online. A clip
that is sent again counts in the top strip and jumps to the lower one once it is attached.

## Acceptance

- After Kria is closed and opened again, with or without a connection, each upload that is not attached is where it was,
  in the same strip as the clips attached next to it.
- Nothing is drawn above Kria's first message.
- Uploads started while the chat is open keep the place they have today.
- What KRI-1916 settled does not change: the count, Retry on one tile, Dismiss, no Retry for a clip that cannot be resumed.
- Still wrong: "0 clips" above the first message; the failed clips at the end of the chat, under messages that came later.

## Root cause

An upload that is not attached yet is drawn after the newest message the chat knew when the upload was first seen
(`ChatWorkspaceView.rememberUploadAnchors`). That place was only kept in the view. After a relaunch the saved uploads
are there before the transcript, saved or fetched, so the newest message was still "none yet" (`-1`). `-1` sorts before
every event, and a place was never looked at again. The same happens without a relaunch when another chat is opened and
this one is opened again, because the view starts over.

A montage photo has the same fault. Its place is saved, but it is copied from the upload's place, so a photo that was
still being prepared when Kria was closed could get `-1` saved for good.

## Fix

- The place of an upload is saved on the phone when the chat first sees it, and read back after a relaunch.
- An upload seen before the transcript, without a saved place, waits for the transcript and then joins the clips attached
  last, or goes to the end when none are attached. A `-1` is never saved.
- A montage photo takes its place from its upload only once that place is known. A `-1` saved by an older version is
  dropped at launch, so the photo gets a new place.

## Failure modes (rows written before the fix)

A = `testFailedUploadsKeepTheirPlaceWhenKriaIsClosedAndReopened`, B = `testRetryAfterReopeningKriaAttachesTheClipInTheSameStrip`,
C = `testFailedPhotoKeepsItsPlaceWhenKriaIsClosedAndReopened` (UI tests), D = `testUnusableChatPlacesAreDroppedAtLaunch` (unit test).

| # | Way it goes wrong | Checked by |
| --- | --- | --- |
| 1 | Failed clips are above the first message after a relaunch without a connection (saved transcript) | A |
| 2 | The same with a connection | A, B |
| 3 | The first relaunch saves a wrong place, so the next one shows it | A: three relaunches in a row |
| 4 | The failed clips are below messages that came after them | A: a message and a reply follow the clips |
| 5 | A clip sent again after the relaunch leaves the strip while it uploads or once it is attached | B, once attached; while it uploads by reading: its place does not change |
| 6 | The place is lost when another chat was open in between | A, last step |
| 7 | An upload the chat sees before its transcript stays at the top, or that place is saved | A, relaunch without saved places |
| 8 | An upload saved by an older version, without a place, stays at the top or is not drawn | A, relaunch without saved places |
| 9 | A montage photo that is not registered yet moves to the top; a `-1` saved by an older version keeps it there | C; D for the saved `-1` |
| 10 | The place of an upload started while the chat is open changes | the three KRI-1916 UI tests and the mixed montage test, unchanged |
| 11 | Two picks made in one batch, or before and after the relaunch, change order | by reading: the order number is saved with the place |
| 12 | Saved places of uploads that are gone pile up | D: dropped at launch |

## Evidence

Simulator, iPhone 17 Pro, iOS 26.5, 2026-12-26. Not run on a physical iPhone.

- With the fix switched off, A, B, C and D fail. A fails at all four steps with "0 clips" above "What are we making?".
- With the fix, A, B, C and D pass.
- Unchanged and passing: `testRetryOnOneFailedTileResumesOnlyThatUpload`,
  `testANewBatchKeepsRetryOnlyForFailedClipsThatCanBeResumed`, `testTalkingBatchRetryKeepsThreeSuccessfulClipsAndAddsFiveMore`,
  `testMixedMontageFootageConfirmsOnceAndKeepsSuccessfulPicksInOrder`, and 230 unit tests for uploads, the chat and its timeline.

Reopened with a connection: before closing, without the fix, with the fix.

![Reopened with a connection](kri-1924/online.jpg)

Reopened without a connection: without the fix, with the fix.

![Reopened without a connection](kri-1924/offline.jpg)

## Unchanged

- A strip that holds only failed clips still says "0 clips" (KRI-1916); it is just no longer drawn above the first message.
- Without a connection the chat shows the format card in place of Kria's first message, and does not count a montage photo
  that is already added, because both come from the server.

# KRI-1941: a clip that is sent again leaves its batch and moves to the end of the chat

## Report

Found on 2026-12-27 with the two-batch simulator test of KRI-1935. A failed clip stays in the strip of its own batch. If a
message came after that batch and the clip is then sent again, it jumps to the end of the chat once it is added.

Decision (Yasin, 2026-12-27, as Tadic recommended): it stays with its batch. The order of the footage does not change.

## Acceptance

- A failed clip that is sent again, by Retry or by itself after a relaunch, stays in the strip of its batch once it is added,
  also after Kria is closed and opened again. So does a clip that was not done when Kria was closed.
- A clip that never failed stays where it is drawn today.
- The order of the footage on the server is untouched.
- Still wrong: the clip at the end of the chat; two rows for one clip; a clip of a normal session that moves.

## Root cause

An upload that is not added yet is drawn at the place the phone saved when it was chosen (KRI-1924). Once it is added,
`ChatTimeline.build` draws it at the sequence of its `media_added` event, so after every message that came in between, and the
saved place is dropped.

## Fix

- When a clip is sent again, the phone keeps the place it already had for it, for good. That is a clip that failed (Retry in
  the chat, in the notice or in Add media, or by itself when Kria is opened again), and one that was still uploading or
  being prepared when Kria was closed.
- Once such a clip is added, the chat draws it at that place instead of at the server's. Only the drawing changes: the rows
  keep the server's order for everything that reads them, and nothing is sent to the server.
- Every other clip is drawn as before.

## Failure modes (rows written before the fix)

UI test: B = `testFailedUploadsOfTwoBatchesStayInTheirOwnStripAfterReopening`. Unit tests: T1 =
`testAClipSentAgainKeepsItsPlaceInTheChatForGood`, T2 = `testAClipThatNeverFailedKeepsNoPlace` (`BackgroundUploadRetryTests`), T3 =
`testAnAddedClipThatWasSentAgainStaysWithItsBatch` (`ChatTimelineTests`).

| # | Way it goes wrong | Checked by |
| --- | --- | --- |
| 1 | After Retry the clip is at the end of the chat, or in a strip of its own | B, T3 |
| 2 | It lands in the other batch's strip | B |
| 3 | It stays while Kria is open and jumps to the end after a relaunch | B, T1 |
| 4 | A clip that goes on by itself after a relaunch jumps, whether it failed before or was still uploading or being prepared; only the Retry button keeps the place | T1 |
| 4b | Added while reviewing the fix: iOS finished the upload itself while Kria was closed, so nothing is sent again, and the clip jumps | T1 |
| 5 | The clip is drawn twice: its old tile and the added one, also inside its own strip | B: every tile is listed, before and after Retry and after each reopening |
| 5b | Added in review: it stays in its strip but trades places with a clip next to it | B: the same list, in order |
| 6 | A clip of a normal session, added after a later message, moves up; also when a chat is opened while it is on its way | T2, T3 |
| 7 | The order of the footage, or the order in which questions are read, changes with the drawn place | T3: the server order of the rows is the same; B: the server's list of the footage only gets the two clips at its end, in the order they were sent, also after a reopening with a connection |
| 8 | A montage video leaves the picked order of its strip | the mixed montage UI test, unchanged |
| 9 | Places of uploads that ended pile up on the phone | T2: only clips that were sent again keep one |
| 10 | The chat keeps showing the old place because its rows are only rebuilt when the events change | by reading: the number of saved places is part of what triggers a rebuild |

## Evidence

Simulator, iPhone 17 Pro, iOS 26.5, 2026-12-27, against the app's stand-in server. Not run on a physical iPhone.

- Without the fix B fails where the report says: after Retry on a clip of the second batch, a third strip with that clip is
  at the end of the chat. With the fix B passes: both clips stay in their own strip after Retry, and after Kria is opened
  again without and with a connection.
- With the fix switched off T1 fails in all five ways (Retry; a failed clip by itself; one that was uploading, also when iOS
  finished it in the meantime; one that was being prepared), and so does T3. Without the part for clips that never failed, T1
  fails for the last three. When every clip keeps its place, T2 fails.
- With the fix: the whole unit suite (4,182 tests, 47 skipped), and the nine KRI-1916, KRI-1924, KRI-1935 and montage upload
  UI tests next to B.

Asked for in review, 2026-12-29, on main at `e308b2388` (with #2952, #2918 and #2917), same simulator:

- B now lists every tile and the server's own footage. Each of the eight clips has one tile, in the same spot before Retry,
  after it and after each reopening. The server's list keeps its order and gets the two clips at its end, the one of the
  second batch first, because that one was sent first; so it differs from the order in the chat.
- Control: with the clip drawn one place earlier inside its own strip, and a server that puts it first in its list, the older
  checks of B pass and both new ones fail.
- B, four upload UI tests next to it and the 139 unit tests of the uploads and the chat rows pass.

Before Retry, after Retry on a clip of the second batch without the fix, after Retry on one clip of each batch with the fix,
and the same after Kria was closed and opened again.

![A clip sent again](kri-1941/two-batches.jpg)

## Limits

- The place is only known on the phone that sent the clip. Another device or a new install draws it where the server added it.
- Clips that were sent again with an older version stay where they are.
- A failed clip that the server had added after all is not sent again (KRI-1935). It is drawn where the server added it.
- A Photos pick that a busy server refused has no tile in the chat, only a line in the notice. Its Retry picks the photo or
  video again, so it is placed like a new pick.
- The saved places are never cleared, also not when a project or the account is deleted. One is an id and two numbers. Clearing
  them without losing one that is still needed is KRI-1959.

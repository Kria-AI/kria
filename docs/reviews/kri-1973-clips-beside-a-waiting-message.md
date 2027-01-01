# KRI-1973: after a relaunch, clips on both sides of a waiting message become one strip

## Report

Phone check of #2962 (KRI-1941) on 2026-12-30, TestFlight 2294, iPhone 14, a new Montage chat. Four clips fail in airplane
mode, a message is written, two more clips are added, the connection comes back and every clip is sent again. Before Kria is
closed: four clips above the message and two below it. After it is opened again: the message first, then one strip of six.

## Acceptance

- After Kria is closed and opened again, four clips are above the message and two below it, each once: while the message
  still waits, when it goes, and after that.
- The order of the footage on the server does not change.
- Still wrong: six clips in one strip, above or below the message; a clip or the message drawn or sent twice.

## Root cause

KRI-1941 kept the places of the clips. The place of the message between them was not kept.

1. A message that waits is saved with the newest event it was written after, but not with its number among the rows that
   have that same event before them (`localOrder`). A relaunch gave it a new number. The clips were added by then, so
   nothing had raised the counter: the message got 1 and was drawn above all six.
2. Found while fixing the first. Once such a message is sent, the server lists it after the six clips that were added in the
   meantime. After the next relaunch all six were drawn above it.

## Fix

- The saved message keeps its number, and gets the same one back after a relaunch.
- A clip or montage photo that is chosen while a message waits remembers that message. When the message is drawn further
  down than the clip's own place, the clip is drawn right under it.

Only the drawing changes. Nothing new is sent to the server, and the rows keep the server's order for everything that reads
them. A message or a clip that was saved by an older version is drawn as before.

## Failure modes

UI test W = `CreationUITests.testClipsSentAgainStayOnTheirSideOfAMessageThatStillWaitsAfterReopening`. Unit tests in
`ChatTimelineTests`: T1 = `testClipsChosenAfterAWaitingMessageStayBelowItOnceTheServerHasIt`, T2 =
`testClipsBelowAMessageKeepTheirBatchesAndStayAboveTheReply`.

| # | Way it goes wrong | Checked by |
| --- | --- | --- |
| 1 | The waiting message comes back above both batches | W |
| 2 | Once it is sent, the later clips are above it: at once, or after the next relaunch | W, T1 |
| 3 | A later clip that is still failed, or a montage photo, does not follow the message | T1 |
| 4 | The creator takes the message back and the clips lose their place | T1 |
| 5 | A clip or the message is drawn twice, or the server gets a clip twice | W: every tile and the server's footage are listed |
| 6 | The server's order of the footage takes over the order of the chat | W: the later batch is sent again first, so the two orders differ |
| 7 | Found in review: the phone counts from the start after a relaunch, so clips of two batches with the same number mix under the message | T2 |
| 8 | Found in review: a message that waited behind a running turn joins just above the reply, and the clips land below that reply | T2 |
| 9 | Found in review: an upload of an earlier launch, or a photo added from the saved library, is tied to a message that was written after it | by reading: neither remembers a message |

## Evidence

iPhone 14 simulator, iOS 26.5, on 2026-12-30.

- **Without the fix**, W fails as reported. Before Kria is closed: four clips, the message, two clips. Opened again while the
  message waits: the message, then "6 clips". Opened again after the message went: "6 clips", then the message. This ran on
  main at `032ee3a97`, before the review fixes (rows 7 to 9).
- **With the fix**, on this branch with main at `f3d6de856`: W passes on a new simulator, with the same tiles in the same
  order in all five reopenings and the server's footage list unchanged in the three that have a connection.
- Six creation UI tests next to it and the mixed montage test of `AttachmentFlowUITests` pass (7 tests), and so do the 252
  unit tests of the chat rows, the uploads and the sending, T1 and T2 among them.
- One earlier run of W on this code failed before it reached the message: the simulator's gallery still had two pictures that
  the mixed montage test had put there, and W picked those instead of two of its videos. W needs a gallery without them.
- With parts of the fix switched off in `ChatTimeline`, one at a time: without following the message T1 and T2 fail; without
  the order of the batches under it T1 and T2 fail; without the place of a message that joins a running turn T2 fails.
- **Order in the video** (asked for in review): `test_the_phone_exports_each_clip_once_in_the_planned_order` in
  `tests/tasks/test_unified_montage_dispatch.py` runs the server's planner on six clips with no order asked, and reads the
  recipe the iPhone exports from. Each clip is in it once, back to back: in the order of the footage list, or in filming
  order when the clips say when they were filmed. So the video can differ from the chat, with or without this change. It
  fails when the planner turns the list round. The chat's order is not an input of that planner.
- The whole unit suite was not run locally; PR CI runs it. PR CI does not run W.

![Before and after](kri-1973/reopened.jpg)

## Limits

- Not run on a physical iPhone. The phone check is the four steps of the report, on TestFlight after the release.
- In W the message waits because its own connection is lost, so that it cannot go before the relaunch. In the report it waited
  for its footage. Both are saved and restored by the same code.
- No finished video was made or watched. The order is checked in two halves that meet at the server's footage list: W reads
  that list before and after the message goes, and the test of the recipe starts from such a list.
- That the message in the report was not sent after Retry is KRI-1974.
- The places are only known on the phone that sent the clips (KRI-1941). They are never cleared (KRI-1959).

# Two generated-scene UI tests that failed on the nightly (KRI-1910)

Both failures were bugs in the app. The second one was first read as the test
looking too early; the CI run of that first fix showed there was more to it.

## 1. The held left-edge trim: an app bug

`NativeSceneTrimUITests.testALeftEdgeDraggedBeforeHerVisualsLoadTrimsTheSceneAndSurvivesSaveAndReopen`,
line 271, "the held drag landed".

| Night (main) | Result |
|---|---|
| Dec 19, Dec 22 (`ef6b02254`) | passed |
| Dec 23 (`5a4553e4f`) | failed; the shard ran out of time in the second try |
| Dec 24 (`7e441d6bd`, run 51461479325, shard 1/5) | failed 3 of 3 |

**Cause.** #2867 (KRI-1889, `2e435146d`) landed between Dec 22 and Dec 23. An
ask for her Visuals made while a read is out is no longer dropped: one more read
follows, and `visualLibraryLoading` stays true until the last one. An edge drag
that waits to learn whether its card is a scene was resolved only then. Selecting
the scene opens the Visuals panel, which asks again, so the drag waited for a
second answer although the first one already named the scene. The test lets one
answer through, so the drag never landed.

**What a creator saw.** On a slow connection "Checking this visual…" stayed for a
second round trip after the answer was there. If the second read failed and her
Visuals did not list the card's file, the drag was dropped with "Couldn’t check
this visual".

**Fix** (`NativeEditorSession`). Each finished read settles the cards it was asked
about, and a waiting edge lands on the first answer that settles its card. An
answer that does not settle it (the card was placed after that read left) leaves
the drag waiting for the read that follows.

**Failure modes, written before the fix**

1. The first answer names the scene, another read follows, and the drag goes on
   waiting.
2. The follow-up fails, and a drag the first answer settled is dropped.
3. The drag lands twice, or as two Undo steps.
4. The first answer does not settle the card, and the drag is dropped instead of
   waiting for the next one.

5. Something else changes the edit while the drag waits, and the answer writes the
   edit as it was when the drag began, trimmed, over that change.
6. Another item is opened while the drag waits, and the answer writes the first
   item's edit into it.

1 to 3: `NativeEditorSessionTests.testAWaitingEdgeLandsOnTheFirstAnswerThoughAnotherReadFollows`.
4: `testAWaitingEdgeTheFirstAnswerDoesNotSettleLandsOnTheNextOne`.
5: `testAWaitingEdgeIsDroppedWhenAnotherEditFollowsIt`,
`testAWaitingEdgeStillUnderTheFingerIsDroppedWhenAnotherEditLands`,
`testAWaitingEdgeLiftedAfterAnotherEditIsDropped`.
6: `testAWaitingEdgeNeverReachesAnotherItem`,
`testAWaitingEdgeStillUnderTheFingerNeverReachesAnotherItem`.

**5 and 6 came from Tadic's review.** A drag that had ended was already compared with
the edit on screen, but only from the moment the finger lifted. One still under the
finger was not compared at all, and Undo is not blocked while a finger holds an edge.
That gap is older than this change (KRI-1790). A waiting drag is now compared with
the edit it began on, and dropped if that is no longer the edit on screen.

The UI test is unchanged; the Dec 24 nightly is its red run.

## 2. The opening scene that looked like the take: the preview said "done" too early

`NativeSceneSegmentUITests.testScenesPreviewAsTheirOwnPartsCannotBeDraggedAndUndoClosesTheirGaps`,
"the opening scene is not her take" (line 98 on main, 109 on this branch).

**What was seen**

| Run | Measured | Limit |
|---|---|---|
| Nightlies: two tries on Dec 22, one on Dec 23, two on Dec 24 | 1.7135416666666667 every time | more than 15 |
| This branch at `4e7308181` (run 51549972734, attempt 2), first try | 1.557, with the preview's value saying `previewUpToDate:true` | more than 15 |
| Same run, second try | passed | |

**First reading, incomplete.** Both scenes are on the timeline as soon as they are
staged, while the preview is still being rebuilt, and the test took its picture
without waiting for the preview. That is true, and the test now waits. But on this
branch it waited, the app said the preview showed the edit, and the picture was
still her take.

**Cause.** An edit the preview cannot take in place builds a new video and hands its
player to the `AVPlayerLayer` that was showing the old one. The app took the layer's
`isReadyForDisplay` as "a frame of the new video is on screen". Right after the swap
that flag can still be true for the old video, so the edit was called shown, and a
kept picture labelled "Updating preview" was removed, before the new video had drawn
anything. `docs/reviews/editor-ai-halo-integration.md` had listed this as an open
proof concern.

The code path and the measurements fit this. No recording of the failed try was opened.
The stale flag itself was seen in a small macOS program that swaps a red video for a
blue one on one `AVPlayerLayer`: right after the swap `isReadyForDisplay` was still true
in all 348 tries. It then went false, and true again for the new video.

**What a creator saw.** For a moment after such an edit, the picture from before it
with nothing saying so.

**Fix** (`NativeEditorSession`). In-place edits already waited for a frame of their
own as well as the layer's report. A swapped-in video now does the same:

- Paused: the still the editor draws from the new video. It is laid over the player,
  so that image is what the creator sees.
- Dragging: the first frame a drag draws from the new video.
- Playing: a frame the new video's own compositor drew
  (`LivePreviewComposition.observeNextPlaybackFrame`, which now also works before the
  first in-place update) and a ready report from a layer that had nothing to show when it
  got this video, then 50 ms.

Every video now gets an `AVPlayerLayer` of its own (`NativeEditorPlayerLayerView`), so a
ready report can only be about that video. The video before stays under it until the new
one has drawn, 1.5 s at most, so the canvas does not flash black. The session does not
take that on trust: a swap refuses a report from a layer that was already ready when it
got the video, whatever the compositor drew and however long it waits.

The layer's report alone is refused and stays on offer. The first video of a canvas is
unchanged: its layer never showed another one.

Two limits, on purpose:

- A kept picture is still dropped 1.5 s after the new video is ready to play even if
  no frame was reported (KRI-1230). Then, and when its frame cannot be drawn or
  observed, the edit is not called shown: `previewShowsCurrentEdit` stays false until a frame comes.
- While playing, nothing can prove which frame is on the glass: Apple's
  `AVPlayerLayer.displayedPixelBuffer` only answers for a paused player. The 50 ms is a
  measured margin, not a proof (next section).

**While playing: what was measured**

Review asked two things: whether the compositor's receipt is enough (it is not), and what
happens when the old layer never says "not ready" (the first answer to that, taking the
stale report back when the flag drops, depended on seeing the drop, so it is gone).
The macOS program swapped the two videos in six setups: a compositor that needs 0, 30 or
60 ms per frame, with the new player preloaded or not. It then froze the new player at a
chosen moment and asked the layer what it displayed.

| | One layer for both videos | A new layer per video |
|---|---|---|
| Ready flag already true when the layer gets the new video | 36 of 36 | 0 of 114 |
| New picture displayed as soon as the flag is true for the new video | 3 of 36 | 9 of 48 |
| New picture displayed 50 ms after the receipt, flag true | | 48 of 48 |
| Control: new picture displayed after a second of playback | | 18 of 18 |

The other answers were "nothing displayed", never the old picture. The flag came 1 to 2 ms
after the receipt either way, so a layer of its own costs no time. An earlier round on one
shared layer found the new picture 17, 34 and 50 ms after the receipt in 150 of 150 tries;
it left out one setup whose control failed. With a new layer all six controls work.

The layer view itself and its test were also run on macOS (Mac Catalyst): 3 of 3 runs pass,
and with one shared layer put back 3 of 3 fail on the flag that is already true.

None of this was measured on an iPhone.
`NativeSceneSegmentUITests.testScenesStagedWhilePlayingAreOnTheScreenOnceThePreviewSaysSo`
checks the real screen on the simulator: the scenes are staged while the take plays, and
three screenshots taken after the preview says it shows the edit must be the scene. It
would catch an old picture that stays, as in the failed CI try. It cannot catch one that
is gone within a few refreshes, because a screenshot takes longer than that.

**Failure modes, written before the fix**

1. The old video's ready report arrives after the swap: the kept picture is retired,
   or the edit is called shown, before the new video drew anything. With a kept
   picture, without one, and playing.
2. A picture of the old video still being drawn at the swap vouches for the new one.
3. The new video's frame is there and nobody notices: the layer reported before it,
   never reports, or the item is ready to play only after its still.
4. The still cannot be drawn: a working preview turns into a failed one, or the wait
   never ends.
5. A drag starts before the still lands and cancels it: the kept picture covers the
   whole drag.
6. A pause comes before the first played frame: nothing is left to vouch for the new
   video.
7. The first video of a canvas starts to wait for more than its layer.
8. While playing, a frame the compositor drew counts before it is on the layer.
9. The old video's ready report is never taken back, and a frame of the new video and
   some time make it count.
10. The new layer comes in black, or the old one stays for good.

8 to 10 were added after review, each before its fix.

All in `NativeEditorPreviewWorkSessionTests`:

| Mode | Test |
|---|---|
| 1, 2 (negative control) | `testTheOldVideosReadyReportAfterASwapNeverRetiresTheOldPicture` |
| 1, no kept picture (how the UI test gets there) | `testTheOldVideosReadyReportAfterASwapIsNotTheEditsPictureWithoutAKeptOneEither` |
| 1, 3 playing | `testAPlayingSwapWaitsForAFrameTheNewVideoPlayed` |
| 3, 6 | `testTheNewVideosStillIsEnoughHoweverLateItsItemOrItsLayerIs` |
| 3, still before the canvas, and after it | `testAStillThatLandsBeforeTheCanvasPresentsIsNotLost`, `testAStillThatLandsAfterTheCanvasPresentsCompletesTheHandOffItself` |
| 4 | `testAStillThatCannotBeDrawnEndsTheWaitWithoutFailingTheNewPreview` |
| 5 | `testADragBeforeTheStillLandsShowsTheNewVideoAtOnce` |
| 7 | `testReadyCompositionStillWaitsForTheOwnedSurfaceAdmissionCallback` (unchanged) |
| 8, 9 (negative control) | `testAnOldReadyReportThatIsNeverTakenBackCountsForNothing`, and the UI test above |
| 9, 10 on real layers | `NativeEditorPlayerLayerTests.testEveryVideoReportsFromALayerThatNeverShowedAnotherOne` |
| An in-place edit keeps its player and its layer | the same layer test (same layer on a new ticket), and `NativeEditorPlaybackAdmissionUITests` (same player and item while playing) |

`NativeEditorPlaybackFrameReceiptTests.testAFreshCompositionsFramesCountOnlyUntilItsFirstUpdate`
covers the engine half.

**In the UI test**, the preview's value has `previewUpToDate`, true only while the
frame on screen was accepted for the current edit, and the test waits for it before its
first and last pictures. The colour limits are unchanged.

**Tests that had to change.** Existing tests reported "ready" once for a preview
that had replaced another video and expected it to be accepted on the spot, which was
the bug. They now offer the report until it is accepted, as the canvas does
(`testRetainedHandoffThatMissesItsPrerollFallsBackToThePlainSwapAndStaysPlayable`,
`testRejectedFrameReportIsNotConsumedAndTheMatchingReportStillAdmits`, the disk-first
open helper and the retained-converge test in `NativeEditorSessionTests`, and the
staged-edit hand-off in `ChatDraftStagingTests`).

`testDiskFirstReopenSendsNoRequestBeforeItsFirstFrame` failed once more in run 51588565308
(the only failure in 4,116 unit tests), because its helper kept reporting one player and one
ticket. The preview's still had been accepted without a report. That started the open's
re-read of the server, as it should: the test's next check, that the re-read was sent,
passed although its fallback timer was 20 s away. The re-read replaced the preview, so the
kept player and ticket could never count again. The canvas always reports the current
ones, and now the helper does too. The test also holds the still back now: a ready layer
without the picture must not count and must send nothing, and only then is the still drawn.

Run 51599806594, attempt 4 (head `2efdd8d6e`), was the first to run the two tests for a still
around the canvas (`testAStillThatLandsBeforeTheCanvasPresentsIsNotLost`,
`testAStillThatLandsAfterTheCanvasPresentsCompletesTheHandOffItself`). They were the only
failures in 4,121 unit tests, both in the shared set-up: it built the same live preview twice
and expected a second player. Without a retained picture that is an in-place update, which
keeps the player, so no swap took place and neither test reached its case. The set-up now
lets the live preview replace the finished video, which always installs a new player. The
assertions and the app are unchanged.

**Not changed here, older than this PR (KRI-1680):** that re-read replaces the preview even
when the server has nothing newer. The loaded document carries revision number 0 and the
re-read one none, so they compare as different and the preview is built again.
`testRetainedPreviewRetiresWithinTheBoundWhenNoFrameReportArrives` now also withholds
the still, because the still is a frame report.

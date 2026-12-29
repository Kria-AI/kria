# Two generated-scene UI tests that failed on the nightly (KRI-1910)

The first failure was a bug in the app. The second was the test looking too early. While
looking for its cause a second app defect turned up (section 3), which is fixed here too.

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

## 2. The opening scene that looked like the take: the picture was taken too early

`NativeSceneSegmentUITests.testScenesPreviewAsTheirOwnPartsCannotBeDraggedAndUndoClosesTheirGaps`,
"the opening scene is not her take" (line 98 on main, 109 on `00c3a5360`).

**What was seen**

| Run | Measured | Limit |
|---|---|---|
| Nightlies: two tries on Dec 22, one on Dec 23, two on Dec 24 | 1.7135416666666667 every time | more than 15 |
| This branch at `4e7308181` (run 51549972734, attempt 2), first try | 1.557, with the preview's value saying `previewUpToDate:true` | more than 15 |
| Same run, second try | passed | |
| This branch at `00c3a5360`, with the app fix of section 3 (run 51732060190), three runs | 1.7135416666666667, passed, 1.557 | more than 15 |

**Two earlier readings were wrong.** First: the test photographs the scene before the
preview has rebuilt. It now waits for that, and still failed. Then: the app says "done"
before the new video is on screen. That defect is real (section 3), but with it fixed the
test failed at the same rate and with the same two values.

**Cause.** The test compares two pictures: the opening scene at second 0, and her take after
a drag to second 2.25. Measured on the clip files with the test's own 8x8 cells, a frame of
the scene and a frame of the take always differ by at least 27, and two frames of the scene
by at most 1.5, close to the 1.6 and 1.7 measured. So both pictures showed the same clip, and
with the preview up to date at second 0 that clip is the scene. After a drag the clock is at the
new second at once, but the picture for it is drawn after the finger lifts, and until then the
preview keeps an earlier one. The test took its picture right after the drag.
`NativeEditorInspectorUITests` had met the same race and waits for `stillFrameReady`, which
the preview's value reports once the picture for the playhead's second is there.

This follows from the numbers and the code. The screenshots of a failed run were not opened.

**Fix, in the test.** Every drag along the timeline, and every paused picture, now waits for the
picture of its own request. The app numbers each position asked for and remembers which one the
exact picture on screen was drawn for, and for which edit. The preview's value reports
`seekFrameShown` when that is the last position asked for and the edit as it is now
(`previewShowsLastSeek`, read by the tests only). That is stricter than `stillFrameReady`, which
accepts any picture within 0.05 s of the playhead (Tadic's review). The
colour limits are unchanged. If the opening picture were the take after all, the test's last
check (second 0 after both Undos is not the opening picture) would fail, because it would
compare the take with itself. The test also logs the three differences it measured.

## 3. The preview said "done" too early

Found while looking for the cause of section 2. It is a defect of its own and did not make
that test fail.

**Cause.** An edit the preview cannot take in place builds a new video and hands its
player to the `AVPlayerLayer` that was showing the old one. The app took the layer's
`isReadyForDisplay` as "a frame of the new video is on screen". Right after the swap
that flag can still be true for the old video, so the edit was called shown, and a
kept picture labelled "Updating preview" was removed, before the new video had drawn
anything. `docs/reviews/editor-ai-halo-integration.md` had listed this as an open
proof concern.

The stale flag was seen in a small macOS program that swaps a red video for a
blue one on one `AVPlayerLayer`: right after the swap `isReadyForDisplay` was still true
in all 348 tries. It then went false, and true again for the new video. The effect in the
app follows from the code; it was not recorded on a screen.

**What a creator could see.** For a moment after such an edit, the picture from before it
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
one has drawn, 1.5 s at most, so the canvas does not flash black (in the app it still did:
the session emptied the old player at the swap, see `kri-1927-black-preview.md`). The session does not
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
checks the real screen on the simulator: a long scene plays, a second one replaces it, and
three pictures taken after the preview says it shows the edit must be the second one, each at a
later second than the one before. They are compared with a picture drawn for a drag made once
the video is paused. It would catch an old picture that stays. It cannot catch one that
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

**In the UI tests**, the preview's value has `previewUpToDate`, true only while the
frame on screen was accepted for the current edit. The playing test takes its pictures only
after it says so; paused pictures wait for `seekFrameShown` (section 2), which includes it.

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

## 4. The targeted run of the scene UI tests

The PR's own CI runs only the smoke UI tests for this change, so the scene tests first ran in
full in run 51732060190: a probe branch with only its own workflow and script on top of
`00c3a5360`, three runs per test, no retries.

| Test | Passed |
|---|---|
| `testALeftEdgeDraggedBeforeHerVisualsLoadTrimsTheSceneAndSurvivesSaveAndReopen` (section 1) | 3 of 3 |
| `testASceneTrimsLikeAClipInsideItsOwnFramesAndOneDragIsOneUndo` | 2 of 3 |
| `testScenesPreviewAsTheirOwnPartsCannotBeDraggedAndUndoClosesTheirGaps` (section 2) | 1 of 3 |
| `testScenesStagedWhilePlayingAreOnTheScreenOnceThePreviewSaysSo` (new here) | 0 of 3 |

- **Scene trim:** the "Start of the scene" hint stays 2 s after the finger lifts. In the failed
  run XCTest looked for it only after the app had gone idle, and got its answer 2.2 s later: no
  hint. The test now asks the app to keep it for 10 s (`UI_TEST_SCENE_HINT_S`, debug builds
  only). Creators still see it for 2 s, and the next drag still clears it.
- **Playing test, three different failures, on a Mac where one look at the playing app took up
  to 4 s:** the way back to second 0 was one drag, which stops at the edge of the screen (1.6 s
  left); the player was no longer playing when the test checked; the 18 s scene was over before
  the video was paused (25.5 s).
- **The second of those is not settled.** The video before was the take with its end card, about
  6 s, and the new one took at least 5 s to build, so the old one had most likely ended. The
  other reading is that playback did not carry on after the swap, which would be an app defect.
  The new test can tell the two apart. The app records the playhead, the length, whether the video
  had ended and what the player was doing right before and right after the swap
  (`previewSwapTrace`, debug builds only), and the test logs it. It fails with "nothing to carry
  on with" if the app did not mean to play on, where `ended` says why, and with "plays on" if it
  did and the clock stands still. No run is retried.
- **More time, so the test itself is not the cause:** each of the two scenes now plays twice in a
  row, so the video before lasts over 30 s and the new scene 36 s. One look at the playing app
  took about 4 s in that run, and the test needs three.

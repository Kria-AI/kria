# Two generated-scene UI tests that failed on the nightly (KRI-1910)

The two tests had different causes: one was a bug in the app, the other was the
test looking too early.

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

## 2. The opening scene that looked like the take: the test looked too early

`NativeSceneSegmentUITests.testScenesPreviewAsTheirOwnPartsCannotBeDraggedAndUndoClosesTheirGaps`,
line 98, "the opening scene is not her take".

**Cause.** Both scenes are on the timeline as soon as they are staged, while the
preview is still being rebuilt. Until the new frame is on screen the editor keeps
the picture from before the edit, labelled "Updating preview". The test took its
picture of the opening scene as soon as the rows existed, so it sometimes compared
her take with her take. All five failed tries (two on Dec 22, one on Dec 23, two
on Dec 24) measured the same distance, 1.7135416666666667.

This is read from the code and the logs. The failed tries' recordings were not
opened.

**Fix** (test only). The preview's UI-test value gains `previewUpToDate`, true only
while the frame on screen is one of the preview built for the current edit
(`previewShowsCurrentEdit` compares the shown frame's ticket with the current one).
"Nothing is pending" is not enough: that also becomes true when the wait for a frame
is given up. The test waits for it before its first and last pictures. It says which
edit the picture belongs to, not what is in it, and the colour limits are unchanged,
so a preview that settles without the scene still fails on them, as the five failed
tries did.

`NativeEditorPreviewWorkSessionTests.testThePreviewShowsTheCurrentEditOnlyAfterThatEditsOwnFrame`
and one more line in `testRetainedPreviewRetiresWithinTheBoundWhenNoFrameReportArrives`
cover the ways it could say yes too early.

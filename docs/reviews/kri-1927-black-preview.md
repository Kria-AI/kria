# The editor's preview went black on every rebuild (KRI-1927)

## What was seen

TestFlight 2273 on an iPhone 14, 2026-12-26, changing a generated scene in the editor. The screen
recording was read frame by frame (it is private and not in the repo). It holds exactly two fully
black canvases, both with "Preparing preview…" up:

| Edit | Black |
|---|---|
| Paused, a scene is trimmed | 0.20 s |
| Paused, a scene is moved, Play tapped while the preview prepares | 0.25 s |

## Cause

An edit the preview cannot take in place builds a new video and swaps in a new player.
`NativeEditorSession.installPlayer(item:)` did two things in that same instant:

1. it cleared the still. While paused, that still is the picture; the player under it stands at an
   older second;
2. it took the video out of the old player, so its sound could not go on.

`NativeEditorPlayerLayerView` keeps the old layer until the new one has drawn (KRI-1910), but after
step 2 that layer had nothing left in it. Its test never emptied the old player, so it could not
see this.

Measured on the simulator with the app unchanged: at the swap the old layer says "not ready, no
item", and the canvas is black for 0.10 to 0.13 s, paused and playing. Paused where the video had
played, second 0 of the new video also showed before the right picture came.

#2834 (KRI-1849, merged after build 2273) does not change this. It keeps the picture through a Save.

## Fix

The session holds what the canvas showed right before the swap (`pictureBeforeSwap`): the still, or
the old video paused on its last frame, or the loading surface when there was no picture yet. The
canvas draws it over the new video until one of these happens:

| What ends the hold | Why |
|---|---|
| The new video's picture is accepted for the edit | the normal end |
| Any new still is drawn (a drag) | it is newer |
| The new picture cannot be drawn, the preview fails, the editor closes | nothing else is coming |
| The new video plays and its own layer has drawn, 50 ms later, though another edit has overtaken it | an old picture must not stand still over a moving video |
| The new video has played for 1.5 s and nothing was reported | the same bound a kept picture has |

An old video is stopped at the swap and loses its item when the hold ends. With a still, it loses it
at once, as before.

**The old picture is never called current.** It is drawn only while "Preparing preview…" is up
(`isPreparingCurrentPreview`), and `previewShowsCurrentEdit` stays false until the new picture is accepted.
What counts as accepted is unchanged.

## Failure modes, written before the fix

All in `NativeEditorPreviewSwapPictureTests`, which draws the real canvas and names the colour on it.
Before the fix, and again with these tests and the fix switched off, 11 of the first 13 fail: the canvas goes
black, and paused it then shows second 0 of the new video. The two marked * guard the fix itself.

| Mode | Test |
|---|---|
| 1. Paused trim, paused move | `testATrimWhilePaused…`, `testAMoveWhilePaused…` |
| 2. Paused where the video played: black, then second 0 | `testAnEditWhereTheVideoWasPaused…` |
| 3. Play during the rebuild, before the swap and after it | `testPlayTappedDuringTheRebuild…` |
| 4. An edit while playing | `testAnEditWhileTheVideoPlays…` |
| 5. Two edits in a row | `testASecondEditBeforeTheFirstOnesPicture…`, `testASecondEditWherePausedAfterPlaying…` |
| 6. First open, and the live preview replacing the finished video | `testTheLoadingSurfaceStays…`, `testTheFinishedVideoStays…` |
| 7. The old picture outlives its use | `testAPictureThatCannotBeDrawn…`, `testClosingTheEditorDuringTheHold…`*, `testAVideoThatPlaysIsUncovered…`* |
| 8. The old picture is called current | checked in the tests of 1 |
| 9. A second edit while playing freezes the canvas | `testASecondEditWhilePlaying…` |
| 10. The covered video is found by VoiceOver | `testVoiceOverFindsTheLoadingSurfaceOrTheVideoNeverBoth` (added later, see below) |

On real layers: `NativeEditorPlayerLayerTests.testTheVideoBeforeStaysOnTopThroughASecondSwapUntilItIsNoLongerThePicture`,
which also fails with the fix switched off.

**One failure of the new tests was the test looking too early.** In one of three repeat runs, on a Mac at load 20,
the last picture was still the old one after the session had accepted the new one. With the 150 ms window cut to a
single look this happens in 4 of 20 tries, and the next look (50 ms later) always finds the new picture. The tests now take at
least ten looks. After that, five runs of all 15 tests passed at the same load.

**Mode 10 was missed at first and found through CI.** On `f82bed0f5` tests of `OverlayEditVerifyUITests` failed their
first try six times in two CI attempts, each time with "No matches found for Element at index 3", and passed on the
second, so no job turned red. In the main nightlies whose logs could be read, all 23 passed first time. There were two
causes, measured with the app's opening slowed down on purpose (not committed):

| Elements that share the canvas's identifier | main `9c9153d9b` | this change |
|---|---|---|
| Loading, no video yet | 4 | 4 |
| Video there, not drawn yet | 3 | 5: the video and the loading surface over it |
| Drawn | 3 | 3 |
| After a drag, until the edit is drawn | 4, then 3 | 4, then 3 |

- **The app:** VoiceOver found the covered video and the loading surface. The video is now hidden from it. The new test failed
  3 of 3 without that and passes 5 of 5 with it.
- **The test helper:** `Harness.canvas` listed these elements and then read them one by one, so one could leave in between.
  A UI test still sees elements hidden from VoiceOver, so the first point does not help here. Read in a loop during opening
  and after two drags, the old helper failed 6 of 6, 2 of 2 on main too. This change keeps the loading surface up longer, so it
  was hit more often. The helper now takes one snapshot: 6 of 6 passed, on main's app and on this one. No assertion changed.

One test changed: `testPausingWhileTheLivePreviewWarmsOverTheFinishedVideoDoesNotAttachItsItemTwice`
asserted that the finished video is detached at the swap. It is now stopped at the swap and detached
once the live preview's picture is there.

## Runs, local iPhone 17 simulator (iOS 26.5), 2026-12-26

| Tests | Result |
|---|---|
| `NativeEditorPreviewSwapPictureTests`, `NativeEditorPlayerLayerTests` | 75 of 75 (15 tests, five times) |
| `NativeEditorPlaybackFrameReceiptTests`, `NativeEditorPreviewWorkSessionTests` | 23 of 23, three times |
| `NativeEditorSessionTests`, `ChatDraftStagingTests` | 568 of 568 |
| `NativeSceneTrimUITests`, `NativeSceneSegmentUITests`, `NativeEditorPlaybackAdmissionUITests` | 5 of 5 |
| `SavedIntroPreviewTests`, `TimelineScrubFollowTests`, `NativeEditorRenderCompilerTests`, `CaptionHighlightResponsivenessTests` | 88 of 88 |

## What a simulator proves, and what it cannot

- **It proves** the order: in each case above there is no moment between the old picture and the new one
  without a picture, and the hold always ends.
- **It cannot prove** how long an iPhone 14 needs between those steps, whether its video decoder copes with
  the old and the new video at once for that moment (only after a stop without a still, or while playing),
  or what the glass shows within one screen refresh.

## iPhone check, after the next TestFlight build

In a video with a generated scene, record the screen. The preview must never go black.

1. Stopped: trim the scene.
2. Stopped: move the scene.
3. Trim it and tap Play while "Preparing preview…" is up.
4. Trim or move something while the video plays.
5. Two quick trims in a row.
6. Close the editor and open it again.

"Preparing preview…" with the old picture under it is right. An old picture that stays after that text
is gone is wrong.

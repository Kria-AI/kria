# A Save showed an empty card and rebuilt the preview for nothing (KRI-1939)

## What was seen

iPhone 14, 2026-12-27, TestFlight 2277. A Montage with one photo from Visuals. Only text was edited: a title before the
Save, and another text while the Save's video was made. Read frame by frame, the screen recording shows one frame, about
0.03 s, where the canvas is the empty "Preparing preview…" card. The picture was there before it and after it. (The
recording is private and not in the repo.)

## Two causes

**1. The empty card.** `refreshRebasedSourcePreview` empties the preview and starts the rebuild in a new task. The held
picture is shown only once the rebuild counts as begun, and for the rebuild a Save falls back to that happened in the
task, one turn of the main thread later. A screen refresh between the two draws the empty card.

**2. The rebuild itself.** A Save keeps the playing preview when the saved version plays the same content (KRI-1678).
`NativeEditorSourcePool.playsSameContent` answered "no" as soon as the edit had any photo, card, scene or sound, because
they carry no checksum the way clips do. So every Save of such an edit rebuilt the whole preview. In the project of the
recording, the clips and the one photo were the same files before and after the Save.

## Fix

- The rebuild counts as begun in the same turn that empties the preview, whenever a picture is held.
- A photo, card, scene or sound is unchanged when it has the same id, kind, media id and stored path. The server stores
  each of them once under a path of its own and never writes that path again; only the signature in the URL is new. The
  new version may have fewer of them, never one the preview was not built with.
- A preview with a card it could not read is still rebuilt, because only that tries the card again.
- The kept preview's files are filed under the saved version too, so opening it later needs no new download.
- The session takes the saved version over in one step, before it waits for any filing. After a wait, it goes on only if the
  same project still shows that version. (Added in review: a second Save or another project can come in during that wait.)
- Of the filings of one edit, the one asked for last stays on disk, in whatever order they come through. (Added in the second
  review.)

No flag, no new text, no server change. `editor_keep_preview_on_save` still switches the keeping as a whole.

### Why the stored path is enough

| What | Where it is stored |
|---|---|
| Photo or video from Visuals | copied once to a reserved name, only if nothing is there (`if_generation_match=0`) |
| Generated scene, picture, joke clip, transition or illustrated intro | named by the checksum of its content |
| Uploaded card or sound | a new random id in the name |
| Catalogue sound | a new random folder for each upload |

`media_id` is a checksum of that path, so another file always has another id.

## Failure modes, written before the fix

| Mode | Test | Without the fix |
|---|---|---|
| 1. A photo or sound counts as changed, every Save rebuilds | `NativeEditorSessionTests.testATextOnlySaveOfAnEditWithAPhotoAndASoundKeepsThePreview` | fails: 2 builds |
| 2. Another file, or one the preview never had, keeps the old picture | `…testASaveThatNeedsAnotherFileStillRebuildsThePreviewOnce` | guards the fix |
| 3. A card that could not be read stays missing | the same test | guards the fix |
| 4. The saved version has to download the photo again | the test of 1 | fails |
| 5. A rebuild that is needed starts with an empty frame | `NativeEditorPreviewSwapPictureTests.testASaveThatMustRebuildHoldsThePictureFromItsFirstFrame` | fails, every run |
| 6. The same when a newer version made elsewhere is taken over | `…testTakingOverANewerVersionHoldsThePictureFromItsFirstFrame` | passes, see below |

Added after the review of the PR, written before their fix. The first Save's version is held while it is filed:

| Mode | Test | Without the fix |
|---|---|---|
| 7. A second Save's video arrives, with the same photo or another one | `NativeEditorSessionTests.testASecondSaveIsNotUndoneByTheFilingOfTheFirst` | fails: the preview on screen counts as the older version's, and the next open starts with the older version and its photo |
| 8. Another project is opened in the same session | `…testOpeningAnotherProjectWhileASaveIsFiledKeepsTheTwoApart` | fails: the other project's preview counts as this project's version, and the saved version has no photo on the phone |

Added after the second review, written before the fix. The first Save's filing is still held:

| Mode | Test | Without the fix |
|---|---|---|
| 9. The second Save's version is filed, then another project is opened | `…testTheFirstSavesFilingDoesNotReplaceTheSecondsAfterAnotherProjectIsOpened` | fails: the older version and its photo replace the newer ones on disk |
| 10. The newer version is one that is never opened from the phone, so the file was removed | `…testAnOlderFilingNeverReplacesANewerOneOrBringsARemovedOneBack`, which also has 9 at the level of the store | fails: the older version is back |

**The test of 5 does not depend on luck.** Looking at the canvas every few milliseconds missed the frame in 2 of 6 runs. The
test draws the real canvas in the first moment the main thread is free after the preview empties, before anything the
rebuild has queued. That is the first frame the screen could show.

**6 was already right.** Taking over a newer version changes the document, and that already counts as begun. The one line
of the fix now covers it as well, and the test keeps it so.

## Runs

Local iPhone 17 simulator (iOS 26.5), 2026-12-27, on main `536fa4b70`.

| Version | The four tests above, five times each |
|---|---|
| Without the fix | 5 of 20 pass: only mode 6 |
| With the fix, but the guards of modes 2, 3 and 4 taken out | those two tests fail 5 of 5 |
| With the fix | 20 of 20 |

| Suites with the fix | Result |
|---|---|
| All 35 unit test classes that Save, take a saved version over, or read preview media | 1071 of 1071 |
| `NativeSceneTrimUITests`, `NativeSceneSegmentUITests`, `NativeEditorPlaybackAdmissionUITests`, `DeviceRenderUITests`, `NativeMontagePreviewPlaybackUITests`, `NativeCaptionVisualUITests`, `OverlayEditVerifyUITests`, `SceneChatUITests` | 53 of 53 |

Again on 2026-12-29, on main `128505f8c`, which has #2948, #2961, #2964 and #2966 in the same files:

| Run | Result |
|---|---|
| The four tests above, five times each | 20 of 20 |
| The 24 unit test classes next to the change | 901 of 901 |
| `NativeEditorPlaybackAdmissionUITests`, `OverlayEditVerifyUITests`, `SceneClipUITests` | 16 of 16 |

With the review fix, 2026-12-29, on the same main:

| Run | Result |
|---|---|
| The tests of 7 and 8 on the PR's first version | 0 of 2 |
| Those two and the four tests above, five times each | 30 of 30 |
| The 24 unit test classes next to the change | 902 of 903, see below |
| The three UI test classes above | 16 of 16, see below |

The one that failed is `SavedIntroPreviewTests.testSavedChatIntroDraftChangesTheActualPausedAndPlayingPreview`: "The update keeps
playback running". It saves nothing, so it does not reach this change. The Mac was overloaded (the test took 23 s instead of 5,
and its log says that audio cycles were skipped "due to overload") and restarted minutes later, during the UI tests, after one of
them had failed as well (`OverlayEditVerifyUITests.testDrawing`). After the restart, on the same build: the unit test 10 of 10, all
three UI classes 16 of 16.

`SceneChangeExportUITests` was asked for in these runs too, but it skips itself without a prepared render folder, so it proves
nothing here.

With the fix of the second review, 2026-12-29, on the same main:

| Run | Result |
|---|---|
| The tests of 9 and 10 with the store's order check taken out | 0 of 2 |
| Those two, the tests of 7 and 8 and the four tests above, five times each | 40 of 40 |
| The 24 unit test classes next to the change | 905 of 905 |

**A kept preview that dies later** (KRI-1771, KRI-1951): a temporary test killed the player half a second after such a Save, once
with a failed item and once with a reset of the media services. Both times the editor built a new preview and it played.

## What a simulator cannot prove

How often an iPhone's screen refresh falls into that gap. The gap itself is gone.

## iPhone check, after the next TestFlight build

Open a Montage that has a photo or a scene, and record the screen.

1. Change a title and tap Save. The picture stays the whole time, no "Preparing preview…", no "Updating preview".
2. Tap Save, and change the title again while the video is made. The picture stays when the video arrives.
3. Add a photo and tap Save. The preview may say "Updating preview", with the old picture under it, never an empty card.
4. Close the app, open the project again. The photo is there.

## After the merge: two of the picture tests failed on main

On main `011143e27` (30 December) one hosted run failed twice in `NativeEditorPreviewSwapPictureTests`:

- `testPlayTappedDuringTheRebuildNeverLeavesTheCanvasBare` saw `[red, blue, green, green]`. Blue is the video's second 0.
- `testASaveThatMustRebuildHoldsThePictureFromItsFirstFrame` still had the old player after its 10 s.

Both passed 20 of 20 on a local Mac. A build that prints the time of every step ran them 30 times each on a GitHub Mac (run
52614181539).

### Play showed the wrong second: a fault in the app

Paused in the editor, the canvas shows a drawn picture over a player that still stands where it last played, or at second 0.
Play tells the player to go to the second in the picture. The picture was removed as soon as the player said "playing", which
can be before it got there. In the hosted run: tap at 2050.386, blue at 2050.525, the seek done at 2050.586. The code is from
v0.76.10.0. #2948 and #2973 did not add it.

| Mode | Test | Without the fix |
|---|---|---|
| 12. Play on a drawn picture shows where the video stood before | `testPlayOnADrawnPictureNeverShowsWhereTheVideoStoodBefore` | 0 of 5: `[red, blue, green]` |
| 13. An edit while playing: the frame the new player draws at second 0 is taken for the edit's | `testAPlayingSwapNeverShowsTheNewVideosSecondZero` | 0 of 5: `[green, blue, green]` |
| 13, when a second edit comes before the first one's seek has landed | `testASwapASecondEditOvertakesNeverShowsSecondZeroEither` | guards the fix |
| 14. The new video plays, but its first frame takes longer than 1.5 s: the old picture goes and nothing is under it | `testAPlayingSwapWhoseFirstFrameIsLateKeepsThePictureUntilIt` | 0 of 3: `[red, red, black, green]` |

The tests of 12 and 13 make every seek 300 ms slower (120 ms where edits follow each other), the one of 14 makes the first frame
late: 2.5 s then, 4 s now. 14 was not in the report. The repeated hosted run showed it several times.

The first version of the fix (`ad2ab5a3b`) still had limits in time: the picture went 1.5 s after a Play tap whose seek was not
reported, and at most 7.5 s after a swap. The review asked for none that can uncover black, and for a test with an HDR clip that
is not converted yet. That, and a second reading of the change, found these:

| Mode | Test | With the first version, three times each |
|---|---|---|
| 12, when the seek takes longer than 1.5 s | `testASeekThatTakesLongKeepsThePictureUntilItLands` | 0 of 3: uncovered before it was there |
| 12, when the player loses the seek | `testASeekThePlayerLosesIsSentAgain` | 0 of 3: plays from second 0 |
| 12, when the player ignores the Play tap (KRI-1771) | `testATapThePlayerRefusesKeepsThePictureUntilTheVideoIsThere` | 0 of 3: `[red, blue]` |
| 12, with a pause before the seek has landed | `testAPauseBeforeTheVideoIsThereKeepsThePicture` | 0 of 3: the picture went |
| 14, on the Play tap itself: the seek has landed, its frame has not been drawn | `testPlayOnADrawnPictureKeepsItUntilALateFrame` | 0 of 3: `[red, blue, green]` |
| 14, for the first video, under the loading surface | `testPlayBeforeTheFirstVideoHasAPictureKeepsTheLoadingSurface` | 0 of 3: `[light, black, blue, green]` |
| 14, while the still cannot be drawn either | `testAPictureThatCannotBeDrawnUncoversALateVideoOnceItIsThere` | 0 of 3: `[red, red, black]` |
| 15. A Save whose HDR clip has to be converted first, then a late first frame: the older 1.5 s limit of a kept preview uncovered black | `testASaveOfAnHDRClipNotConvertedYetKeepsThePictureUntilItsFrame` | 0 of 3: `[red, red, black]` |
| 16. The same with Play tapped meanwhile: the old video moved to a second layer, which was empty at first | `testPlayWhileAnHDRClipIsConvertedKeepsThePictureUntilTheVideoPlaysFromIt` | 0 of 3: `[red, black, other]` |
| 12, when the seek is there but the player never reports it | `testASeekWhoseReportIsLostUncoversTheVideoOnceItIsThere` | guards the fix |
| 14, with a second edit while the first one's frame is late | `testASecondEditWhileTheFirstFrameIsLateKeepsThePictureToo` | guards the fix |
| 14, when the new video fails before its first frame: the canvas says so, and the next edit's video has its picture | `testAVideoThatFailsBeforeItsFirstFrameSaysSo` | guards the fix |

The two HDR tests delete the converted copy first and check that it is made during the test.

The review of that version asked for two more things: what happens when the frame never comes, and what can be heard while the
picture hides the wrong second.

| Mode | Test | With the version before (`af8df364e`), three times each |
|---|---|---|
| 17, the seek is lost each time | `testASeekThatNeverComesKeepsThePictureAndSaysSo` | 0 of 3: `[red, green, blue, green, light]`, it plays the wrong second |
| 17, the player gives the seek up | `testASeekThatFailsIsSentAgainAndThenSaysSo` | 0 of 3: `[red, blue, green]`, plays from second 0 |
| 17, Play tapped before the picture of its second is drawn | `testASeekThatNeverComesLeavesThePictureOfTheTappedSecond` | 0 of 3: no message, the playhead ends at the video's end |
| 17, the same with another second's picture still up | `testASeekThatNeverComesReplacesThePictureOfAnotherSecond` | 0 of 3: that picture stays |
| 17, the seek lands and no frame comes | `testAFrameThatNeverComesKeepsThePictureAndSaysSo` | 0 of 3: the picture stays for good, without a word |
| 17, the same for an edit while playing | `testASwapWhoseFrameNeverComesKeepsAPictureAndSaysSoUntilTheNextEdit` | 0 of 3: the same |
| 17, the same for an edit while paused, with no still either | `testAPausedSwapThatDrawsNothingKeepsThePictureAndSaysSo` | 0 of 3: the same |
| 17, Retry | `testRetryAfterASeekThatNeverCameBringsThePreviewBack` | 0 of 3: `[red, other, light, black, red]` |
| 17, the video runs out while the seek is on its way | `testAVideoThatRunsOutBeforeItsSeekLandsStillPlaysFromTheTap` | 0 of 3: jumps to the end |
| 17, the finished video, which has no compositor to ask | `testAFinishedVideoWhoseSeekIsLostStopsAndPlaysAtTheNextTap` | 0 of 3: plays from where it stood |
| 17, a second edit takes over from the lost seek | `testASecondEditTakesOverFromASeekThatNeverComes` | guards the fix |
| 17, the video ends before a seek report that never comes | `testAVideoThatEndsBeforeAMissingSeekReportIsOver` | guards the fix |
| 17, a scrub after the paused edit that drew nothing | `testAScrubAfterAPausedSwapThatDrewNothingTakesTheMessageAway` | guards the fix |
| 18, the seek is late | `testALateSeekIsNotHeardFromTheWrongSecond` | 0 of 3: the low tone is heard |
| 18, the seek lands and is never reported | `testASeekThePlayerNeverReportsIsHeardOnceItsSecondIsDrawn` | 0 of 3: the same |
| 18, the seek never comes | `testASeekThatNeverComesIsNotHeard` | 0 of 3: both tones are heard |
| 18, an edit while playing | `testASwappedVideoIsNotHeardFromItsStart` | 0 of 3: the low tone is heard |
| 18, an ordinary Play is heard from its second on | `testAnOrdinaryPlayIsHeardFromItsSecond` | guards the fix |
| 18, a video the creator turned down stays silent | `testAVideoTurnedDownStaysSilentAfterALateSeek` | guards the fix |
| 18, the creator's own level: Play paused before its seek lands, then played again | `testTheCreatorsLevelIsTheSameAfterAPauseBeforeTheSeekLands` | 0 of 3: the low tone is heard |
| 18, the same when a second edit takes over | `testTheCreatorsLevelIsTheSameAfterASecondEditTakesOver` | 0 of 3: the low tone is heard |
| 18, the same after Retry | `testTheCreatorsLevelIsTheSameAfterRetry` | no Retry there |
| 19, muted against 18 and never unmuted: the player's `isMuted` can still say what it was told before | `testAPlayerThatReportsItsMuteLateCanStillBeHeardAfterTheSeek` | not muted there |

The sound tests use a clip with a low tone before second 2.5 and a high one after it. They listen to what the player plays and
check whether it can be heard, and how loud. The seek waits until the wrong tone has been played, so a slow Mac cannot make them
pass.

**The first sound is not cut.** The late seek, an ordinary Play and an edit while playing check where the player is when it is
unmuted: within 0.15 s of the second it was sent to. In local traces it was at 4.000 for second 4 (six rounds each of the late
seek and of Play) and at 4.1733 for 4.1734 (the edit).

**The creator's level.** Each of the three tests runs with a song at 0.4 heard alone (the player's own `volume`), with a song and
the clip's sound both at 0.4 (in the mix), and with both muted by the creator. Afterwards exactly the tracks that should be heard
are, at 0.4 ± 0.04. With the mute done through `volume` instead of `isMuted`, all three fail.

**19** was found while checking this. `AVPlayer` answers an order to mute some milliseconds late: a trace shows `isMuted` going
true, false, true again for one order. The session asked the player before it unmuted it. In such a moment it took it for unmuted
already, and the video would have stayed silent. Now it goes by what it told the player last. This was in this change only, never
in a released version.

`testRetryOnAPreviewWhoseVideoNeverCameTakesATap` taps the real "Retry preview" in the app: at first it lay under the canvas's
gestures and could not be tapped.

The review of that version (`32a46387f`) found two more ways to miss what 17 asks for:

| Mode | Test | With the version before (`32a46387f`), twice each |
|---|---|---|
| 20. The right frame is composed, but the layer never says that it has a picture: Play | `testALayerThatNeverHasAPictureKeepsTheTappedOneAndSaysSo` | 0 of 2: the picture stays for good, without a word |
| 20, an edit while playing | `testASwapWhoseLayerNeverHasAPictureKeepsAPictureAndSaysSoUntilTheNextEdit` | 0 of 2: the same |
| 20, an edit while paused, with no still either | `testAPausedSwapWhoseLayerHasNoPictureSaysSoUntilItHas` | 0 of 2: the same |
| 20, a Save's rebuilt preview | `testASaveWhoseVideoPlaysWithoutALayerPictureSaysSo` | 0 of 2: it says nothing and offers no Retry |
| 20, the first video, under the loading surface | `testPlayOnAFirstVideoWhoseLayerNeverHasAPictureSaysSo` | 0 of 2: the loading surface stays for good |
| 20, a pause before the layer has its picture | `testAPauseBeforeTheLayerHasAPictureShowsThePausedSecond` | 0 of 2: the picture goes with nothing under it yet |
| 20, the layer is only late: Play, an edit while playing, a Save's rebuilt preview | `testALayerThatIsLateAfterAPlayTapStillShowsTheVideo`, `testASwapWhoseLayerIsLateStillShowsTheVideo`, `testASaveWhoseVideoGetsItsLayerPictureLateShowsIt` | the first two guard the fix; the Save 0 of 2: it never said that it takes longer |
| 21. A frame of the wrong second reports, and the compositor cannot be asked for the next one | `testAFrameOfTheWrongSecondIsNotTakenWhenTheNextOneCannotBeAskedFor` | 0 of 2: `[green, green, blue]` |
| 21, and that stays so: the video is shown once its clock is there, and nothing goes on waiting | `testAVideoThatCanNoLongerSayWhatItDrawsIsShownOnceItsClockIsThere` | 0 of 2: `[green, green, blue]` |

Running these again found a third, older than this change:

| Mode | Test | Without the fix |
|---|---|---|
| 22. A rebuild starts right after a Play tap, before its seek has landed: the old video that stays for the picture shows the second it stood at | `testPlayWhileAnHDRClipIsConvertedKeepsThePictureUntilTheVideoPlaysFromIt` | 0 of 2: `[red, other]` |

The test had shown that all along, but it only asked for "not black", and took the other picture for the old video playing on.
Traces show that the old video stands still while the preview is rebuilt.

In the tests of 20 the compositor draws as always, and only what `AVPlayerLayer.isReadyForDisplay` answers is held back. In those
of 21 the new video plays from second 0 while its seek is held back, and the player item cannot name its compositor.

Thirty rounds of twelve of these tests on a GitHub Mac with `af8df364e` (run 52658083032; its 75 minutes ended in the
eleventh), and the pull request's own run of that version, showed one more fault in the app and four tests whose setup did not
hold on a slow Mac. Six others passed 30 of 30, among them the two that failed on main, and the eleventh all 27 it got to.

**In the app:** mode 13, a second edit takes over, showed the video's second 0 after all in 19 of 30. The compositor draws about
0.2 s ahead of the screen. Near the start of the video that is already the second to come, over a picture of second 0. Until the
seek has landed the player's clock now has to be there too. `testAFrameDrawnAheadOfALateSeekDoesNotUncoverSecondZero`: 0 of 3
without, 10 of 10 with it.

**In the tests' setup only.** Every assertion they had is still there. The shorter clip is still a cold HDR one: both tests check
that there is no converted copy when the wait starts and that there is one when the new video comes, and the editor makes such a
copy only of a clip that is HDR. In the late-frame test `Set(seen).isSubset(of: [.red, .green])` still fails on any blue:

| Test | Failed | Cause | Setup now |
|---|---|---|---|
| `testASaveOfAnHDRClipNotConvertedYetKeepsThePictureUntilItsFrame` | 5 of 30 | The conversion of the 6 s clip took longer than the test's 90 s | The clip's first 2 s, still converted during the test |
| `testPlayWhileAnHDRClipIsConvertedKeepsThePictureUntilTheVideoPlaysFromIt` | 7 of 30 | 3 of them the same conversion. In the other 4 the test asked whether the video plays the moment the new one was there, some 30 ms before the editor says so | The same, and it waits for that |
| `testAPlayingSwapWhoseFirstFrameIsLateKeepsThePictureUntilIt` | 6 of 30 | The first frame came 5 s late, and the video had played on into the second clip, which starts blue | 4 s late |
| `testAPictureThatCannotBeDrawnUncoversALateVideoOnceItIsThere` | the pull request's own run | The test makes the waiting still fail, but it had not been asked for yet and then waited for good | A still that is asked for a moment later fails too |

The fix:

- A picture goes when the video under it has drawn a frame of the right second and its layer has a picture, or when the video
  fails. No limit in time runs before that. While the video plays, the session looks every 10 ms at what it has drawn last.
- A frame from before the seek does not count: the player shows and plays where it stood until then. While the seek is on its
  way the player's clock has to be at that second as well, because frames are drawn ahead of the one on the screen.
- Only what is missing after that frame has a limit of 1.5 s: a report of the seek or of the layer that never comes. By then the
  video itself is there. A video that cannot say what it draws, such as the finished one, counts as there when its clock is at
  the right second.
- A seek that has neither landed nor drawn after 1.5 s, or that the player gives up, is sent once more.
- Lost or given up again, or still no frame after 10 s: the player stops, the picture stays, and the canvas says "Preview
  unavailable" with "Retry preview". If the picture up is of another second, the right one is drawn. Retry makes a new video:
  the old player could lose the next seek too. Another Play tap, a scrub or an edit tries again as well. A paused video that
  comes late after all takes the message away. Time in the background does not count, nor does a finished video's loading.
- Once that frame is composed its layer gets the same 10 s to have it. Without a picture in the layer the end is the same: the
  player stops, the picture stays, Retry is there. A layer that is only late still shows the video.
- A preview kept through a rebuild keeps the picture of a Play tap whose seek has not landed yet.
- A frame of the wrong second is never taken, also when the compositor cannot be asked for the next one. The look every 10 ms
  finds the right one. If the compositor can no longer say what it draws, the player's clock has to be at that second.
- From Play until the seek has landed the player is muted. Its volume, which is the song's level, is not touched.
- A video that runs out while the seek is on its way has not ended: it plays from the tapped second once the seek is there.
- A kept preview whose new video has drawn nothing 1.5 s after it is ready says that it takes longer and offers Retry.
- A paused video whose still cannot be drawn is sent to its second first. It used to stand at second 0.
- The old video stays on the layer it plays on, before and after the swap.

Two things look different. The message above is new on this canvas; its words are not. And when edits follow each other faster
than the phone can seek, the old picture now stays, with "Preparing preview…", where the video's first second used to flash.

### The Save test ran out of time: its setup, not the app

| Milestone | Hosted runs |
|---|---|
| Rebuild requested | always, about 0.2 s after the saved version arrived |
| Ready | not within the test's 10 s: the wait was in finding the saved clip's file, before the rebuild itself starts |
| Shown | at once when ready; the old picture stayed the whole time |

The clip that this test saves is HDR. The editor converts such a clip once per install, before its first preview. That takes
1.2 s on a local Mac, and most of the test's 10 s on a GitHub Mac, which starts from an empty install each time. Hosted runs of
this test took 7.8, 9.0 and 10.5 s (passed) and 11.2 s (failed). A local simulator had the converted copy from an earlier run,
so it never waited; with the app removed first, the conversion shows up here too.

- The setup converts the clip before anything is timed.
- The test's server gives out the saved version only when the test says so. The editor asks for it by itself one second after a
  Save, and on a busy Mac that came before the test had its picture (2 of 30).
- What the test says about the pictures is unchanged.

`testVoiceOverFindsTheLoadingSurfaceOrTheVideoNeverBoth` looked for a moment that lasts about 7 ms and missed it in 1 of 5 runs.
It now looks exactly at the swap. With `accessibilityHidden` taken out of the canvas it fails 5 of 5.

### Runs

Local iPhone 17 simulator (iOS 26.5), 2026-12-30, on main `e916065ce`:

| Run | Result |
|---|---|
| The two tests that failed on main, on its code `011143e27`, 20 times each | 40 of 40: they do not fail here by themselves |
| `NativeEditorPreviewSwapPictureTests`, five times | 334 of 335: the one led to 22 |
| The Save test on a fresh install, before and after its setup change | the 1.2 s conversion is inside the timed part, then before it |
| 16 unit test classes around the change | 870 of 870 |
| `NativeEditorPlaybackAdmissionUITests`, `NativeMontagePreviewPlaybackUITests`, `NativeSceneSegmentUITests`, `NativeCaptionVisualUITests`, `OverlayEditVerifyUITests`, `SceneClipUITests` | 35 of 35, see below |
| After the change for 22: its test | 6 of 6 |

With the version before, `SceneClipUITests.testTheEditorsUndoTakesTheSceneOutAndTheNextSaveLeavesItOut` failed once: the tap on Undo did nothing.
The Mac was busy with another project's build, and tests that have nothing to do with this change took up to twice as long. In the
app's log the main thread stood still for 120 ms under the finger, so the finger went up after UIKit had closed the touch. Of the
139 touches in the log this is the only tap where that happened. On the same build the test then passed 4 of 4, and it passed in
the five rounds before.

The repeat of the final version on a GitHub Mac: the result is in the pull request.

### iPhone check, together with the one above

Record the screen.

1. Pause, scrub to the middle, tap Play. The video starts from there. Its first second never flashes.
2. Pause in the middle, trim a clip and tap Play at once. The same.
3. Trim a clip while the video plays. The same.
4. Tap Save, change a text right away and wait for the Save's video. The picture stays.
5. Do 1 to 3 again with the sound on. The first word or beat is heard from the phone's speaker. The tests above only check what
   the player is told to do and what it would play, not what comes out of the speaker.

## Hosted follow-up for the playback and Year Recap release

[The GitHub simulator repeat](https://github.com/Kria-AI/kria/actions/runs/52759727808) on `2c609ddfb` failed 34 of 350 executions across 12 cases, despite the earlier local pass. The original measurements above describe the earlier changes.

- A queued ready callback could discard the old picture after the incoming layer had become empty. The new `testAStaleLayerReadyReportCannotUncoverAPlayingSwap` forced that ordering. Before the fix the session reported the new edit as visible and detached the old player. Both assertions failed. The session now rechecks the player and layer on delivery and at the end of settling. Publishing a still works independently.
- A clock jump alone could reveal second zero while a new buffer was loading. When the compositor cannot report, wait for advancement after the seek and recheck both layer and position. Paused fallback checks the clock against the target as well. Ignore stale end notifications after a seek away from the end. An immediate pause after a completed seek must not mute the next ordinary resume.
- Repeated drag updates could replace each successive video before its first frame appeared. Give an outstanding swap up to 250 ms more during the coalescing interval while dragging. The next standalone edit can still take over. The rapid-edit test failed twice in three iterations before this adjustment and passed five consecutive iterations afterwards.
- The playback fixture now checks the actual green setup picture before the edit. It still samples the same 18 by 32 grid every 5 ms, using the full 180 by 320 canvas at one pixel per point. Saved-edit canvas tests use a generated 10-bit HLG HEVC source with audio at canvas size. Cold tests still check that the converted copy is absent when the save starts and appears during the rebuild. These are playback checks, not a 4K conversion benchmark.

Testing uses the iPhone 17 simulator running iOS 26.5. Physical device and TestFlight checks remain separate.

The guarded simulator run of `KriaTests/NativeEditorPreviewSwapPictureTests` passed all 68 cases in 143.4 seconds. The local result bundle is `.dev/integration/preview.xcresult`. The initial failing control is in `.dev/integration/red.xcresult`.

### Follow-up on exact stills and test isolation

[The first revised stress job](https://github.com/Kria-AI/kria/actions/runs/52782219733) reached the 75-minute job limit with 362 of 370 executions recorded. Sixteen executions failed, including missed presentation, unexpected audio, and five setup failures with a visible red still and a ready player. The ordinary [CI run](https://github.com/Kria-AI/kria/actions/runs/52782189074) had passed on the same revision. The timeout and the failed executions both count against that revision.

Two new controls failed on the original revision and then passed twice each on the local simulator.

- `testAnInitialExactStillIsVisibleWhileTheVideoLayerIsEmpty` showed a red exact picture but the session said it was still preparing. The first player has no outgoing swap ticket. Admit its exact paused image only for the current seek, player item and composition, when the item is ready. For playback without a seek completion, use the player clock to detect overshooting the target. A future frame can be decoded further ahead than that clock.
- `testClosingWhileASeekIsHeldReleasesThePendingSeek` showed the simulated seek queue retained its own gate and the test player after teardown. Drop unexecuted callbacks on teardown and detach the closed canvas's player item. The first-video VoiceOver case also failed in isolation with an empty accessibility tree. It now enables and restores the same accessibility automation as the other VoiceOver checks and passed twice on its own.

The hosted repeat set is divided by previous measured duration so each job fits the time limit. Both groups retain ten attempts per case and include the new controls. No assertion or required check has been removed.

The revised guarded simulator run of `KriaTests/NativeEditorPreviewSwapPictureTests` passed all 70 cases in 142.9 seconds. The local result bundle is `.dev/integration/preview2.xcresult`. The new failing controls are in `.dev/integration/redStill.xcresult`.

### Follow-up on frames that take long to draw

A GitHub Mac has no graphics processor, so every 1080 x 1920 frame takes long to draw. Slowing each frame to 80 ms on a local Mac
brings the same failures up there. On `28970487b`, the whole picture class twice with that delay: 135 passed, 7 failed. All seven are
the two faults below, and three of them are in tests that were already here. On the same build without the delay everything
else passed.

| Mode | Test | Without the fix, on `28970487b` |
|---|---|---|
| 23. The rebuilt video no longer names its compositor. The player's clock is 1.5 s in while the last drawn frame is second 0 | `testAVideoWhoseFramesTakeLongIsShownOnceItHasDrawnItsSecond` | 0 of 3: `[green, blue]` |
| 23, the video runs out before a frame of its second is drawn, and the seek is never reported | `testAVideoWhoseFramesTakeLongIsOverAfterItsEndWithoutASeekReport` | 0 of 3: still "playing" at 10.2 of 10.6 s, for good |

- The preview remembers its compositor from the first time the player item names it. A clock alone is asked only when there never
  was one.
- An end that did not count, because nothing of the tapped second was drawn yet, counts once that frame is drawn.

In most of the 16 failures of the first revised stress job the hosted Mac stood still for 10 to 44 s, longer than the tests waited.
These changes are in the tests only, and no picture assertion changed:

- They wait up to 60 s instead of 10 s for what has to come. The app's own 10 s limit for a missing frame stays as it is, and so does
  the speed: time in which the whole app stood still does not count against that limit.
- A held seek is let go when the player is more than a second past where it was to go: it can no longer be mistaken for landed.
- The first clip is 90 s long instead of 7 s, see below.
- The setup of the Save tests starts over when the first frame came after most of the clip.
- What a stopped player had left to process is not counted as heard.

### The test video was too short

The hosted repeat of `008c095d9` still saw second 0 (blue) and a light picture. The same tests on `f9e87c63a`, at the app's own speed and
limit, on a local simulator whose app gets one part in 6, 12 or 18 of the time, show the same pictures. The trace has the player's
clock at every change:

| Picture | Where in the test video | Seen at |
|---|---|---|
| Blue, and the low tone | the first 0.4 s of each clip; the second clip starts at 7.0 s | 7.01 to 8.79 s, 13 times |
| Light | the Kria card, from 8.5 s (9.0 s before the edit) to the end | 8.51 to 10.1 s (9.33 to 9.71 s before the edit) |

None was seen before its place in the video. (With one part in 12 or 18 of the time the screen is up to 1.4 s behind the player's clock,
so blue is still there after 7.4 s.) The saved pictures of the light canvas show the card's wordmark. So the editor
showed the right frame. The video had simply played that far while the test still waited: a rebuild takes up to 10 s there.

### The end of a video was black

The same traces, also at normal speed, showed a fault in the app. When a video was played to its end, the canvas went
`[light, black, red]`: the Kria card, then black until the still of the end was drawn. That is 5 to 13 ms on a fast Mac and as long as
the still takes elsewhere. Nothing is drawn at the very end of a composition, and a player that runs out goes exactly there.

The preview's player now stops 1/2400 s before that, on its last frame. The editor never seeks later than 1/600 s before the end, so
every second it can ask for is still there. The end is reported as before and the playhead goes to the full length. An export reads
the composition and not the player, so it is as long as it was.

| Mode | Test | Without the fix |
|---|---|---|
| 24. A video of two clips of 1 s, and of 0.1 s (the shortest the editor allows), plays to its end while the still of the end is not drawn yet. Then Play again | `testAShortVideoPlaysToItsEndAndStaysOnItsLastFrame` | 0 of 2, black at all 8 ends: `light at 2.01, black at 3.60` of 3.6 s, `light at 0.21, black at 1.80` of 1.8 s, and still black 2 s later |
| 25. An edit follows then: the old video is the picture, and it stands on the black frame | `testAnEditAfterTheEndKeepsTheLastFrameUntilTheNewPicture` | 0 of 2: `[black]` at the end, `[black, yellow]` after the edit |
| 25, an edit ends the video before the second that plays | `testAnEditThatEndsTheVideoBeforeTheSecondThatPlaysNeverLeavesTheCanvasBare` | with the player's new end, normal speed: passes. 12 times slower: 0 of 3, see mode 27 |
| 26. The video is over before its layer has a picture | `testAShortVideoThatEndsBeforeItsLayerHasAPictureIsOver` | 0 of 2, when it is played once more: `light at 0.32, black at 1.90` of 1.9 s |
| 27. An edit ends the video before the second that plays, and the still of the new end is drawn before the new video has a picture | `testAnEditThatEndsTheVideoBeforeTheSecondThatPlaysKeepsTheStillOfItsEnd` | 0 of 3: `[green, yellow, black, yellow]` |
| 24, the length of the preview and of an export | `BrandingTests.testAPreviewStopsOnItsLastFrameAndAnExportKeepsTheFullLength` | fails: the player has no end of its own. The length and every exported frame are the same without and with the fix |

**Mode 27** is a fault of its own, found when the app got one part in 12 of the time. The rebuilt video was started at its very end although nothing was
left to play. The still of the end came, the start took it away again, and there was nothing under it. Now the new video is not started: it
stands at its end, the still of that replaces the old picture and stays, the old player is let go, and Play shows the shorter video from
second 0 to its own end.

What these tests ask at any speed: nothing black, the pictures of the video in their order, the card not before its second, the last picture
stays. Two things are looked at with the speed in mind:

- When Play starts over from the end, the frame the video stood on may be seen before second 0. To a creator it is the picture that is on the
  canvas already, the still of the end. Only the tests paint that still another colour.
- A screen more than 1.6 s behind the player never shows the card. The last frame it did show has to stay then. Every run says whether it kept
  up (no gap of 50 ms between two looks, no picture 0.3 s late), and when it did, the last picture has to be the card.

Neither may last. What was on the canvas before Play has to be gone when the video is over, and at any speed the still of the end, once it is
let through, has to replace the last frame and stay. One case is let off the first rule: with a second and more between two looks the whole
video can pass before the screen has any frame of it. That came up 3 times in 21 endings of the slowest run (a gap of 12 s in a video of 4.6 s).
The picture from before Play stayed then, never black. In one of the three the still of the end was seen to replace it; in the other two both
had the same colour, so that run does not prove it. The still has a colour of its own now, and every ending logs when it was let through and
when it was there. If that still cannot be drawn, the app takes the old picture away and the video's last frame is there.

What fails at any speed: black, a picture out of its order, the card before its second, a playhead or a recipe of another length, and the old
picture, or any frame, that is still there once the still of the end is let through. With less than a second between two looks also: the
picture from before Play at the end. On a Mac that keeps up also: any last picture but the card.

The repeat with these logs, one part in 12: 15 of 15, 21 endings with gaps of 0.2 to 1.3 s. No black. The picture from before Play was gone in
all 21. The last picture was the card in 16, and the last frame the screen had reached (blue or green) in 5. The still was let through 18 times,
17 to 78 s after Play, and was there 0.2 to 0.7 s later each time. Two of them, clips of 0.1 s and of 1 s (player's second, then real time since Play):

```
red 0.00 (0 ms), blue 0.38 (461 ms), card 1.80 (2607 ms); still let through at 18.2 s, there 0.55 s later: [card, yellow]
red 0.08 (0 ms), green 1.63 (1626 ms), blue 1.86 (1863 ms), green 2.25 (2175 ms); still let through at 74.6 s, there 0.39 s later: [green, yellow]
```

After the merge, on a busy Mac at normal speed, the check itself failed once: `yellow 0.00 (0 ms), card 0.53 (540 ms)`, clips of 0.1 s, Play tapped
at the end, 0.38 s between two looks. The screen went from the still straight to the card, the right picture for the end. The check took that
white picture for the one Play was tapped on. Now a white picture that is first seen from the card's second on, and stays, is the card. One seen
before that is never the card, and with less than a second between two looks it fails, as the old still does. On a Mac that keeps up, the video
has to be seen before the card, as before.
`testTheEndCheckTellsTheCardFromTheWhitePictureBeforePlay` gives the check ten endings that are wrong and six from the logs that are not. What it
cannot tell: a white frame from before Play that comes up only once the card's second is there. On the screen the two are the same picture.

At 12 times slower two of these tests first failed once each, in their own setup, without a black picture. In 26 the old video of 1.8 s was
over before the new one was built, so the new one stood at 1.8 of 1.9 s and waited for a tap: the test now taps Play there, still before the
layer has a picture. 25 still asked for the card when the screen was too late to draw it: it now goes by the rule above.

Tests 24 and 26 also check that the playhead is at the full length (clips and card), that the recipe an export gets is as long as
the clips, and that Play starts over at second 0. The engine's test exports the video twice, once with the player's new end and once
without it: the same 108 frames for 3.6 s, and tracks of the full length.

The clock at each change, `testAShortVideoPlaysToItsEndAndStaysOnItsLastFrame`, clips of 1 s, played twice:

| | blue | green | blue | green | card | then |
|---|---|---|---|---|---|---|
| Without the fix | 0.08 | 0.41 | 1.02 | 1.42 | 2.01 | **black** at 3.600 |
| again, from the end | 0.08 | 0.43 | 1.02 | 1.42 | 2.02 | **black** at 3.600 |
| With the fix | 0.08 | 0.41 | 1.02 | 1.43 | 2.01 | the card stays until the still of the end is drawn |
| again, from the end | 0.08 | 0.41 | 1.02 | 1.42 | 2.01 | the same |

### Runs with main merged in

Local iPhone 17 simulator (iOS 26.5), 2026-12-31. The app's 10 s limit and the speed of the playback are its own in every run.
Rows marked * ran with main `35d4942cc`, the others with `825fa4b77`, which changes nothing about the preview.

| Run | Result |
|---|---|
| The five tests of modes 24 to 27 without the two fixes, twice * | 0 of 10 |
| The same with them, normal speed, three times | 15 of 15 |
| The same, the app gets one part in 12 of the time, three times | 15 of 15 |
| 23 focused cases (wrong picture, black picture, first sound after Play, an edit and a seek, HDR clip not converted yet, the end), normal speed, three times * | 69 of 69 |
| Eight of them while the whole app stands still 15 s out of every 20 * | 8 of 8 |
| Eight of them at one part in 12, three times * | 24 of 24 |
| `NativeEditorPreviewSwapPictureTests` | 77 of 77 |

The neighbouring test classes, the UI tests, the engine and the other slow cases: the result is in the pull request.

## Follow-up: Play gave up the wait too early (KRI-1986)

On 2027-01-01 `testASeekThatNeverComesLeavesThePictureOfTheTappedSecond` (mode 17) failed once on a GitHub Mac, in run 52998465614 of
#2984, which does not change the preview: no message, and the video played on for 60 s. 61 local rounds with a log of every report
of the player, 5 s as the tapped second and the seek lost each time, found two ways to that result. In none of them did the seek land.

**28. A fault in the app.** Just after a pause and Play, AVPlayer can report `.playing` while its `rate` still reads 0.
`reconcilePlaybackState` ignored a `.paused` report while Play waits for its seek, but took this one as a stop: the wait ended with
`landed=false drawn=false`, the picture went, the sound came on, and a lost seek never got its message. It is now ignored too, and
`watchForPlayedFrame` ends the wait.

**29. Not a fault.** The player gets to the tapped second by itself before the wait is over: when the app is held up for that long
(the wait counts at most 0.1 s per look), or within the app's own 10 s when both seeks are lost. The picture stays and the player is
muted until then, so the creator gets the second that was asked for. The test could not tell this from a fault.

| Rounds | Without the fix | With it |
|---|---|---|
| The main thread held up, and let go while the player was well before or well past the tapped second | 2 of 20 end the wait too early | 0 of 14 |
| Nothing held up, the test's 0.5 s limit | 0 of 11 | 0 of 6 |
| Held up until the player has passed the tapped second (29) | 6 of 6 play on from there | not run |
| Nothing held up, the app's 10 s limit, both seeks lost (29) | 4 of 4 play on from there | not run |

These counts alone prove little. The log of a failed round does: `status=playing rate=0.0`, the wait ends, `rate 0.0 -> 1.0`. In one
of the rounds with the fix the same report came, and the message followed as it should.

| Mode | Test | Without the fix |
|---|---|---|
| 28, the seek lands late | `testALateRateDoesNotUncoverOrUnmuteTheWrongSecond` | fails each time (3 of 3, and once in its final form): the wrong second is shown and heard |
| 28, the seek is lost | `testALateRateWithALostSeekStillSaysSo` | fails each time (the same): no message after 60 s, as on the GitHub Mac |
| 29 | `testALostSeekToASecondTheVideoReachesByItselfNeverShowsAnotherOne` | passes, guards the behaviour. A hold-up just then can make the app miss that moment, so it takes either end: plays on from that second, or the message. The second before is never seen or heard |
| 29, the app looks again only 0.8 s after the video has passed the tapped second | `testALostSeekToASecondTheVideoHasLongPassedSaysSo` | passes, guards the behaviour: the message |
| 17, the failed test | `testASeekThatNeverComesLeavesThePictureOfTheTappedSecond` | passes: the video now stands after the tapped second, so 29 cannot happen in it. It also checks that the seek was lost |

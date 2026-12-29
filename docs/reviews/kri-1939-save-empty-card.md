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

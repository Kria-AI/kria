# KRI-1789: Crop one main clip in the iPhone editor

Request: let a creator crop or reframe one main-timeline video clip in the iPhone editor, using the KRI-1769 crop workspace, previewed in the project aspect with Reset and Cancel. The crop belongs to that clip instance only: the next clip, another placement of the same source, the clip's duration and its audio stay as they were. It must work for portrait and landscape sources, survive Undo/Redo, Reset and Save/reopen, and the preview must match the export.

## Why Crop was not usable

The server decides whether a clip can be cropped with the explicit capability `clips.source_crop`. `_ensure_source_crop_capability` already opened it for authored device timelines while `sourceCrop` is verified, and `compile_phone_authored_timeline` already carries a row's `source_crop` onto the clip. But the device clamp, `_device_clamped_editor_capabilities`, closed it again unless the edit was a guided story or a Voiceover. On every other authored device edit (Talk to Camera after its first open-timeline save, Montage), the app showed Crop greyed out.

On the app side, the Crop screen saved a new undo step for every drag and had no way to back out.

## What changed

- Server: the clamp keeps `clips.source_crop` open on every authored timeline when the device has verified `sourceCrop`. No recipe field was added, so there is no protocol bump.
- App: the editor's Crop screen is one undo step per visit. Done keeps it; the new Cancel button (`native-editor-crop-cancel`) puts back the crop the screen opened with and leaves no undo step.

## Evidence

API, run from `src/apps/api`:

```sh
python -m pytest -q tests/routes/test_kri1789_main_clip_crop.py
```

11 passed. Before the server change, the capability test failed for `subtitled` and `montage` (the clamp reported Crop closed). The save test crops the first of three rows, where the third row is a second placement of the same source. It checks that only that row's compiled clip gains the crop, that every clip's source, timing, speed and volume stay the same, and that the crop survives reopening and is cleared by Reset. It runs for Talk to Camera, Montage and Voiceover authored timelines.

Engine preview and export, run from `src/apps/ios/Packages/KriaMediaEngine`:

```sh
swift test --arch arm64 --filter 'SplitScreenMediaParityTests|NativeSourceCropTests'
```

26 tests, 1 skipped, 0 failures. `testMainClipCropShowsOnlyItsRegionInPreviewAndExport` builds a landscape source and a sideways-stored portrait source, crops one placement of each, and checks the real preview composer and the real exporter. Both show only the cropped region, the next clip is untouched, a later uncropped placement of the same source shows the full frame, the length stays 3 s, and both clips' audio tones keep their level. Negative control: with the crop moved off that clip, the same test fails at the sampled pixels.

App journey, iPhone Air simulator (iOS 26.5), arm64 build of this branch merged with main at 0f883aa50:

```sh
xcodebuild test-without-building -only-testing:KriaUITests/NativeMainClipCropUITests -only-testing:KriaUITests/NativeTalkingRangeUITests
```

Both `NativeMainClipCropUITests` tests passed (2 of 2, 95 s):

- `testMainClipCropTouchesOnlyThatPlacementAndSurvivesUndoCancelResetAndReopen` duplicates a clip, crops the original from its Crop button with a pinch, and compares the saved document: only that row's `source_crop` changes, while the copy, the other clips, text, visuals and drawings stay the same. It then checks Undo/Redo, that Cancel leaves no extra undo step, Reset, and Save → relaunch → the same rows.
- `testTalkToCameraRangeDraftOffersRangeButNoCrop` opens a Talk to Camera range draft: the segment offers Range (enabled) and no Crop, its Adjust panel has no Crop, and nothing becomes unsaved.

`NativeTalkingRangeUITests` ran alongside: the save/reopen test passed; `testClosedLeafKeepsRangeVisibleAndSaysWhy` failed only on its English text match, because this simulator runs in Turkish (its screenshot shows the same reason in Turkish). That test is unchanged here.

These UI tests do not run in this PR's CI: shared app files changed, so the PR selection is `full`, which PR CI runs as the smoke subset only. The class is in the `editor` group for later editor PRs and the full run.

## Build 2219 (TestFlight) against this backend

Tadic's rollout gate: Crop → Save → reopen → export with the signed older build 2219 on a supported authored timeline, since merging exposes Crop to it on the next Fly deploy. Automated, with no device install:

- Build 2219 is TestFlight run 48200966758 (`CURRENT_PROJECT_VERSION=2219`), commit `c8fbc7700`. It sends the same `X-Kria-Client-Protocol` (74) and `X-Kria-Client-Features` as this branch's app, so the server cannot tell them apart and no protocol gate could keep Crop from it. It already shows Crop wherever the server lists `clips.source_crop` and writes the crop on the slot row as `source_crop`; between `c8fbc7700` and this branch the app's crop code differs only by the new Cancel button. Its engine sources differ from this branch's in four files, none of them crop code.
- Server half, `tests/routes/test_kri1789_build_2219_crop_e2e.py::test_build_2219_crops_saves_reopens_and_exports_one_main_clip[talk-to-camera|montage]`: real app, real PostgreSQL, build 2219's exact headers, through the four calls it makes: the status read its editor opens from (Crop open), its editor-commit Save of the rows it read with `source_crop` on one row (200), the status read on reopen (crop on that row only), and the `/me/jobs/{id}/device-render` read its export compiles from (crop on that clip only, the next clip and the later placement of the same source uncropped, every clip's source window, place, speed and volume unchanged, `sourceCrop` among the verified capabilities, no 426). Red control: without this PR's clamp change, both cases fail at the first step (Crop greyed out).
- The recipe that read returns is the engine fixture `Fixtures/main-clip-crop-build-2219-recipe.json`; the server test fails if the fixture drifts from it.
- Engine half, `MainClipCropParityTests.testBuild2219ServerRecipeCropsOnlyThatClipInPreviewAndExport`: decodes that recipe, renders it with synthetic stand-ins for the two videos and the server's own title font, and checks the preview and the export: the cropped clip shows only the cropped region, the next clip and the later placement of the same source are uncropped, the length stays 9 s, and the cropped clip keeps its sound at the same level. Passed on this branch's engine and on build 2219's engine sources (`c8fbc7700`, swapped in). Red control: the same recipe without the crop fails 20 checks.

What stays for TestFlight after merge: the real-phone smoke of Crop → Save → reopen → export on 2219, and the new Cancel/Undo on the next build.

## Talk to Camera range drafts: Crop limited to supported clips

A Talk to Camera edit still on its range timeline (not authored) saves through the Talking range commit, which compiles window changes only. Crop stays off there on purpose:

- The server lists `clips.source_window` and no `clips.source_crop` for it, even with `sourceCrop` verified as in production, with or without a Talking ending clip (`test_a_talk_to_camera_range_draft_offers_range_but_no_crop`). An absent key is what hides Crop in the app.
- A crop that still reaches its Save is refused with `talking_range_structure_changed`, and the pinned recipe, timeline mode and ending clip stay exactly as they were (`test_a_crop_sent_on_a_range_draft_is_refused_and_changes_nothing`).
- The app shows Range and no Crop on such a segment (`testTalkToCameraRangeDraftOffersRangeButNoCrop`, above).

Red control: making the server advertise crop on range drafts failed both capability cases.

Opening Crop there instead would mean moving the edit to the open timeline on a crop Save. A prototype of that dropped the Talking ending clip and closed the Talking song controls, so the gate is the smaller safe option. Once a Talk to Camera edit is on the open timeline, Crop works (the authored `subtitled` cases above).

## Not covered here

- Crop on a Talk to Camera range draft itself (see above). Tracked on KRI-1789; Linear's free issue limit refused a separate ticket.
- A check on a real iPhone; device checks happen on TestFlight after merge.

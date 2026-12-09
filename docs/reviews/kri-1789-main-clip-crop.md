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

App journey, iPhone Air simulator (iOS 26.5):

```sh
xcodebuild test-without-building -only-testing:KriaUITests/NativeMainClipCropUITests -only-testing:KriaUITests/NativeEditorInspectorUITests/testSplitPanelSpeedCropAndSourceGainKeepPeersExact
```

A local run on a simulator set to Turkish showed Crop enabled on the selected main clip and opened the crop screen with its frame, corner handles and the new Cancel button. It then stopped at an English-only label lookup. The test now launches in English, like `NativeDualCaptionUITests`, and finds Reset by its label (the crop screen's identifier reaches its buttons). The machine's disk then dropped below 3 GB, so the full journey runs in the PR's iPhone UI job (the `editor` group).

`NativeMainClipCropUITests` duplicates a clip, crops the original from its Crop button with a pinch, and compares the saved document: only that row's `source_crop` changes, while the copy, the other clips, text, visuals and drawings stay the same. It then checks Undo/Redo, that Cancel leaves no extra undo step, Reset, and Save → relaunch → the same rows. The test is in the `editor` UI group, so editor changes run it.

## Not covered here

- A Talk to Camera edit that has never been saved as an open timeline still has no Crop. Its range save refuses `source_crop`, and moving it to the open timeline on a crop save drops the Talking ending clip and closes the Talking song controls. A prototype showed this, so it was not shipped. Tracked on KRI-1789; Linear's free issue limit refused a separate ticket.
- The check on a real iPhone (Yasin's iPhone 14 running the dev app) is still owed.

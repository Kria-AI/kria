# Visual placement on iPhone

## Report and expected result

A creator selected pictures they had already generated and later found them sitting unused in Visuals. Open a spoken edit, select three saved assets, and place the two whose subject is mentioned. Keep the unrelated asset available. The first placed picture should be visible at its line. Undo should remove the batch while keeping its sources. Moving or removing the speech must change what can be placed. KRI-1754 records the stale-timing case.

## What changed on screen

- The populated library starts with the pictures and the Available / In video switch. Adding sources lives in the header. An empty library offers Photos or Files and Generate pictures directly. The importer opens on Photos and Files without another Upload button.
- Selecting pictures reveals one pinned placement action. The timeline opens on the first match. The standard Undo button removes the batch. There is no visible success message or extra button to dismiss.
- Unmatched pictures keep their selection and explain what needs attention beside the thumbnail. VoiceOver gets a result announcement. The placement list stays available through In video.
- Generate pictures has one heading. References and style preferences stay behind More options. The setup form disappears when the preview is ready. Saving a new picture selects it in Visuals. The cost notice remains beside the paid action.

## Evidence

- On a physical iPhone 13 Pro, the saved-picture fixture selected three, showed the first match in the preview, listed both placements, and restored the pictures to Available with one Undo. Save and reopen retained the placed picture and excluded the decoy. This UI check uses a fixture transport and does not call a live model.
- A small iPhone simulator checked the pinned action and placement flow in English, German and Turkish, including larger text in German and Turkish. Device chat fixtures checked that an editable video opens the accepted picture in Visuals and a view-only edit offers Save to Visuals.
- The native HTTP route test uses a real snapshot and matcher with controlled database rows. With two supported picture subjects and one decoy, a one-second source trim moves both placements by one second. Removing one spoken line leaves only the other picture. Repeating a request returns the same IDs. A superseded saved revision is rejected.
- The render fixture synthesizes audible “red circle” and “green square” over blue video. It supplies both pictures and a green circle as the decoy. The matcher passes its chosen windows to the server’s phone compiler. The production native exporter writes the MP4. The test checks audible audio, picture colors, a square corner that would be absent on the decoy, and blue frames before, between and after the windows.
- The UI, endpoint, and export checks run separately. They do not replay the original creator’s account or establish production availability. No paid generation or live model was used. The VoiceOver announcement is implemented. Listening to it with a human VoiceOver user remains unverified.

## Repeat

Run these from the task checkout on a Mac with the API environment, Xcode, FFmpeg and an available iPhone simulator. The target directory is synthetic QA media.

~~~sh
(cd src/apps/api && .venv/bin/pytest -q tests/services/test_visual_library_placement.py)
src/apps/api/.venv/bin/python scripts/ios/visual-library-placement-e2e.py /private/tmp/visuals-placement-export
TEST_RUNNER_KRIA_E2E_DIR=/private/tmp/visuals-placement-export xcodebuild test \
  -project src/apps/ios/Kria.xcodeproj -scheme Kria \
  -destination "platform=iOS Simulator,id=$SIMULATOR_ID" -parallel-testing-enabled NO \
  -only-testing:KriaTests/DevicePhotoRenderE2ETests/testSavedPicturesLandOnTheirWords \
  -only-testing:KriaUITests/OverlayGenerationUITests/testPlaceSavedPicturesFromVisualsAndUndoBatch \
  -only-testing:KriaUITests/OverlayGenerationUITests/testGermanPlacementWithLargeText \
  -only-testing:KriaUITests/OverlayGenerationUITests/testTurkishPlacementWithLargeText
~~~

The exported sample is in the output directory under `frames/spoken-shapes.mp4`.

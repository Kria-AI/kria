# Unified Visuals on iPhone

Verified on 6 December 2026 in an isolated QA build. Chat and the video editor open the same project library. A project source can appear at several times. Changing one appearance updates its own timeline item. The other appearances keep their source, timing, layout and animation.

| Check | What was exercised |
| --- | --- |
| iPhone 13 Pro, picture editing | Placed a previously generated picture, used it again, generated a replacement for the second use, and accepted the replacement. Applied a fade to one use and a slide to both, then undid the batch. After Save, termination and reopen, the timeline showed the two distinct pictures and the replacement still had its own fade. |
| iPhone 13 Pro, chat and uploads | Selected an unrelated picture first, then sent “Use my harbor photo” in project chat. Only the harbor upload was selected for placement. The phone opened the editor with that placement on its timeline and Save enabled. Opened Visuals from the editor and project chat. Typed “Make a picture of a harbor at sunrise,” reviewed the prefilled prompt, generated it, and saved it back to the library with Place enabled. Also created two pictures with separate prompts and opened an image reviewed in the editor’s chat. Checked the shared import controls and added a saved video from its local original. |
| iPhone 13 Pro, exported pixels and sound | Rendered speech with two matched pictures. Checked frames at the spoken moments, including a square corner that distinguishes the match from a decoy. A second export used two picture versions. Examined the colors during each entrance and between them, checked the audio track and retained the MP4. |
| iPhone 13 Pro, generated scenes | Changed a scene prompt from chat, then undid it. |
| iPhone simulator | Used the Photos picker to select and add a video. Checked placement at large text sizes in German and Turkish. Exported a scene after editing its words, then exported it again after changing its prompt. Frame comparisons checked the changed scene and the unchanged speaker before and after it. |
| Backend with PostgreSQL | Ran actual chat turns, review events, change polling and draft compilation. Selected library media by ID, targeted the second of two pictures for prompt review without spending, reused a visual, animated individual uses and all eligible uses, and remade one copy of a full-screen scene without changing the first. Verified that an explicitly accepted picture version can be saved when suggestion cards are off. |

These checks use synthetic media, an isolated account or fixture transport, and deterministic provider responses. The export checks use the native renderer. The UI journeys, database integration and frame comparisons are separate tests. No customer footage, paid provider requests or production services are involved. VoiceOver traits and announcements were implemented. A listening session with a VoiceOver user remains unverified.

A scene that pauses the take or occupies a montage clip retains its timing restrictions. Scene copies are full-screen covers. An imported movie can be reused, trimmed and animated where supported. Prompt regeneration applies to generated content, and image editing is offered for imported photos when enabled.

## Broader checks

The macOS backend run passed 15,504 cases and reported 14 failures. Six affected chat undo, translation or edit-scope checks. Those passed after fixes. The other eight exercise a decoder sandbox that requires Linux. They passed against PostgreSQL in a local Linux container running as an unprivileged user. The full suite was not rerun as one green invocation. A final combined run of the offline agent evaluations and chat undo, parity, translation and edit-scope checks passed 5,137 cases with 69 skips and two expected failures. The app’s English, German and Turkish string catalog, source scan and built translations passed.

## Repeating the checks

The spoken fixture and device setup are described in [the placement verification](verification.md). Prepare the media with `scripts/ios/visual-library-placement-e2e.py`. For simulator render tests pass the output directory via `TEST_RUNNER_KRIA_E2E_DIR`. For a physical phone copy that directory to `Documents/VisualLibraryRenderFixture` inside the **isolated QA app’s** container before running the two render tests.

- Run `OverlayGenerationUITests.testLibraryReuseVariationAndScopedAnimation`, `CreationUITests.testChatOpensANewPictureWithTheRequestedPrompt`, `CreationUITests.testChatUsesTheRequestedUploadAndReturnsToItsTimelinePlacement` and `CreationUITests.testChatAndEditorOpenTheSameVisualLibraryAndImportControls` in Xcode against a connected iPhone.
- Run `DevicePhotoRenderE2ETests.testSavedPicturesLandOnTheirWords` and `testTwoPictureVersionsFadeIndependentlyInTheExport`. The latter attaches the exported MP4 to the test result.
- Run `tests/kria/test_scene_chat_postgres.py`, `tests/e2e_suggestions/test_r9_place_generated_image.py` and `tests/routes/test_scene_change.py` with local test PostgreSQL and Redis. The copied-scene case runs the real rendering and replacement workflow with a replayed design.


## Returning to Visuals, crop and video trim

The inspector has a persistent back arrow. VoiceOver announces “Back to Visuals.” **Done** still closes the panel. Crop uses the selected placement’s own photo or source frame. Trim opens only for videos and slides the source window without moving the placement on the timeline. Both operations leave the library original intact.

The PostgreSQL chat journeys cropped the second of three photo placements and trimmed the second of two video placements. They checked the first use and the video’s timeline bounds. The phone Save tests cover manual crops on both images and videos in overlay and fullscreen modes. An automatically cropped text strip still reopens with its original whole-picture editing behavior.

To repeat the native output check, generate the spoken fixture above and run `DevicePhotoRenderE2ETests.testCroppedPhotoAndTrimmedVideoKeepTheirOriginalsInTheExport`. The original photo is red on the left and green on the right. The second use crops to the green half. An uploaded movie switches from red to cyan two seconds in. The second use starts at that switch. Sample the same position in all four exported placements. The isolated iPhone UI cases are `NativeVisualTrimUITests` and `OverlayGenerationUITests.testInlineImageApprovalUsesNormalVisualControlsUndoAndSavedReopen`.

On the physical iPhone 13 Pro and an iPhone simulator, the native export showed red in the original photo and green in the cropped copy at the same sample position. The original video showed red and the trimmed copy showed cyan. Both devices opened the video’s Trim and Crop controls and returned to the library. The simulator also reopened an approved photo after saving and switched a trimmed video to Fullscreen and back using Undo. The export fixture uses synthetic media.

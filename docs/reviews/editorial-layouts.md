# Editorial layouts and speech captions on iPhone

## Acceptance

A creator asked for captions about what happened at a match, less repeated styling, and a mix of regular lines, single words and occasional larger groups during real speech. Talking and Voiceover should both start with Frequent when eligible. Swiping the one-row picker or tapping either arrow must leave the selected rhythm intact. A saved edit keeps its explicit choice. Slider panels should stay independently editable.

## Existing edits on 7 December 2026

The creator selected Frequent on an existing Talking edit and expected words to appear in different positions. The first timing fix still showed every word in the same place. The acceptance check requires visibly staggered words alongside ordinary captions, including after saving and reopening.

* The iPhone replay of 65 saved lines changed 10 lines before the timing fix and 54 after it. All 336 timed words stayed in order. The native placement test initially found zero positions for a three-word highlight. It now verifies three placements, distinct sizes and a shared end time on both Talking and Voiceover edits.
* The simulator exported the opening 28 seconds on a plain background. Inspection showed a lower group at 0.3 seconds, an upper group at 8.36 seconds, a lower group at 17.9 seconds and a four-row upper group at 24.74 seconds. The full save payload contained 16 groups with 42 positioned words. The server compiled all 26 extended word holds. The footage and transcript stay private.
* Repeat with the Kria scheme, `CaptionAnimationTests` and `NativeCaptionVisualUITests/testTappingSavedFrequentRebuildsTheCaptionRows`. The simulator checks cover the picker, recovery, word order and placement. Checking faces over original footage and verifying the distributed build remain open.

## Local checks on 6 December 2026

* The Voiceover save replay failed for narrated, narrated_ready and narrated_planned before enabling the shared rhythm path. All three passed after the change. Run `pytest tests/routes/test_phone_narrated_editor_commit.py -k voiceover_caption_rhythm_through_save` from the API directory.
* `pytest tests/pipeline/test_story_context.py` rejects two lookalike source domains and rejects the result when no valid source remains. The retimed single-upload case keeps separate observation windows. The title treatment stays off subsequent research rows.
* Local AVFoundation exports used 50.7 seconds of recorded speech at 1080 × 1920 with H.264 video and AAC audio. The Talking and isolated narration versions retained 137 spoken words across 87 and 83 cues respectively. The three reviewed Talking rhythms produced 52, 64 and 87 cues. The native save round trip retained the 19 placement overrides. The source footage and exports remain private.
* For a repeat on a simulator, run the Kria scheme with CaptionAnimationTests, SlidePostOnDeviceRenderTests, NativeCaptionVisualUITests/testTimedCaptionDisplayChoices, NativeCaptionVisualUITests/testCaptionSwitchesAndDisplayAtLargestTextSize and SlidePostUITests/testLayoutSurvivesSavingAndReopeningThePanelEditor. Check both ends of the strip, selection after reopening and the two-panel saved layout.
* The renderer fixture run used the cached local production image with current sources, assets and fixtures mounted read-only. All 266 fixtures passed. A fresh Docker build ran out of space.

This evidence covers local replay, simulator output and privately reviewed media. It does not establish production rollout or a physical-device release. See the [rollout checks](../runbooks/editorial-layouts.md) for the feature gates.

# Live timeline preview on iPhone

The creator needs to see where to stop during a drag or flick. The preview should advance while the finger moves, follow reversals and settle on the selected frame. Visual blocks should show the source at successive points in time. Sound should show peaks, and text should stay readable. This extends the timeline gestures from KRI-1410.

## What was checked

On 8 December 2026 the iPhone 17 simulator ran 22 focused native tests and 13 UI tests successfully. The tests exercise the native editor and its composition. No planner, export setting or server response changed.

- In `NativePreviewImageRequestTests/testContinuousScrubPublishesProgressAndSettlesAtTheReversedTarget`, a delayed frame at 1 second appeared while 1.2 seconds was queued. Reversing to 0.8 seconds rejected the obsolete 1.2-second frame. A late 0.81-second response could not replace the exact 0.8-second result.
- In `NativeEditorInspectorUITests/testSlowTimelineScrubPausesPlaybackAndDisplaysMatchingClip`, the first and second strip cells sampled red and blue respectively. Scrubbing paused playback and the settled preview matched the time through the cuts and end card. The checks compare color channels, so swapping the sources while preserving block widths would fail.
- `NativeSceneSegmentUITests` showed two distinct inserted scenes over the paused recording. Undo closed each gap. The gesture checks covered glide, zoom, selecting, trimming, swiping across text without selecting it, and reordering a clip with one undo.
- Visual inspection covered the original audio lane using a pulsing audio fixture and a separate overlay strip with the opening scene. Missing media can leave a labeled or colored block. Carousel images depend on a current render.

Reproduce with the Kria scheme on a booted iPhone simulator after generating the project. Pass these filters to `xcodebuild test` for the core cases.

```
-only-testing:KriaTests/NativePreviewImageRequestTests
-only-testing:KriaUITests/NativeEditorInspectorUITests/testSlowTimelineScrubPausesPlaybackAndDisplaysMatchingClip
-only-testing:KriaUITests/NativeSceneSegmentUITests
```

## Phone sample

A temporary development build on an iPhone 13 Pro drove the editor with a bundled video and text overlay at up to 60 requests per second for 3.6 seconds per pass. A display-link callback counted distinct preview images and matched their timestamps to requests. This measures frame availability in the app. It excludes finger input and display scanout.

| Repeat | Intermediate frames with exact seeks | Intermediate frames while scrubbing | Updates/s | 95th percentile delay |
| --- | ---: | ---: | ---: | ---: |
| 1 | 0 | 84 | 23.3 | 80.2 ms |
| 2 | 0 | 79 | 21.9 | 85.6 ms |
| 3 | 0 | 80 | 22.2 | 83.8 ms |
| 4 | 0 | 79 | 21.1 | 90.3 ms |

All four complete repeat pairs met the 20 updates/s and 100 ms targets. One of five earlier passes fell to 15.8 updates/s and 150.4 ms. These are sample measurements on one device and project. The final block-tap adjustment was verified in the simulator.

The broader iOS unit run reported 3,860 tests with 48 skips and zero failures. The separate legacy timeline command passed 53 Jest tests, then Playwright timed out waiting 180 seconds for its web server. No browser investigation was performed.

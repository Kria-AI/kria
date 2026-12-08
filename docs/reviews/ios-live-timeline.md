# Live timeline preview on iPhone

The creator needs to see where to stop during a drag or flick. The preview should advance while the finger moves, follow reversals and settle on the selected frame. Visual blocks should show the source at successive points in time. Sound should show peaks, and text should stay readable. This extends the timeline gestures from KRI-1410.

## What was checked

On 8 December 2026 the iPhone 17 simulator ran 22 focused native tests and 13 UI tests successfully. The tests exercise the native editor and its composition. No planner, export setting or server response changed.

- In `NativePreviewImageRequestTests/testContinuousScrubPublishesProgressAndSettlesAtTheReversedTarget`, a delayed frame at 1 second appeared while 1.2 seconds was queued. Reversing to 0.8 seconds rejected the obsolete 1.2-second frame. A late drag frame could not replace the exact 0.8-second result. KRI-1788 (below) updated this test for drag lanes.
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

## KRI-1788: warm thumbnails and a preview that tracks the drag

Two problems were measured before any code changed: timeline thumbnails reloaded or arrived blank, and the preview trailed the finger.

Thumbnails had two causes:

- A tile that scrolled back into view was recreated with empty state. It stayed blank for at least one frame even when its picture was already decoded.
- Tiles were requested only once they were on screen.

The fix:

- Decoded tiles go into a store that a view can read synchronously. The store is capped at 32 MB, evicts the least recently used tiles, empties on a memory warning, and drops a file's tiles when the file changes on disk.
- A single decoder serves a priority queue. On-screen tiles come before nearby ones, and a tile that leaves the screen withdraws its request.
- Clips and tiles mount within 0.75 of a screen width beyond each edge, so they decode before they scroll in.

The preview kept one exact render in flight. Every shown frame trailed the finger by a whole decode. After a reversal, the old direction's frame finished before the new direction could start. The fix:

- A drag renders composition frames on two lanes with their own generators.
- Each lane renders the frame where the finger will be when the render lands. The finger's own frame is the fallback, so a stop or a reversal always gets that frame on the other lane.
- Rendered frames are kept per composition, bounded at 24 MB, so a reversal or return trip shows them at once.
- A frame is shown only if it moves the picture toward the finger.
- Releasing keeps the lane rendering the finger's frame and cancels the rest. The exact full-size still then lands and acknowledges pending edits, as before.

### Measurements (iPhone 17 simulator, not a phone)

`KriaTests/TimelineScrubFollowTests` drives a compiled draft through `LivePreviewComposition` and the production frame renderer. It identifies every shown frame from blocks drawn into the footage. `KriaTests/TimelineThumbnailWarmthTests` hosts the production artwork view and samples every visible tile on each frame. Light media is 540×960 H.264. Heavy media (`KRIA_TIMELINE_BENCH=1`) is 1080×1920 HEVC, 12 Mbps, with a keyframe each second. Each scrub cell shows the pass without thumbnails, then the pass with them loading.

| Scrub | Before, light | After, light | Before, heavy | After, heavy |
| --- | ---: | ---: | ---: | ---: |
| Input to frame, p50 | 41 / 43 ms | 0 / 0 ms | 100 / 106 ms | 0 / 17 ms |
| Input to frame, p95 | 73 / 77 ms | 36 / 29 ms | 174 / 205 ms | 89 / 94 ms |
| Longest stall | 106 / 84 ms | 82 / 72 ms | 146 / 194 ms | 152 / 120 ms |
| Reversal to new direction | 63–138 ms | 16–35 ms | 187–332 ms | 16–139 ms |
| Frames moving away from the finger | 1 / 0 | 0 / 0 | 4 / 0 | 0 / 0 |
| Back-and-forth legs with no new frame | 0 / 0 | 0 / 0 | 0 / 1 | 0 / 0 |
| Updates per second | 31 / 30 | 39 / 39 | 13 / 12 | 27 / 25 |
| Release to exact frame at the cut | 41 / 31 ms | 30 / 58 ms | 54 / 119 ms | 57 / 71 ms |

| Thumbnails | Before, light | After, light | Before, heavy | After, heavy |
| --- | ---: | ---: | ---: | ---: |
| Warm tiles blank on return | 6 of 32 | 0 of 32 | 3 of 50 | 0 of 76 |
| Blank tiles entering during a steady scroll | 0 of 18 | 0 of 18 | 2 of 43 | 0 of 43 |
| Blank tiles entering during a 30 s/s flick | 8 of 17 | 0 of 17 | 45 of 45 | 24 of 45 |
| Reload flashes / duplicate decodes | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Blank tile-frames on screen | 25 | 7 | 468 | 168 |
| Cold open until every visible tile shows | 106 ms | 85 ms | 403 ms | 341 ms |

The old code fails both new tests with heavy media. It moves the preview away from the finger, leaves a back-and-forth leg with no new frame, shows blank tiles on return and leaves tiles blank during a steady scroll. The new code passes both. The issue's gate (p95 ≤ 50 ms) applies to a phone. The light-media p95 of 29–36 ms meets it on the simulator. The heavy-media p95 was 88–97 ms over two runs and is bound by decode time. In the repeat run, the p95 for each part of the gesture was 92–105 ms for the slow drag, 88–97 ms for the flick, 103–124 ms for the back-and-forth, 55–71 ms for the slow drag back and 36–46 ms for the quick turn. Each simulator HEVC render takes about that long, so the two lanes render fewer frames per second than the finger crosses. A 30 s/s flick into tiles never seen before still outruns a single thumbnail decoder.

Reproduce (the `-only-testing` filters go to `xcodebuild test`; set `TEST_RUNNER_KRIA_TIMELINE_BENCH=1` for heavy media):

```
-only-testing:KriaTests/TimelineScrubFollowTests
-only-testing:KriaTests/TimelineThumbnailWarmthTests
-only-testing:KriaTests/NativePreviewImageRequestTests
```

Each test prints one JSON line (`KRI1788-SCRUB`, `KRI1788-THUMBS`) and attaches it to the result bundle. `TEST_RUNNER_KRIA_TIMELINE_GATE=1` also asserts the 50 ms p95.

The scrub test first measures what one reversal costs the machine: a lane-sized render cancelled mid-decode, then a render elsewhere on the same generator. A back-and-forth leg must show a new frame only if it lasts at least two of these. On this Mac the cut-off is 82–85 ms, so all six 200 ms legs are checked. A GitHub macOS runner took about a second for the first turn after the flick, which no scheduling can beat. The frame-identity rules apply everywhere: no frame moves away from the finger, and release lands on the exact frame.

### Not measured

No physical iPhone was available. Phone decode speed, hardware HEVC, thermal state and display scanout are unmeasured. A phone check should compare this build with build 2213, side by side, on the same project.

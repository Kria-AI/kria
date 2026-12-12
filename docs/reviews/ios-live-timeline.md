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

### Review follow-up (11 December): in-order scrub reads and a background tile plan

Review on 8 and 11 December held the PR because heavy media still missed the scrub target (p95 ≤ 50 ms) and a fast cold scroll showed blank tiles. The failure modes were written down first, at the top of each test file:

- A slow drag still pays a decode from the keyframe for every frame.
- A read for the old direction delays the new one after a turn.
- Reads restart on every sample during a fast drag and never deliver.
- Reads evict frames a turn needs, or the still cache passes its budget.
- A late frame for an old composition or position reaches the screen.
- A read at release delays or replaces the exact still.
- A 30 s/s flick into footage never shown outruns a decoder that only sees tiles near the screen.
- Background tile decoding delays a visible tile, evicts a picture a tile already showed, decodes twice, or refills the store right after a memory warning.

Measured costs on this Mac, heavy media: an image generator decodes from the keyframe for every request, about 60 ms a frame, with no reuse between calls, and two to four generators together reach about 20 frames a second. An `AVAssetReader` through the editor's compositor needs about 100 ms to start, then about 5 ms a frame.

What changed:

- **Scrub reads.** `ScrubFrameReader` reads composition frames in order through the editor's compositor and scales them to the lane size. During a drag it keeps 24 frames ahead of the finger and 12 behind it read, in chunks of 15. While paused, it reads the frames around the paused frame. Reads stop when the finger moves faster than 150 frames a second, and the two lanes cover that, now aiming up to 45 frames ahead. After a turn, a read for the old direction gives way. The still cache is 48 MB and evicts the frame farthest from the finger. The exact still at release is unchanged and still lands last.
- **Tile plan.** `NativeTimelineTilePrefetch` lists every tile of the lane at the current zoom, nearest the playhead first. The loader decodes them one at a time, only while no visible or nearby tile waits, and only up to three quarters of the store's 32 MB. A memory warning drops the plan. Tiles and the plan use one layout (`NativeTimelineArtwork.TileRow`), so they ask for the same pictures.
- **Tests.** The warmth test now asserts 0 blank tiles entering the 30 s/s flick. It also reports a flick made 0.8 s after opening. The scrub test now:
  - asserts that every back-and-forth leg shows a new frame;
  - reports how far the screen is from the finger, sampled every 2 ms;
  - reports the time from each turn to the finger's frame;
  - lists each input over 50 ms;
  - counts the settled frame as on screen when the drag begins. Before this, the first input of every run counted as slow, although its frame was already showing.

Heavy media, this build (merged with `main` at `0f883aa50`), three runs. Each cell gives the pass without thumbnails, then the pass with thumbnails loading:

| Scrub, heavy | Previous head `98269a823` | Run 1 | Run 2 | Run 3 |
| --- | ---: | ---: | ---: | ---: |
| Input to frame, p95, whole gesture | 89 / 94 ms | 45 / 42 ms | 53 / 41 ms | 38 / 41 ms |
| p95, flick (13.7 s/s) | 88–97 ms | 107 / 91 ms | 89 / 65 ms | 92 / 77 ms |
| p95, back-and-forth (4 s/s, 0.2 s legs) | 103–124 ms | 71 / 54 ms | 55 / 56 ms | 55 / 60 ms |
| p95, slow drag, slow drag back, quick turn | 36–105 ms | 0–19 ms | 0 ms | 0 ms |
| Screen to finger, p95 (frames) | not measured | 8 / 9 | 10 / 7 | 5 / 6 |
| Turn to the finger's frame | not measured | 16–36 ms | 12–36 ms | 19–55 ms |
| Legs with no new frame / frames moving away | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Updates per second | 27 / 25 | 36 / 37 | 38 / 37 | 36 / 37 |
| Release to exact frame at the cut | 57 / 71 ms | 75 / 54 ms | 53 / 60 ms | 55 / 48 ms |

Light media on this build: p95 8 / 9 ms (was 36 / 29), flick 42 / 36 ms, no input over 50 ms.

With reads switched off (`KRIA_SCRUB_READS=0`), the same build gets p95 64 / 86 ms. The slow drag is 66 / 79 ms and the back-and-forth 75 / 105 ms. Turns take 19–132 ms to reach the finger's frame. Lanes-only still differs from the previous head: it has the 48 MB cache, farthest-first eviction and the 45-frame lead. Most of the gain comes from the reads.

| Thumbnails | Previous head, heavy | This build, heavy | This build, light |
| --- | ---: | ---: | ---: |
| Blank tiles entering a 30 s/s flick | 24 of 45 | 0 of 45 | 0 of 17 |
| Blank tiles entering a steady scroll | 0 of 43 | 0 of 43 | 0 of 18 |
| Warm tiles blank on return | 0 of 76 | 0 of 84 | 0 of 32 |
| Reload flashes / duplicate decodes | 0 / 0 | 0 / 0 | 0 / 0 |
| Blank tiles entering a flick 0.8 s after opening | not measured | 46 of 88 | 0 of 35 |
| Opening: until every visible tile shows | 341 ms | 262 ms | 68 ms |

Still above target on the simulator:

- **Flick.** The flick's own p95 is 65–107 ms. At 411 frames a second, every frame is a fresh generator render of about 60 ms, and reads cannot keep up.
- **Back-and-forth right after the flick.** Its p95 is 54–71 ms. Inputs over 50 ms cluster in the first 100 ms after the flick ends. Lanes still hold renders aimed for the flick, and a read needs about 100 ms before its first frame.
- **Whole gesture.** One pass in six was over 50 ms (53 ms).
- **Thumbnails right after opening.** On a heavy 12-clip lane, the background plan needs about 4 s, at about 50 ms a tile. A flick in that window still meets blank tiles. On light media, the plan finishes before the flick.
- **Opening.** The first visible tiles stay blank until their first decode: 262 ms on heavy media, 68 ms on light.

Saved reports: [`kri-1788-timeline-evidence/`](kri-1788-timeline-evidence/). These are the JSON lines each test prints. To reproduce, set `TEST_RUNNER_KRIA_TIMELINE_BENCH=1` for heavy media. Set `TEST_RUNNER_KRIA_SCRUB_READS=0` for lanes only.

### Second review follow-up (12 December): keyframe-aimed lanes and borrowed tile pictures

Review on 11 December kept the hold. The fast flick was 65–107 ms and the turns right after it 54–71 ms, against 50 ms. A flick 0.8 s after opening met 46 of 88 blank tiles. Review also asked for the same timing rule before and after, and pointed out that no blanks after the background pass is not the same as no blanks on open. This round's failure modes are at the top of both test files.

What changed:

- **Keyframe-aimed lanes.** When the edit changes, the session reads where each source's keyframes land on the timeline (`AVSampleCursor` over the composition's segments, off the main thread). A keyframe renders in one decode step, about 55–60% of the cost of a frame in the middle of a group. When the finger moves faster than reads can follow, a lane renders the next keyframe the finger will reach before anything else. A third lane renders only keyframes during a flick. At the start of a drag, it renders the keyframe nearest the finger once, so the flick does not pay for its decoder setup.
- **Turns after a flick.** A lane aimed more than three render leads ahead of the finger is cancelled once the finger slows. A sudden speed-up resets the smoothed velocity at once instead of averaging it in. The in-flight read is kept when a flick starts. A version that cancelled it, before the warm-up existed, measured 121–152 ms for the flick.
- **Borrowed tile pictures.** Until a tile's own picture decodes, it shows the decoded picture of the same file nearest in time (`TimelineThumbnailStore.nearest(to:)`), never another file's. The background pass decodes one picture per file first, nearest the playhead, then every tile. When a file changes on disk its pictures are dropped, so nothing stale is borrowed.
- **Tests.** The warmth test asserts 0 blank tiles entering a flick 0.8 s after opening. It reports how many tiles showed a borrowed picture first. With `KRIA_TIMELINE_GATE=1`, the scrub test also asserts the flick and the back-and-forth right after it, each at p95 ≤ 50 ms.

Same timing rule before and after: the previous head `98269a823` was built with today's test files, so the paused frame already on screen counts as shown in both. Runs alternated old, new, old, new… on the same simulator, with a load average of 6–8. Each cell gives the pass without thumbnails, then the pass with thumbnails loading.

| Scrub, heavy (3 alternating runs each) | Previous head `98269a823` | This build |
| --- | ---: | ---: |
| Input to frame, p95, whole gesture | 67–76 / 81–90 ms | 27–52 / 32–36 ms |
| p95, flick (13.7 s/s, 411 frames/s) | 86–93 / 92–103 ms | 54–72 / 54–73 ms |
| p95, back-and-forth right after the flick | 72–106 / 91–124 ms | 34–146 / 19–29 ms |
| p95, slow drag | 49–59 / 65–89 ms | 0–17 / 0–6 ms |
| p95, slow drag back, quick turn | 35–54 / 19–37 ms | 0 / 0 ms |
| Inputs over 50 ms, per pass (of about 290) | 30–43 / 37–52 | 5–16 / 5–10 |
| Screen to finger, p95 (frames) | 14–15 / 15–21 | 4–7 / 4–6 |
| Legs with no new frame / frames moving away | 0 / 0 | 0 / 0 |
| Updates per second | 26–30 / 25–28 | 36–39 / 38–39 |
| Release to exact frame at the cut | 51–52 / 53–54 ms | 50–69 / 50–55 ms |

Over five runs of this build (ten passes), the flick p95 was 54–73 ms in every pass. The back-and-forth after it was 19–36 ms in eight passes. Two passes without thumbnails each had one hold mid back-and-forth (128 and 200 ms, near frame 320). The previous head shows the same hold (124 ms). Without the keyframe-only lane, three runs gave the same flick (53–73 ms) but a slower back-and-forth (35–55 ms), so the lane stays. A sixth run with `KRIA_TIMELINE_GATE=1` failed only on the flick (55 ms without thumbnails, 49 ms with them); the back-and-forth after it was 22 / 25 ms.

| Thumbnails, heavy 12-clip lane | Previous head | This build |
| --- | ---: | ---: |
| Blank tiles entering a 30 s/s flick | 25 of 45 | 0 of 45 |
| Blank tiles entering a flick 0.8 s after opening | 67 of 88 | 0 of 88 (47 borrowed first) |
| Blank tiles entering a reverse scroll | 7 of 8 | none (all 46 already warm) |
| Warm tiles blank on return / steady-scroll blanks | 0 / 0 | 0 / 0 |
| Blank tile frames over the whole run | 169 | 24 |
| Reload flashes / duplicate decodes | 0 / 0 | 0 / 0 |
| Opening: visible tiles blank until the first decode | 253 ms | 254 ms |

Light media on this build (the focused test run): p95 18 / 18 ms; flick 37 / 40 ms; back-and-forth 18 / 18 ms; no input over 50 ms. Thumbnails: 0 blank tiles anywhere, including 0 of 35 entering a flick 0.8 s after opening. Opening leaves visible tiles blank for 73 ms.

CI found a real fault on its slower simulator, where the previous head already measured 274 / 130 ms p95. With thumbnails loading, the preview showed no new frame for 1.5 s after the flick: four back-and-forth legs had none (`1212-scrub-light-ci-659bca933.json`). Lanes skipped every frame an in-order read had not yet delivered, even after the read had slowed to a crawl. Now a lane gives way to a read only while the read is still delivering and will reach the frame before a lane render would. The same run also failed the preview request test: the keyframe lane's generator, made on the drag's first sample, stretched a burst of samples past 4 ms, so it read as a fast move. That generator is now made the first time there is a keyframe to render. After both fixes, the focused tests passed (98 of 98) on this Mac under a load average of 32. Two heavy runs measured whole gesture 22–36 ms, flick 54–73 ms and back-and-forth 19–53 ms (`1212-scrub-heavy-ci-fix-run*.json`).

Still above target on the simulator:

- **Flick: 54–73 ms against 50.** In every pass, 3–7 of the flick's 21 inputs are over 50 ms. Their frames repeat every 30 frames (224, 247, 254, then 277, 284, then 307, 314), the keyframe spacing of this media. At 411 frames a second, a keyframe passes every 73 ms. Any frame between two keyframes is a decode from the keyframe through the editor's compositor, about 60 ms. Two or three generators together deliver about 20 frames a second. So frames land about every 70 ms, and with these decoders no lane plan gets under 50.
- **Opening: zero blanks on open is not met.** A clip never decoded has no picture to borrow. Its visible tiles stay blank until the first decode: 254 ms on heavy media. Borrowing only removes blanks after each file's first picture.

What would meet them (not in this PR):

- A small scrub copy of each clip with a short keyframe interval, written at import and used only while the finger outruns reads. Every frame would cost about a keyframe at a fraction of the size.
- A picture that exists before any decode: the Photos library's own thumbnail for library clips, or a poster saved at import.

Saved reports: `1212-*` in [`kri-1788-timeline-evidence/`](kri-1788-timeline-evidence/).

### Not measured

No physical iPhone was available. Phone decode speed, hardware HEVC, thermal state and display scanout are unmeasured. A phone check should compare this build with build 2213, side by side, on the same project.

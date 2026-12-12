# KRI-1788: timeline thumbnails on their own (split from #2738)

Review of #2738 (12 December) asked for the thumbnail part to ship alone, without the live-preview changes, and to be
measured again on its own: warm return, a flick 0.8 s after opening, and the preview while thumbnails load. The
combined branch's results do not count for this branch.

## What this branch contains

- `KriaSourceWindowEditor.swift`: the thumbnail loader and `TimelineThumbnailStore`. One decoder works a queue (tiles on
  screen, then tiles just past the edge, then a background plan of the whole lane). Decoded tiles stay in a 32 MB
  store that a tile reads on its first frame. A tile with no picture yet borrows the nearest decoded picture of the
  same file.
- `NativeTimelineContent.swift`: tiles mount 0.75 of a screen width past each edge; `NativeTimelineTilePrefetch` plans
  every tile of the lane, one picture per file first.
- `NativeEditorMediaViews.swift`: the mini strip mounts artwork with that margin and runs the prefetch.
- `NativeEditorSession.swift`: only the media-change hunk. Building the timeline content drops the pictures of any file
  whose size or date changed on disk.

`ScrubFrameReader`, the scrub lanes and every other preview change stay on #2738.

## Media replaced while a tile decodes

The editor treats a file whose size or date changed as rewritten (`forgetChanged`), so a file can change under a decode
that is already running. Before this branch's fix, that decode finished afterwards, handed the old picture to the tile
waiting on it and put it back into the store. `TimelineThumbnailReplaceTests` holds a decode after it read the old
file, rewrites the file, then lets the decode finish:

- Red on the branch without the fix: the waiting tile got the old footage (clip 1 instead of 2), and the store had no
  new picture.
- Green with the fix: each file has a generation that `forgetChanged` raises. A picture decoded under an older
  generation is refused, the tile's request is decoded again through a new decoder, and the store holds the new
  footage.

## Measurements (12 December)

iPhone 17 Pro simulator (iOS 26.5), arm64 build. Heavy media is 1080×1920 HEVC at 12 Mbps with a keyframe every
second (`KRIA_TIMELINE_BENCH=1`). "Before" is `origin/main` at `c2d666cb8`, "after" is this branch. Both ran the same
harness with the same rules, taking turns, three rounds each. The machine was shared with other sessions (load average
5–42), so single numbers vary; compare ranges.

The harness patches are in the evidence folder. `1212-split-harness-before.patch` applies to `main`: it adds the
benchmark media, a lane that mounts on-screen clips only (as `main` does), and the two measure-only tests.
`1212-split-harness-after.patch` adds the same two measure-only tests to this branch. In both, the flick-after-open pass
uses fresh copies of the clips at new paths, so nothing is decoded yet on either loader.

### Thumbnails (12 clips: video, photo, looping short clip; 60 s of timeline)

| | Before (`main`) | After (this branch) |
| --- | ---: | ---: |
| Warm return: tiles already shown that come back blank | 3, 5 and 8 of 64 | 0 of 84 in all three |
| Flick 0.8 s after opening: tiles blank when they enter | 81, 81 and 82 of 88 | 0 of 88 (47–54 showing a borrowed picture) |
| Flick into footage not yet shown (mid-session) | 44 of 45 | 0 of 45 |
| Steady scroll: tiles blank when they enter | 0–2 of 43 | 0 of 43 |
| Blank tile-frames on screen, whole pass | 330–358 | 25–33 |
| Tiles flashing blank while on screen | 0 | 0 |
| Opening: all visible tiles filled after | 325–372 ms | 271–361 ms |
| Same picture decoded twice | n/a | 0 |

Opening still starts blank: the first frame has 5 of 5 visible tiles blank on both branches, because no picture of
any clip exists before the first decode. "No blank tiles on open" is a follow-up criterion on KRI-1788 and is not met
here.

### Preview while thumbnails load (6 heavy clips; `main`'s preview code on both branches)

Input-to-frame is the time from a finger move to the first frame on screen that matches it. Each cell is the pass
without a thumbnail lane, then the pass with the lane loading at the same time.

| Input-to-frame | Before (`main`) | After (this branch) |
| --- | ---: | ---: |
| p95, round 1 | 164 / 165 ms | 164 / 161 ms |
| p95, round 2 | 288 / 195 ms | 167 / 170 ms |
| p95, round 3 | 177 / 212 ms | 170 / 180 ms |
| p50 | 93–123 ms | 94–102 ms |
| Preview updates per second | 11.1–14.0 | 13.0–13.9 |

The new loader decodes more in the background (73 planned tiles per pass), and the preview is no slower for it:
with the lane loading, p95 moved by −3 to +10 ms on this branch, against −93 to +35 ms of noise on `main`. These
are `main`'s preview numbers (about 165 ms p95 on heavy media); faster preview tracking is #2738's work.

## Checks

- `TimelineThumbnailWarmthTests` and `TimelineThumbnailReplaceTests` pass (default media). The heavy measure-only pass
  has no warm misses, flashes, duplicate decodes, or blank tiles on a steady scroll, a flick, or a flick 0.8 s after
  opening, so the heavy configuration of the warmth test would pass too.
- Focused suites: `TimelineThumbnailWarmthTests`, `TimelineThumbnailReplaceTests`, `NativeEditorMediaViewTests`,
  `NativePreviewImageRequestTests`, `NativeEditorRenderCompilerTests`: 119 tests, 1 failure. The failure
  (`testMoreCuesThanTheEngineCapIsANamedPermanentFailure`) fails the same way on `main` on this simulator.

## Still open on KRI-1788

- A heavy-media flick at ≤ 50 ms input-to-frame (preview; #2738).
- No blank tiles on open: a picture that exists before any decode (the Photos thumbnail or a poster saved at import).
- A phone check on TestFlight after merge.

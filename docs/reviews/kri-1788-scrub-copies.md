# KRI-1788: scrub copies for the heavy fast flick

Tadic's third review of #2738 (13 December) kept two bars: a heavy fast flick, and the turns after it, at ≤50 ms p95 from
finger to frame. He also asked for three things:

- confirm that release settles to the exact original frame;
- report storage and import cost per minute of footage;
- note that neither result replaces the iPhone check.

On the heavy media, a decodable frame comes about every 73 ms at flick speed, and the frames in between cost about
60 ms each. No lane schedule over the originals gets under 50 ms. A drag therefore renders from a small copy of each
clip, written when the clip is imported.

## What this branch adds

- `TimelineScrubCopies.swift` (new):
  - `TimelineScrubCopyWriter` writes the copy: H.264, 640 px on the long side, aspect-fill, a key frame every fourth
    frame, no frame reordering, 1.5 Mbps.
  - `TimelineScrubCopies` (an actor) keeps one copy per clip in a `.scrub-copies` folder next to the clip. A project's
    copies are therefore removed with its media. The folder is excluded from backup.
  - Each copy's name carries the clip's file name, size and modification date in ms, so a clip replaced in place
    never finds the old clip's copy.
  - Copies are written under a temporary name and renamed when complete. Writes run one at a time.
  - Every write sweeps two kinds of copy from the folder:
    - copies whose clip is gone or changed;
    - partial files no write is still making.
  - At each launch, a background sweep runs the same cleanup over every copies folder under the projects folder and
    the caches. So a clip deleted with no later copy in its folder (retention, library removal, a download-cache
    eviction) loses its copy too, as does a partial left by a killed write.
  - Copies start at time zero, so every frame keeps its original's time even when the clip's frames start late.
  - No copy is written below 2 GB of free space.
  - `copy(for:)` is two file checks, safe from the main thread.
- `KriaApp.swift`: starts the launch sweep in a detached background task.
- `BackgroundUploads.swift`: after import keeps a clip's original (`SourceAssetStore.bind`, both paths), the copy is
  queued in a detached utility task, off the upload path.
- `NativeEditorSources.swift`: when the editor resolves a clip without a copy, the copy is queued in the background.
  This covers server downloads and clips imported before this change.
- `NativeEditorSession.swift`:
  - The drag lanes, the keyframe lane and `ScrubFrameReader` read a second composition. It is built from the live
    preview's recipe, with each clip that has a copy swapped for its copy. Asset ids, timing and the branding stay the
    same.
  - That recipe has no sound: its audio tracks are dropped and music ducking is off. A clip whose speech also plays on
    the clip-audio lane (KRI-282) names the same file as its picture, so the copy (which has no sound) can be swapped in
    there too. The song and narration files are never swapped.
  - The engine aspect-fills each source onto the canvas from its own natural size. Media position and scale are in
    canvas units, so a smaller copy frames identically.
  - The drag composition is keyed to the live composition it stands in for. It is rebuilt when the preview changes, and
    at drag start when there are copies it does not cover yet.
  - Until it is ready, a drag reads the originals, as before.
  - A drag already in progress moves its lanes and read onto the copies once the composition lands.
  - The exact still shown on release always renders from the originals.
  - A drag composition that fails to build is recorded in the preview diagnostics (`scrub-copies-unavailable`, with the
    error type) and is not retried until the preview or its copies change. Drags then stay on the originals.

## Failure modes written before the code

`TimelineScrubCopiesTests` (one test each unless noted):

- Storage: a copy is a large share of its original, or copies pile up after their media is gone. Covered by the size
  bound, the removed-file test, the replaced-file test and the launch-sweep test (below).
- Import time: many clips encode at once. Writes are serialized.
- A copy's timing differs from its original, so a drag shows a neighbouring frame. Frame identity is checked at four
  times; the duration matches. A clip whose frames start 0.5 s late, behind an empty edit, is checked at three times.
- Media replaced in place: the old file's copy is shown for the new file.
- Media removed: its copy stays on the phone, including when no other copy is ever written in its folder.
- A clip that is not fully local (still downloading, truncated) or is not a video: the write fails half-way and leaves
  a broken copy that is used.
- The app is killed mid-write: a partial copy is used later, or stays on disk.

Self-review (`/code-review`, 14 December) added two cases, each with a test written first:
- A removed clip's copy, and a partial from a killed write, went only when another copy was later written in the same
  folder. `testCopiesOfRemovedClipsGoAtTheLaunchSweepWithoutAnotherWrite` failed before the launch sweep (both files
  still there) and passes with it.
- The writer started each copy at its track's start time, which would move every frame earlier for a track starting
  after zero. This could not be reproduced here: a clip whose frames start 0.5 s late, behind an empty edit, still
  reports a track starting at zero. `testACopyOfAClipWhoseFramesStartLateShowsTheSameFramesAtTheSameTimes` passes both
  before and after. Copies now start at zero, which leaves every frame at its own time in all cases.
- Also from the review: when copies arrive mid-drag, renders still running on the originals are cancelled, so the
  copies' frames are not queued behind them.
- Low disk: copies are written when the phone is nearly full.
- Copies go into the creator's iCloud backup.
- An HDR clip (an iPhone's default recording) is copied with other colours, so a drag looks different from the frame
  on release. Both an HDR and an SDR clip's copy must stay within 12 (mean per channel, 0–255) of their originals, each
  drawn as the preview draws it (BT.709). Copies in the right colours differ by 4.5–7.2, and tagging the copies BT.709
  explicitly gives the same (the encoder converts). A copy whose colour tag is wrong differs by 38–40
  (`1214-scrub-hdr-colour.txt`).

A copy write that can never finish (KRI-1788 CI, 14 December). The first CI run that got a Mac stopped in
`testDragsReadTheCopiesWhenAClipsSpeechAlsoPlaysOverAnotherClip` for 90 minutes until the job's 2.5-hour limit.
The same test passes here in about a second, also after the whole unit suite (1,300 tests, about 350 copies queued by
other tests, all finished; the log lines used for this were removed). What CI does show: the copy tests that use a
store of their own passed, and the first test to use the shared store (behind every copy other tests had queued) never
finished. Cases, written down before the change:
- The writer fails or is cancelled part-way (an encoder error, for example). The copy waited for a call that never
  comes again: `requestMediaDataWhenReady` does not call its block after the writer stops. Every later copy, in the
  app and in the tests, then waits behind it. `testAWriteWhoseWriterStopsPartWayEndsWithNoCopyAndTheNextCopyIsStillWritten`
  stops the writer from another thread after ten frames: before the change it did not end within 30 s
  (`1214-scrub-stopped-writer.txt`); with it, it ends with no copy and the next copy is written. The copy now checks
  the writer itself between frames instead of waiting to be called.
- The writer neither fails nor takes frames. A write with no frame taken for 20 s ends with no copy. Not reproduced.
- The clip's folder, or the copies folder, is deleted while a copy is written (a project deleted mid-import, a test's
  clean-up). Two tests delete each part-way: both ended with no copy and with the next copy written, before and after
  the change. Neither caused the CI stop.
- A drag test waits behind other tests' copies, or stops the suite when a step never ends. The drag tests now use a
  store of their own, and each slow step (making a clip with sound, its copy, the editor over the copies) fails the
  test after 3 minutes, naming the step, instead of holding up the job.

`TimelineScrubFollowTests` (drag side):

- A copy not ready: drags wait or show nothing. The originals are used until the composition over the copies exists.
- An edit plays a clip's speech over another clip (the clip-audio lane names the clip's own file). The copies have no
  sound, so the drag composition fails to build and drags quietly stay on the originals.
  `testDragsReadTheCopiesWhenAClipsSpeechAlsoPlaysOverAnotherClip` uses clips with a sound track. Before the fix it
  failed (drags stayed on the originals); with it, it passes (`1214-scrub-speech-lane.txt`).
- Release shows the copy's frame instead of the original's. The still shown after release is compared pixel by pixel
  with the same frame rendered fresh from the original composition, and from the copies' composition for contrast.

## Copy settings (heavy media, gate on, one run each)

Measured on 13 December with copies written in the test (`1214-scrub-copy-settings.tsv`):

| Copy | Flick p95 | Back-and-forth p95 | Size per minute |
| --- | --- | --- | --- |
| Every frame a key frame, 2 Mbps | 19–36 ms | 18 ms | 34 MB |
| Every frame a key frame, 1.5 Mbps | 21–23 ms | 17–18 ms | 34 MB (the bitrate is not honoured) |
| Key frame every 4th, 1.5 Mbps (chosen) | 30–38 ms | 16–19 ms | 13.8 MB |
| Key frame every 8th, 1 Mbps | 27–38 ms | 17–18 ms | 9.2 MB |

All four held the bar here. The setting chosen keeps any drag frame within four decodes of a key frame, which leaves
headroom for slower phones than this Mac, at 40% of the all-key-frame size. Every eighth frame at 1 Mbps is the next
step down if storage matters more than headroom.

## Old vs new under the gate (heavy media, alternating, 14 December)

Old is #2738's head `1f9421f55` without copies; new is this change. Same heavy media (6 clips × 6 s, 1080x1920 HEVC,
12 Mbps, one key frame a second), `KRIA_TIMELINE_GATE=1`, alternating new/old three times, nothing else on the Mac. Each
run has a plain pass and a pass with thumbnails loading (`1214-scrub-old-vs-new.tsv`, `1214-scrub-gate-*.json`):

| p95 finger to frame | Old (3 runs) | New (3 runs) |
| --- | --- | --- |
| Whole drag | 19–43 ms | 18–19 ms |
| Fast flick | 54–73 ms | 25–38 ms |
| Back-and-forth turns | 18–55 ms | 18–25 ms |
| Release to the exact frame | 50–65 ms | 50–56 ms |
| Gate | failed all 3 (flick in every pass; turns in 2 runs) | passed all 3 |

After the self-review fixes, one more new run passed too: whole drag 19 ms, flick 23 / 30 ms, turns 19 ms, release
50 ms, difference from the original 0.00 (`new-r4-review`).

## Release settles to the exact original frame

In every run, the still shown after release differs from a fresh render of the same frame from the original composition
by 0.00 (mean per channel, 0–255). It differs from the copies' composition by 9.1, so the check can tell them apart.
Release to the exact frame takes 50–56 ms, against 50–65 ms before. The test also still asserts that letting go just after a cut shows that
exact frame.

## Cost per minute of 1080x1920 footage (this Mac's simulator)

- Storage: 13.8 MB per minute. The originals here are 90 MB per minute (12 Mbps), so a copy is about 15% of its
  original.
- Import: 5.7–6.5 s per minute of footage. It runs in the background after import keeps the original, one clip at a
  time, at utility priority. On a phone the hardware encoder sets this; it is not measured here.
- The drag composition builds in 14–58 ms after the preview opens.

## What this does not cover

- After an edit that updates the preview in place (a caption keystroke), the drag composition is stale. It is rebuilt
  at the next drag start, and that drag reads the originals until it lands (14–58 ms here), then moves over.
- The drag composition holds a second copy of the preview's text and overlay layers while the editor is open.
- A clip imported before this change, or downloaded from the server, gets its copy in the background after the editor
  first resolves it. Its first drags read the original.
- A copy next to a downloaded clip whose file is deleted stays until the next launch sweep, the next copy written in
  that folder, or the system clearing the cache.
- The settings are measured on a Mac simulator. A phone's decoder and encoder speeds differ.
- Sign-out removes no copy. Each copy sits next to its clip (project media or a downloaded clip), which sign-out also
  keeps, and goes when that clip goes. The posters from #2753 sit in one shared cache, so sign-out removes those.

## Phone check still owed (TestFlight after merge)

1. Import a few minutes of iPhone footage. Once the upload is done, open the edit and flick hard across the timeline,
   then turn back at once: the preview follows without stalling.
2. Let go mid-clip: the frame shown sharpens to full quality and does not jump.
3. Settings → iPhone Storage → Kria: note the size before and after the import. Copies are about 15% of the footage.

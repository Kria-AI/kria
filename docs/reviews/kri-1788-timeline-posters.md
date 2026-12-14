# KRI-1788: a picture on every timeline tile before any decode

Third review of #2738 (Tadic, 13 December) set two bars: no blank tile on first open, and a heavy fast flick inside
50 ms p95. The matched replay the same day (`1213-matched-replay-results.tsv`) showed `main` and #2751's head behave
the same. The flick 0.8 s after opening holds up to about 50 ms per decode and fails from about 62 ms
(hosted runners decode at 35-86 ms). So the open and the early flick depend on machine speed, and the fix is a picture
that exists before any decode. This branch adds one. The 50 ms flick belongs to the scrub copy on #2738's preview lanes.

## What this branch contains

- `TimelinePosters.swift` (new): `TimelinePosterCache`, one ~13 KB JPEG (192 px) per source file in
  `Caches/KriaTimelinePosters/`.
  - Named by the file's path under the app's home folder plus its size and modification date. The container path
    moves on app updates; a changed file never finds its old poster.
  - Read from disk once per file, then held; a miss is remembered too, so a view body never reads the disk twice.
  - Written atomically. Older versions of a file's poster are deleted; the folder is pruned to 600 files (~8 MB).
- `NativeEditorSources.swift`: the source resolver writes each source clip's poster once the clip is resolved. The
  timeline draws no tile before its sources resolve, so a clip downloaded from the server (no import poster) has its
  poster on its very first open. After a clip's first open this is a check of the file's name.
- `BackgroundUploads.swift`: right after import keeps a clip's original (`SourceAssetStore.bind`, both paths), the
  clip's first frame becomes its poster in a detached utility task. It is off the upload path; a failure means only
  no poster.
- `KriaSourceWindowEditor.swift`: the thumbnail store owns the posters. `forgetChanged` drops changed files' posters;
  `removeAll` drops held ones (disk stays). A file with no import poster keeps its first decoded tile as one
  (server downloads, clips imported before this change). The file version is read before the decode, so a file
  rewritten mid-decode keeps nothing.
- `NativeTimelineContent.swift`: the tile's last fallback, after its own picture, the store, its previous picture and
  the nearest decoded picture of the file, is the poster.
- `AppState.swift`: sign-out and local account erasure delete the posters, next to the slide-image cache.

## Failure modes written before the code

`TimelinePosterTests` (one test each):

- Not found when the editor opens: keyed by an absolute path that moved, or only held in memory.
- A changed file shows its old poster: in this session (held) or after a relaunch (on disk).
- A file without an import poster never gets one, so every open of it starts blank.
- A server download's first open is blank: a poster kept from its first decode only helps the next open (Tadic,
  13 December). Covered in `TimelineThumbnailWarmthTests`.
- Posters grow on disk without bound.
- A memory warning drops posters for good instead of until the next look.
- A missing, unreadable or not-yet-local file breaks the import or leaves a half-written poster.
- Pictures of a signed-out account's clips stay on the phone.

Signing out while posters are still being made (Tadic, 13 December), written before the test, which ran on the
unchanged code first:

- An import poster whose first frame is still decoding at sign-out is written to disk after the folder was deleted,
  and held in memory after the held posters were dropped.
- A tile decoding at sign-out is kept (held, then written) as its file's poster when it lands.
- A disk write already started at sign-out finishes after the folder was deleted.
- The cleanup only works once: the next account's posters are refused or deleted, so its first open is blank again.

The import case holds the decode open through a test-only first-frame hook, signs out, then lets the decode finish; the
tile case takes the file's version, signs out, then keeps the decoded tile. On the unchanged code (`2e0308c04` plus
the tests and the hook) both failed the same way: the old account's poster was held and written to disk
(`1214-signout-in-flight-unchanged.txt`). The fix: sign-out moves the cache to a new account period first; a decode, a
tile version or a disk read that began before it lands holding and writing nothing, and every disk write is started
under the same lock after that check, so sign-out either waits for it or it never starts. Both tests then pass, with
the next account's posters still made, and the earlier eight poster tests unchanged
(`1214-signout-in-flight-fixed.txt`). The case of a write already running at sign-out is
`testSigningOutLeavesNoPosterOnThePhone`.

`TimelineThumbnailWarmthTests` (tile side):

- Nothing exists before the first decode, so opening is blank. The test now asserts 0 blank tiles on the first frame.
- A poster drawn over a tile's own picture, or a blank flash. The tile reads its own picture, the store and the nearest
  decoded picture before the poster. `reload_flashes` and `longest_visible_blank_ms` stay 0.
- The blank-tile detector passing vacuously once posters exist. It now runs over unseen copies of the media, which
  have no poster, and must see every tile blank.
- The slowed-decode pass leaking its hold onto the shared loader. The hold is cleared before any assertion can throw.

## Old vs new (iPhone 17 Pro simulator, iOS 26.5; arm64; alternating rounds)

`main` = `fa3dc96d8` with `1213-main-decode-hold-harness.patch` (it only reads `KRIA_THUMB_DECODE_DELAY_MS`).
"Slow decode" holds every decode a further 75 ms after it finishes. On `main` the hold is set for the whole test; on
this branch the test runs its own slow pass. Both measure the same flick 0.8 s after opening.

Light media (8 files, 540x960 H.264; ~12 ms per decode):

| | main | posters |
| --- | --- | --- |
| Blank tiles on the first frame of opening | 5/5, 5/5, 5/5 | 0/5, 0/5, 0/5 |
| Opening fully pictured after | 84, 114, 90 ms | first frame |
| Flick 0.8 s after opening, normal decode | 0/35, 0/35, 0/35 | 0/35, 0/35, 0/35 |
| Same flick, slow decode (~87 ms) | 15/35, 20/35, 15/35 blank | 0/35, 0/35, 0/35 (15-20 tiles on their poster) |
| Posters written at import | n/a | 57-65 ms for 8 files |

Heavy media (12 files, 1080x1920 HEVC, `KRIA_TIMELINE_BENCH=1`; ~45 ms per decode):

| | main | posters |
| --- | --- | --- |
| Blank tiles on the first frame of opening | 5/5, 5/5, 5/5 | 0/5, 0/5, 0/5 |
| Opening fully pictured after | 274, 273, 248 ms | first frame |
| Flick 0.8 s after opening, normal decode | 0/88, 0/88, 0/88 | 0/88, 0/88, 0/88 |
| Same flick, slow decode (~119 ms) | 76/88, 76/88, 75/88 blank | 0/88, 0/88, 0/88 (66-75 tiles on their poster) |
| Posters written at import | n/a | 304-312 ms for 12 files (~26 ms each, background) |

Per-run numbers: `kri-1788-timeline-evidence/1213-posters-*.json`; the table: `1213-posters-old-vs-new.tsv`.

## The first open of a server download

Review asked for the true first open of a server download with no cached poster. The warmth test serves its
footage from a storage bucket (`URLProtocol`), resolves it the way the editor does (`NativeEditorSourceResolver`:
download, then import into the preview cache) and opens the timeline over the downloaded files, which no import has
seen. Decodes are held 75 ms for the whole pass. Old = this branch's first commit (posters from import and from a
first decode only); new = with the resolver writing the poster. Alternating, 3 rounds each:

| | without the resolver step | with it |
| --- | --- | --- |
| Light: blank tiles on the first frame | 5/5, 5/5, 5/5 | 0/5, 0/5, 0/5 |
| Light: flick 0.8 s after opening (~87 ms per decode) | 21/35, 21/35, 20/35 blank | 0/35, 0/35, 0/35 |
| Light: sources resolved in | 89, 90, 93 ms | 103, 111, 112 ms |
| Heavy: blank tiles on the first frame | 5/5, 5/5, 5/5 | 0/5, 0/5, 0/5 |
| Heavy: flick 0.8 s after opening (~120 ms per decode) | 72/88, 76/88, 78/88 blank | 0/88, 0/88, 0/88 |
| Heavy: sources resolved in | 20.0, 17.9, 17.6 s | 17.2, 17.0, 17.9 s |

The poster step adds about 15 ms to resolving eight light clips (three resolve at a time). On heavy media it is
within the noise of this setup's resolve, where the fake bucket download and hashing take 17-20 s. Per-run numbers:
`1213-served-*.json`; the table: `1213-served-first-open.tsv`.

Disk: ~13 KB per poster (167 written by the test runs: 2.2 MB). That is ~13 KB per clip, not per minute of footage,
since a poster is one frame.

## What this does not cover

- Before the editor resolves a project's sources there are no tiles at all (a plain fill), so a poster cannot help
  that interval.
- Overlay and visual media resolve on another path (`resolveMedia`). Their tiles get a poster from their first decode,
  so their first open still waits on a decode.
- A tile on its poster shows the clip's first frame, not the frame at its time, until its own decode lands. Seen
  only when decoding is slower than the scroll.
- The 50 ms p95 heavy fast flick is preview-frame work (the scrub copy) and stays with #2738.

## Phone check still owed (TestFlight after merge)

1. Import clips, open the edit right away: every timeline tile shows a picture on the first frame. Time it from the tap
   on Open to the first timeline showing pictures, not from when the tiles appear (Tadic).
2. Open it, then flick at once: no blank tiles (some may show the clip's first frame for a moment).
3. Replace a clip's media: its tiles never show the old footage.

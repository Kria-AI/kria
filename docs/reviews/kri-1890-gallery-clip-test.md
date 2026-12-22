# KRI-1890 part C: a clip changed in an edit opened from the Gallery

Plan: `KRI-1890-iphone-ui-tests-flaky-failing-missing.md` (eng review 2026-12-21), part C. Part A's app fix (the
scene prompt field refusing text past 500) is #2696 (KRI-1729), already in review; part B needed no code change (the
two chat sheet tests were fixed on main by #2845; names and failure lines are on KRI-1890).

Every clip test entered the editor through the chat or a direct editor launch, where the chat hands the editor its clip
list. An edit opened from the Gallery has no chat underneath: the editor reads the clips itself
(`NativeEditorView.loadOwnCutaways`, for the plan item `open-in-editor` names). Nothing tested that path.

## Failure modes (written before the test)

| # | Way it goes wrong | What the test sees |
|---|---|---|
| G1 | The finished video is not in the Gallery, or is not a ready row | "the Gallery lists the finished video" |
| G2 | The Gallery's open path does not reach the editor (`open-in-editor`, job status, source pool) | "the edit holds the clip's card" |
| G3 | The editor opened from the Gallery never reads the clip list (no chat to hand it over) | "the clip's versions are read in an edit opened from the Gallery" |
| G4 | The clip list is read for the wrong item (the job's id instead of the plan item `open-in-editor` names) | same: the fixture answers the plan item only |
| G5 | The Gallery path's client leaves out the `generatedCutaways` feature, so the server refuses with 426 | same |
| G6 | Picking another version does not reach the server, or the card does not follow | "the card shows the version picked" |
| G7 | Undo does not bring the earlier version back | "Undo brings the first version back" |

Not covered: the real network and server, the generated-media consent prompt (the fixture account has agreed), and
whether the clip's own video plays.

## The fixture

`GalleryClipUITestFixture` (`KRIA_GALLERY_CLIP=1`, with `-ui-testing-chat` and `KRIA_CHAT_CUTAWAY=1`) answers at the
transport, as the server would: `GET /me/jobs` (one ready video), `GET /me/jobs/{id}/playback-url`,
`POST /me/jobs/{id}/open-in-editor` (the plan item, `montage`, no chat), the job status with the clip's card in
`media_overlays`, the source pool with the card's file in `native_assets`, and `/plan-items/{item}/cutaways/...` through
`CutawayUITestFixture.respond` (the same rules the chat tests use). Nothing injects a ready editor: the app's own Gallery
row, results screen, `openOrWarm(libraryJobID:)` and `loadOwnCutaways` run.

Changes outside the fixture, all Debug only: the chat test transport asks this fixture first; the source resolver's
private download session serves the bundled clips when it is on; `CutawayUITestFixture.start` is no longer file-private.

## Proof (iPhone 17 Pro Max simulator, iOS 26.5, English, no retries)

- `CutawayUITests/testAClipIsChangedInAnEditOpenedFromTheGallery` passed on its first run (19.8 s): Gallery, "Play
  Match day", Edit video, the card, "Edit clip" with Version 1 ticked, Version 2 picked, Undo back to Version 1.
- Red control: `loadOwnCutaways` returning early for an edit opened from the Gallery (`libraryJobID != nil`) failed the
  test at "the clip's versions are read in an edit opened from the Gallery" (29.5 s). A first attempt at the red run
  executed no test at all (the runner listed the class and ran nothing); the run was repeated and failed as above.
- Final build: the new test passed 3 of 3 in a row; every `CutawayUITests` test passed once (15 of 15), the chat-opened
  clip tests included.

## CI probe, round 1 (run 50853685588, head 0e5814a9c, every `CutawayUITests` test x3, no retries)

14 of 15 tests passed every run; the new test passed 2 of 3. The failed run timed out at "the card shows the version
picked". Its screen recording shows why: at 21 s, before the test tapped Version 2 at 22 s, both versions were still
greyed (the edit was still opening: the preview showed the 6.0 s placeholder, not the 7.6 s edit). The version rows are
disabled while `session.isSaving` is true, so the tap did nothing, and nothing taps again. The rows enabled at about
31 s, unpicked. This is the test racing the editor's open on a slow runner, not an app fault: a creator cannot tap a
greyed version either.

Added failure mode G8: a tap before the edit has finished opening is lost. The test now waits for Version 2, and then
Undo, to be enabled before tapping them.

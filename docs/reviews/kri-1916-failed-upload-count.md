# KRI-1916: the chat counts failed uploads as clips

## Report

Found on 2026-12-23 while sorting the chat UI tests that fail on main. A creator adds eight clips to a Talking chat and
five of them fail to upload. The notice says "5 files couldn’t upload", and the strip above it says "8 clips · 8 videos".
The five failed tiles show a spinner, as if they were still uploading.

`CreationUITests/testTalkingBatchRetryKeepsThreeSuccessfulClipsAndAddsFiveMore` expects "3 clips · 3 videos" there. It
passed in the iPhone nightly of 12-19 (run 50542014783, `6308e3abe`), when the count still read "3 clips ready", and
has failed three of three attempts in each later run that reached it, always with `("8 clips · 8 videos") is not equal
to ("3 clips · 3 videos")`: nightlies 50938660459 (12-22) and 51196150839 (12-23), and PR run 51339461131.

## Acceptance

- The count leaves out a file whose upload failed.
- That file's tile looks failed and offers Retry, like a failed photo's tile.
- After Retry the file counts again.
- Still wrong: "8 clips" while the notice says five failed; a spinner on a file nothing is sending.

## Root cause

A picked file that is not attached yet is a `pendingUpload` row. Its record stays in the list after a failure, so that
Retry has something to resume, and carries `uploadFailed == true`. The strip added in #2798 only asked whether a record
exists, and drew every such row as uploading. The count leaves out failed tiles only, so it never left these out. Before
#2798 the count was the server's number of attached clips.

Add media reads the same mark (`UploadViews.pendingUploadRow`) and drew these files as failed all along.

## Failure modes (written before the fix)

| # | Way it goes wrong | Checked by |
| --- | --- | --- |
| 1 | A failed upload counts as a clip | UI test (3 of 8), unit test |
| 2 | A failed upload's tile spins as if it were on its way | UI test: five tiles read "Upload failed" |
| 3 | The tile stays failed, or uncounted, once Retry has put the file back in progress | UI test (no failed tile, "8 clips"), unit test |
| 4 | A clip still being prepared, with no record yet, reads as failed | unit test |
| 5 | Retry is offered for a leftover that cannot be resumed, where it does nothing | `testRetryOnOneFailedTileResumesOnlyThatUpload`: that tile reads "Upload failed" and is no button |
| 6 | A failure without a record keeps a tile | by reading: `releaseSelection` drops the pick, so there is no row |
| 7 | Retry on one tile restarts the other failed clips too | same test: the other failed clip still waits for its own Retry |
| 8 | Retry brings the clip back as a second tile, or attaches the others again | same test: the three clips from before plus exactly the tapped one, "4 clips" |
| 9 | The leftover of row 5 gets Retry back once its failure line is gone (Dismiss, a new batch, a relaunch), because the line held the reason | same test after Dismiss; `testALeftoverThatCannotBeResumedNeverOffersRetryOnceItsFailureLineIsGone` for Dismiss and a new batch |
| 10 | The rule on the record and the attach step disagree about what cannot be resumed | same unit test: each of the three values missing on its own, turned down by the real attach |
| 11 | A clip that can be resumed loses Retry with its failure line | same UI test after Dismiss: the other failed clip still has Retry; unit test |
| 12 | Add media offers Retry for the leftover of row 5: at once, after Dismiss, or after a new batch | both one-tile UI tests, in Add media: one Retry fewer than failed rows |
| 13 | The leftover's row loses Retry and keeps "Retry attach", which runs the same attach and does nothing either | same tests: no "Retry attach" |
| 14 | A clip that can be resumed loses its Retry in Add media | same tests: tapping the Retry that is left attaches that clip |
| 15 | Retry in Add media sends another failed clip, or one that is already attached | same tests: the clips from before plus exactly one, the other rows unchanged |
| 16 | The rows of a mixed montage change | `testMixedMontageFootageConfirmsOnceAndKeepsSuccessfulPicksInOrder`, unchanged: one Retry, no "Retry attach" |

Row 9 was found by Emir in review. The first version read the reason from the failure lines in memory. Dismiss and a new
batch drop the line and keep the record, so the tile offered a Retry that did nothing. The tile now asks the record:
its bytes are up, but the server ID, the storage path or the content type is missing.

Rows 12 to 16 were written before the change to Add media, which review asked for in the same PR (2026-12-25). Its list
offered Retry for every failed record, before this PR too. It now asks the record, like the tile.

Two UI tests cover both screens. `testRetryOnOneFailedTileResumesOnlyThatUpload` loses the failure lines through Dismiss.
`testANewBatchKeepsRetryOnlyForFailedClipsThatCanBeResumed` loses them by adding a seventh clip while they are showing.

Rows 7 and 8, and the test for row 5, were added in review (#2891). In that test the clip that cannot be resumed is made
by the fixture: its upload record loses its server ID, and the app's own attach step then turns it down.

Before it checks the count, that test reads the state of all six files from the app: three attached, two failed on the
way, one that cannot be resumed, none still preparing or uploading. Its first version did not, and failed in hosted run
51409594701 with "4 clips · 4 videos". The app was right: two clips had failed and the sixth was still uploading, which
counts. The test had read the failed tiles in two queries, one before and one after a clip failed, and it took a tile
with Retry for one without, because the button still holds the tile named after its upload. Now the files, the tiles and
the count come from one snapshot of the screen.

## Unchanged

- A clip that is still uploading counts, as the strip's unit tests already say.
- A failed file picked from Files has no row in the chat, only the notice.

# KRI-1771: Play does nothing in the iPhone editor while an edit is unsaved

## What the creator saw

iPhone 14, TestFlight 2273, phone-rendered Montage, 2026-12-26.

1. A photo was placed over the first 3 seconds (zoom 2, fades in, slides out) and not saved. Play was tapped at 0:00. For
   at least 7 seconds the clock stood still and the play icon never changed. No "Preparing preview", no error.
2. After a failed Save the project was left and opened again with the change still unsaved. Play did nothing again.
3. With the last saved version opened again, Play worked.

## Cause

A player item that has died never plays again. The app has a recovery for that: put the finished video on the canvas, then
rebuild the preview. With an unsaved edit the finished video may not be shown, because it lacks the edit. The dead item
therefore stayed in the player, and the rebuild took the shortcut for small edits: "this composition is still on the canvas,
update it in place". The preview called itself ready on an item that cannot play.

From then on every edit took the same shortcut, Play changed nothing, the failure was already handled so it was not reported
again, and leaving the editor kept the same session and the same player. Saving, or opening the saved version, brought a new
player. The same happens after iOS restarts its media services (KRI-626), and there no item fails, so there is no report at
all.

## What is proven and what is not

- Proven, by tests that fail without the fix: with an unsaved edit, both routes (item failure, media services restart) leave
  the old item in the player and call the preview ready.
- Proven: with a healthy player, Play works after placing the photo, styling it, adding a second one and deleting it, in
  session tests and on the real editor screen in the simulator. The photo itself does not break Play.
- **Not proven:** which of the two routes the phone took. The kept server log has no `editor_playback_failed` line for it,
  which fits the restart but does not settle it. The media-service restart is posted as a notification in the test; the
  simulator cannot do a real one.
- A simulator's dead item keeps `rate == 1`, while a phone's drops the tap (KRI-200). That part is only visible on a phone.

## Fix

1. An item that failed, or was made before a media-services restart, is never updated in place. The rebuild makes a new one.
2. A Play tap on a preview that shows its failure rebuilds it and plays it when it is ready. It used to be dropped.
3. A Play tap that the player drops (rate back to 0 without having moved) is tried once more, then treated as a failed
   item: reported, rebuilt with the tap kept, or shown with Retry.

## Failure modes, written before the fix

| # | A tap on Play does nothing because | Test |
|---|---|---|
| 1 | the item died with an unsaved edit and the quiet rebuild kept it | `testPlayWorksAfterTheLivePlayerDiesWithAnUnsavedEdit` |
| 2 | the same, and the creator left and came back | same test, `leaves=true` |
| 3 | iOS restarted its media services with an unsaved edit | `testPlayWorksAfterIOSResetsItsMediaServicesWithAnUnsavedEdit` |
| 4 | it was tapped right after that restart, before the rebuild began | `testAPlayTapRightAfterAMediaServicesResetIsKept` |
| 5 | the item died and the next edit to the photo was applied to it in place | `testPlayWorksAfterAnEditFollowsADeadPreviewItem` |
| 6 | the same, where the next edit deletes the photo | `testPlayWorksAfterTheUnsavedPhotoIsDeletedFromADeadPreview` |
| 7 | the preview shows its failure and drops the tap | `testPlayOnAFailedPreviewRebuildsItAndPlays` |
| 8 | the player takes the tap and drops it, with no error | `testATapThePlayerDropsIsTriedAgainAndThenShownAsAFailure` |
| 9 | (the fix itself) a real pause is taken for a dropped tap | `testAPauseIsNotTakenForARefusedTap` |

Row 4 was found in the review of the fix. Row 6 does not fail on the old code in the simulator, because deleting the photo
already forced a full rebuild; it is kept as a guard. Row 9 caught a
mistake in the first version of the guard: a pause right after the tap could start the video again. Every pause now ends the
watch on the tap.

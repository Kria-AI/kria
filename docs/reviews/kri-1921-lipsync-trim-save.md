# KRI-1921: a lip-sync song trim that drops a clip can be saved

Found by reading the code while fixing #2908. Reproduced through the real Save route on Postgres
(`tests/kria/test_kri1921_lipsync_trim_save_postgres.py`) before the fix.

## What the phone sends

`applyLipsyncSongTrim` (`NativeEditorSession.swift`) keeps the cuts that play the chosen song range.
Cuts on the edges lose their head or tail, cuts outside the range are dropped, and the rest ripple
left. The Save then carries:

- `timeline_slots`: the kept rows (edge rows with a new `in_s` / `duration_s`), followed by a
  `removed: true` tombstone for each dropped row;
- `deletions`: `{kind: "clip", id: <slot id>}` for each dropped row the server knew;
- no `user_song` change: the song start follows the cuts on the server
  (`window_start_from_pinned_cuts`, KRI-561).

## Why it was refused

`_editor_commit_item` (`plan_items.py`) treats any clip deletion as a switch to the authored
timeline. The authored compiler can't carry the creator's own song, so an edit with her own song
answers 422 `USER_SONG_CLIP_EDIT_UNSUPPORTED`. There was no exception for lip-sync. The guided
path already supports dropped cuts. KRI-561's tests (`tests/routes/test_phone_song_editor_commit.py`)
leave the cuts out of `timeline_slots`, send no deletion, and the song start follows. The phone
names the deletion, so the route refused that Save before it reached the guided path.

## Fix

A clip deletion on a guided lip-sync edit with her own song stays guided when the dropped clips
are a song trim: every dropped row comes from the start or the end of the saved order, so the
kept rows are one unbroken run of it, in the same order. The deletion lands in `timeline_slots`
(`normalize_editor_deletion_request`), the guided commit drops those cuts, and the song start
follows the remaining takes as it does for KRI-561. Any other clip deletion with her own song
is still refused with the same message.

## Ways this could fail (each is a test)

1. The Save is still refused (the reported bug).
2. The song drifts after the drop: a remaining take no longer satisfies
   `source_start - output_start == window_start - delta` in the video, or the song start does
   not move onto the new first take.
3. The dropped clip comes back in the draft, the reopened editor or the video.
4. The song keeps its old window end: it no longer stops with the shorter video.
5. A tail trim moves the song start. It must keep it.
6. A trim that also shortens the new first cut's head leaves the song on the old start.
7. A deletion from the middle (not outside a trimmed range) is let through. It must stay
   refused with the same 422, and nothing may change.
8. A Montage with a background own song that deletes a clip is let through. The deliberate
   refusal must stay.
9. A lip-sync Save that deletes every clip is let through.
10. The next Save, made from what the editor reopened, fails or brings the clip back.

## Not covered

- The iPhone check the ticket asks for (no device here).
- A lip-sync edit that also holds B-roll: B-roll cuts don't vote on the song start, and the trim
  shape check still applies to them.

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
   refusal must stay. (Reversed by [KRI-1933](kri-1933-own-song-clip-delete.md): it is allowed
   now, so this test is gone.)
9. A lip-sync Save that deletes every clip is let through.
10. The next Save, made from what the editor reopened, fails or brings the clip back.

## Review follow-up: more ways it could fail (written before the tests)

Each case checks the kept clip ids, in order, in the draft and the reopened editor, and the song
alignment: every take within 2 ms, the song start, and the song ending with the video. A refused
Save must change nothing.

11. B-roll is present. B-roll cuts don't vote on the song start, so:
    - a start trim that leaves B-roll as the opener puts the song on the wrong start;
    - a start trim that drops a take and the B-roll after it does the same;
    - an end trim moves the start.
12. A trim plus a reorder in one Save. A lip-sync reorder is already refused by the take resync
    (`unsupported_phone_edit`, "starts before it was filmed"), because it takes the takes off
    the song. The trim must not let a reorder through, or let it take a middle clip with it.
13. Malformed requests:
    - a. A deletion id that is not in the saved timeline saves, or saves the rest of the trim.
    - b. A duplicate deletion id saves twice, or crashes.
    - c. A deletion whose row is still sent as kept (no tombstone) crashes, or keeps the clip
      while the song moves.
    - d. A tombstone without a deletion crashes, or drops the clip with the song off sync.
    - e. Deleting everything saves, with or without tombstones.

### What the follow-up tests found

They were written after the fix. **All of them pass on the fixed code, and no code changed for
them.** Against `origin/main` without the fix, 11 (3 cases), 12, 13b and 13c fail: the route
answers the own-song 422 before it gets to the reorder refusal, the 409 for a duplicate, or the
trim. 13a, 13d and 13e pass there too.

The tests pin the current behaviour, which is the shared deletion contract:

- 12: refused 422 `unsupported_phone_edit`, nothing changed.
- 13a: refused with the own-song 422, nothing changed. An unknown id is not a song trim.
- 13b: refused 409 `deletion_target_stale` (`apply_editor_deletions`: "duplicate deletion
  target"), nothing changed.
- 13c: saves. The deletion wins: `apply_editor_deletions` writes the tombstone itself, for every
  editor. The clip goes and the song follows.
- 13d: saves on the guided path. A tombstone without a deletion never goes to the authored
  path, so the row is dropped as KRI-561 does, and the song follows. A middle tombstone without
  a deletion is refused by the take resync, like a reorder.
- 13e: refused with an own-song 422 (since KRI-1933: "needs at least one clip"), nothing changed.

The open question left here, a Montage with a **background** own song that saved a tombstone
without a deletion but refused the same clip named in `deletions`, was settled by
[KRI-1933](kri-1933-own-song-clip-delete.md): both save.

## Not covered

- The iPhone check the ticket asks for (no device here).

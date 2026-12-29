# KRI-1933: deleting a clip in a Montage with the creator's own song

## The decision, and what it reverses

#1463 (commit `0d57ec871`) refused every clip deletion on a video with the creator's own song,
because a deletion switched the edit to the authored timeline and that compiler can't carry the
song. The ticket first asked to make the refusal consistent. **Yasin decided the opposite: allow
the deletion, and keep the song in place.** This reverses the #1463 decision for a song that plays
behind a Montage.

## What was wrong

The same removal got two answers, depending on how the Save said it:

| How the clip goes | What the Save carries | Before | Now |
| --- | --- | --- | --- |
| Delete in the Editor | tombstone and a `deletions` entry | 422 "isn't supported yet" | saved |
| A chat edit removed it | tombstone only | saved | saved |
| Row left out | neither | saved | saved |

The guided path already closed the gap and kept the song. Only the `deletions` entry sent the Save
to the authored timeline.

## The rule now

`_own_song_deletion_stays_guided` (`plan_items.py`):

- **Song behind a Montage:** any clip may go. The song keeps its start and level, and ends with the
  shorter video.
- **Lip-sync:** unchanged. Only a song trim (first and/or last cuts, KRI-1921) saves; a cut from the
  middle would take the lips off the song, so it is still refused.
- **Every clip:** still refused, now with "A video with your own song needs at least one clip." A
  new clip counts: the new half of a split clip can stay when the saved half goes.
- **An unknown clip id:** 409 `deletion_target_stale`, as in every other edit. Nothing changes.

One more fix came with it. When a Save named a deletion, `normalize_editor_deletion_request` dropped
every explicit `null` from the other clips. The phone uses `null` to reset a crop, tilt, dim or
speed, so a reset sent together with a deletion was lost, or the Save was refused
(`TIMELINE_INVALID_DURATION` for a speed). The rows now keep what was sent (`_sent_slot`).

Pictures the creator added had a similar problem, which the allowed Delete button makes reachable
here. The phone re-times text itself, but leaves pictures it did not touch out of the Save, and the
server moves those with their clip. Deleting a text in the same Save filled the pictures in at
their old time, which counted as "already placed": they stayed behind, or the Save was refused
("visual block exceeds the variant duration"). `apply_editor_deletions` now leaves them out unless
a picture itself is deleted or lists the deleted text.

In those two cases the server still has to fill the pictures in. The Save now remembers that it did
(`_visual_blocks_filled_in`), so they move with their clips like any lane the phone left out. Texts
linked to a picture had a check of their own: the text came at its new time and the picture was
looked for at its old one, so even deleting only a clip got "linked text must stay inside its
visual block". The check now uses the picture's new time (`_blocks_on_new_timeline`).

The iPhone needs no change: it already sends the tombstone and the deletion.

## Tests

`tests/kria/test_guided_own_song_save_postgres.py`, through the real Save and read routes on
Postgres. Its docstring lists the ways this can fail; 6 and 8 to 15 are this ticket's. Without the
fix, the 4 Delete-button cases of 8/9, tests 10, 11 and 12, the Delete-button cases of 13 and the clip-and-text cases of 14
fail: 15 in all. The 20 cases of 15 (linked texts, one of two pictures) fail without their own fix.

## Not covered

- A video that is already on the authored timeline and still has her song (a split screen) keeps the
  refusal: that compiler still can't carry the song.
- A check on an iPhone.

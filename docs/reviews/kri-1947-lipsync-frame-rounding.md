# KRI-1947: frame rounding no longer refuses a lip-sync Save

Found in the phone test of KRI-1921 on Dec 28, 2026 (iPhone 14, TestFlight 2281, job 50b152ff).
Reproduced through the real Save route on Postgres before the fix
(`tests/kria/test_kri1947_lipsync_frame_rounding_postgres.py`).

## What happened

A finished Lip-sync video with three clips, cut at 3.616 s and 11.8 s. The second clip plays from
the first frame of its file. Trimming the end of the song until the third clip dropped out, then
Save, answered 422: "A lip-sync clip was moved to a place in the song that starts before it was
filmed." Nobody moved a clip. The same Save with no trim at all is refused too.

## Why

A take stays on the song while `source_start - output_start == window_start - delta`. The plan cuts
on milliseconds. A guided revision rounds every position to 1/30 s
(`normalize_guided_editor_revision`), so 3.616 s becomes 3.6 s. The Save re-derives each take's
source start from its position (`resync_moment_rows`): 3.6 + 74.3 - 77.916 = -0.016 s. The tolerance
is 1.5 ms, so the Save is refused.

Each cut can lose up to half a frame, and the loss adds up along the video. In 4,000 random plans
per length, where 30% of the clips play from their first frame, an unchanged Save was refused for
14% of the 2-clip, 24% of the 3-clip, 32% of the 4-clip and 54% of the 8-clip videos.

## Fix

When a take is short of footage at its first frame because of rounding, the song starts later by
the missing bit (16 ms here). Every take's source start moves with it, so all of them stay exactly
on the song. No sync tolerance is loosened.

Rounding and a real trim are told apart by counting frames, not by a tolerance
(`window_start_past_take_heads`). The approved cuts, each rounded to whole frames and laid end to
end, are the edit nobody touched. A short take that sits even one frame before its place there was
really moved, and the Save is refused as before. After a song start trim the places count from the
clip that opens the video now.

Holding the source start at 0 instead would leave that take 16 ms off the song, and
`compile_phone_guided_plan` refuses anything over 1.5 ms.

## The boundary

The refused video, clip 2 (plays from its first frame), song start 74.3 s:

| Edit | Clip 2 sits at | Footage asked from | Answer before | Answer now |
|---|---|---|---|---|
| Plan | 3.616 s | 0.000 s | | |
| Save, nothing changed | 3.600 s (frame 108) | -0.016 s | 422 | 200, song starts at 74.316 s |
| Song end trimmed, clip 3 dropped | 3.600 s (frame 108) | -0.016 s | 422 | 200, song starts at 74.316 s |
| Clip 1 one frame shorter | 3.567 s (frame 107) | -0.049 s | 422 | 422 |
| Same, plan cut exactly at 3.600 s | 3.567 s (frame 107) | -0.033 s | 422 | 422 |

In 3,000 random plans per length (2 to 12 clips), no unchanged Save and no song end trim was
refused. With one frame really cut before a take that opens on its first frame, the song start
never moved to let that take through.

## A take next to it that is already at its tail

The shift moves every take's source start, so a take that already plays to the last frame of its
file is asked for up to a frame more. Tadic asked for this case in the review of #2963. The first
version saved it, but the phone plan then cut 50 ms off that take as well (the export margin) and
left the rest of its slot empty: about two black frames in the middle of the video. An unchanged
Save could already do this on main, without any shift, when rounding made such a take's slot longer.

The phone plan now plays the take to its last frame and holds that frame for the rest of the slot,
one frame at most (`compile_phone_guided_plan`). A hold that short is frame padding on the phone and
needs no new app build. The start still never moves, so the take stays on the song.

If the shift needs more than one frame past another take's tail, or runs past the end of the song,
the Save is refused with 422 and the video, the draft and the reopened Editor stay as they were.

Every accepted Save is checked on the recipe the phone renders: each take on the song within 2 ms,
no footage before its first or after its last frame, no hole over 5 ms between clips, and a hold of
at most one frame, only for a take that has played to its end. The creator's own freezes keep their
length, rounded to the Editor's frames. Cases 6, 17 and 20 save four times in a row, and the song
start and every clip's window are exactly the same each time.

| Take at its tail | Unchanged Save | Song end trimmed |
|---|---|---|
| the clip before the shifted one | saves, nothing to hold | saves, nothing to hold |
| the shifted clip itself | black frames before, now holds 16 ms | same |
| a clip after it | black frames before, now holds 16 ms | same |
| the last clip | video ended 66 ms early, now holds 16 ms | the clip is dropped |
| a clip that is 48 ms short | 422, nothing changed | |

## One clip in several moments

A clip has one place in the song, so every moment that uses it and every half of a split keeps the
same offset. Seven splits and moves of a clip used twice save and stay on the song, also at the
next three Saves. Five that put it, or the clip before it, ahead of its footage are refused and change
nothing. In 40,000 random plans with reused, split and moved clips, no unchanged or split edit was
refused for footage before a first frame, and the song never moved by more than the rounding.

## Ways this could fail (each is a test)

1. The Save after a song end trim is still refused (the reported bug).
2. A Save that changes nothing is refused.
3. A take is off the song in the video, or the pinned song start does not match the video's.
4. The song does not stop with the video.
5. A take needs footage past its end, because every take now starts a little later.
6. The song start walks forward with every Save.
7. A clip that was really moved before its first frame is let through.
8. A Save with footage to spare moves the song start.
9. A long row of cuts loses more than one frame in all, and the Save is still refused.
10. Dropping the opening clip leaves a take at its first frame as the opener, and it is refused.
11. One frame of real trim, the smallest the Editor can make, hides in the rounding.
12. The same in a long row of cuts, where the rounding alone is larger than a frame.
13. Splitting a clip looks like a moved clip, now or at the next Save.
14. A clip stretched past its last frame is let through.
15. One frame of real trim hides behind a song start trim in the same Save.
16. Trimming the head of the opening clip, which takes the song along, is refused.
17. The shift pushes a take that is already at its tail past it, and black frames show at the cut.
18. The shift needs more than a frame past another take's tail, and the Save changes the edit anyway.
19. The shift runs past the end of the song, and the Save changes the edit anyway.
20. A clip used in two moments is refused or leaves the song after a split or a move.
21. A clip used in two moments, or half of it, is let through ahead of its footage.

With the fix switched off, 12 of the first 24 test cases (1 to 16) fail with the reported 422. The
refusals (7, 11, 12, 14, 15) and 8 pass both ways. On the first version of this PR (3882b408e), 5 of
the 22 cases of 17 to 21 fail, all of them 17.

## Not covered

- Trimming the **start** of the song in a video with many clips. The song start then follows the
  cuts only while they agree within one frame (`window_start_from_pinned_cuts`), and rounding can
  spread them further: about 2% of 3-clip, 8% of 4-clip and 33% of 6-clip start trims in the same
  random plans. The iPhone's preview uses the same one-frame rule
  (`NativeLipsyncSongAnchor.derivedStart`), so both sides have to change together.
- A video that plays its song to the very end. An unchanged Save can need a little more song than
  there is, and is refused ("That edit runs past the end of your song.").
- No phone check yet. The fix is on the server, so TestFlight 2281 can check it after the deploy.

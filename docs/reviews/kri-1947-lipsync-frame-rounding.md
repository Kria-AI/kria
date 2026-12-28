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
14% of the 2-clip, 24% of the 3-clip, 32% of the 4-clip and 54% of the 8-clip videos. After the fix:
none.

## Fix

When a take is short of footage at its first frame by no more than rounding explains, the song
starts later by the missing bit (16 ms here). Every take's source start moves with it, so all of
them stay exactly on the song. No sync tolerance is loosened. "What rounding explains" is half a
frame for each earlier cut, and at least one frame, because a start derived from the cuts after a
trim can be a frame off by itself.

Holding the source start at 0 instead would leave that take 16 ms off the song, and
`compile_phone_guided_plan` refuses anything over 1.5 ms.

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

## Not covered

- Trimming the **start** of the song in a video with many clips. The song start then follows the
  cuts only while they agree within one frame (`window_start_from_pinned_cuts`), and rounding can
  spread them further: about 2% of 3-clip, 8% of 4-clip and 33% of 6-clip start trims in the same
  random plans. The iPhone's preview uses the same one-frame rule
  (`NativeLipsyncSongAnchor.derivedStart`), so both sides have to change together.
- No phone check yet. The fix is on the server, so TestFlight 2281 can check it after the deploy.

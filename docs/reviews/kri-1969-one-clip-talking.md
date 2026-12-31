# KRI-1969: "with this one clip" read as something a Talking video can't do

## What the creator saw

"Make a talk to camera video with this one clip." was filed as `select`, global, `{"all": true}`
(2026-12-29, app build 2284, server `e1455344e`, thread `bb5e04d1`, job `f013ba01`).

| Where | Kria's answer |
|---|---|
| Draft | under "Have a look at these in the video" |
| Finished video, made from exactly that clip | "Couldn't: ... (A Talking video can't do this, so it stays as filmed)" |

## Why

KRI-1405 already answers "use all my clips" on a Talking edit, but only from the draft's clip count
(`video_clip_count`). A finished video has no such count, so the row fell through
`_talking_honest_receipt` to the last line, which says the format can't do it. On the draft the
answer was "met" without the "checked" mark, so the reply asked the creator to look for themselves.

## Fix

`_talking_every_clip` (`app/kria/brief_checks.py`) owns the row on a Talking edit:

| What the edit holds | Answer |
|---|---|
| The one video attached | Done, on the draft and on the finished video: "This video is made from the one video you attached" |
| Several, and one was not sent to the phone or found no room (finished video) | Partly: "Left out 1 of your 3 clips" |
| Several, all playing (finished video) | Done |
| Several, on the draft | as before |
| Photos beside the video, or no record of what was attached or plays | not judged, "Have a look" |

"Plays" is read off the render's own record (`phone_talking_multi_clip`: speakers, cutaways and the
clips it could not place), never from the number of files sent. Only the typed fact is read, never
the creator's words. All three sentences existed already, in English, Turkish and German.

It sits behind `SINGLE_TAKE_POINTER_ASK_ENABLED` (default on), the switch of the same answer for
"use my talking video" (KRI-1488). Off keeps today's answers. No prompt or model changed.

## Ways this could fail (written before the fix)

They are listed at the top of `tests/kria/test_kri1969_every_clip_talking.py`, each with a test.

## Checks

`bash scripts/check-api.sh test tests/kria/test_kri1969_every_clip_talking.py`: the real readiness
check for the draft and the real finished-video review. The row and the reported sentences are the
ticket's; the job and media ids are made up in the shape production stores.

- Without the fix 17 of the 19 cases fail; the finished one-clip case gives the reported sentence.
- With the fix all 19 pass. The switch-off case still gives the reported sentence.

Not covered: the live models were not called, the production job was not replayed, and it has not
been checked on a phone. A finished video where one of several clips is the ending clip, or one the
take pauses for, stays "Have a look": that record is not read here.

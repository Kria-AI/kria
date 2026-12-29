# KRI-1956: moving the captions of a Montage with the creator's own song

## What the creator saw

Production, December 28, 2026, thread `19dd6299`. A Montage with their own song, whose words are
shown as captions.

| Message | Kria's answer | Draft |
|---|---|---|
| "Altyazıları ekranın ortasına taşı" (move the captions to the middle) | "İstediğin her kesitte tam bir cümle bulamadım..." (I couldn't find a complete transcribed line in every requested cut) | unchanged |
| "Altyazılar zaten var, yenisini ekleme. Sadece yerlerini değiştir..." (the captions are there, only move them) | the same sentence | unchanged |
| "Altyazıları ekranın ortasına taşı ve şarkının sesini biraz kıs." (move them and lower the song) | captions moved | height 0.224 to 0.5 |

The edit model ran for the third message and for neither of the first two.

## Why

Since #2886 a message can add captions from the spoken lines of chosen clips. `_caption_scope`
(`app/kria/planner.py`) holds such a turn to the clips it names and offers the model that one tool.
It recognised the turn by one typed fact: every request in the message says `captions: on`.

"Move the captions" is filed with the same fact. In a video with the creator's own song no clip has
a transcribed line, so the list of lines was empty and the fixed question went out before any model
was asked. The third message got through because its volume request is not about captions.

The same rule also refused "show the captions" while the song's words are hidden, and a move of
captions that were added from a clip earlier.

## Fix

A captions message keeps every editor tool when the video already has captions (the caption track,
also while hidden, or text added from a spoken line) and one of these holds:

- it names no clip;
- it asks how captions look (a typed `caption_position`, `caption_size`, ...) and every named
  clip has a spoken line;
- no clip in the video has a spoken line, so there is nothing to add.

When such a message names a clip, a line it adds may still only come from that clip.

Only typed facts and the edit itself are read, never the words of the message. No prompt or model
changed.

What stays: "add captions to clip 2" is still held to clip 2 and to that one tool, a named clip
without a complete line still gets the question (also when the request carries a typed look), and
so does a video with no captions and no spoken lines. A restyle such as "make the captions on
clip 2 small" still works when that clip has a spoken line.

## Ways this could fail (written before the fix, each is a test)

1. The move is refused with the question, with either way of filing it, in EN, TR and DE.
2. The captions move but lose their look or words, are added twice, or something else changes.
   Checked in the draft and in the recipe the phone draws after Save.
3. The song's words are hidden and "show the captions" gets the question.
4. The reply says the captions moved while the draft holds the old height.
5. "Add captions to clip 2" is no longer held to clip 2, or changes something else.
6. A named clip has no complete line and Kria no longer says so.
7. No captions and no spoken line: "add captions" is claimed as done.
8. Captions added from a clip earlier cannot be moved.
9. A second "add captions" to another clip is no longer held to that clip.
10. "Add small captions to clip 2" puts the words of another clip on the video (found in the review
    of the first version of this fix).
11. "Add small captions to clip 2" when clip 2 has no complete line skips the question and restyles
    the song's captions (Gatekeeper review of `1e5ac40b1`).
12. "Make the captions on clip 2 small" no longer restyles when that clip has a spoken line.

## Checks

`bash scripts/check-api.sh test tests/kria/test_kri1956_caption_move_postgres.py`: real submit,
worker, planner, tool parser, compiler, draft and Save on Postgres. Only the two model answers are
scripted (how the message is filed, and the edit).

- Without the fix 12 of the first 18 cases fail, the incident with the reported sentence.
- With the fix but without the limit for named clips, the four tests for 5, 6 and 9 fail.
- With the first version of the fix, both cases for 10 fail. All 22 pass now.
- Without the Gatekeeper fix, case 11 fails: the reply is "Partly: Small captions on clip 2
  (Moved the captions to the middle)." Case 12 still restyles.

Not covered: the live models were not called, so how they file a new wording is not measured, and
it has not been checked on a phone. The fix is on the server.

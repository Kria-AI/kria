# KRI-1970: "zoom in on each line that starts with …" on a Talking video

## What the creator saw

2026-12-30, one 20.4 s clip. The prompt said "don't cut anything" and "From 12 to 16 seconds, do a
small quick zoom-in on each line that starts with "Bu nasıl"." Kria answered "I'll keep your take
from "Bu nasıl" on" and held the first draft back.

## Why

`opening_quote` (`app/kria/opening_cut_ask.py`) reads a quote beside a start word as the line the
video should start at. In "each line that **starts** with "Bu nasıl"" the start word describes the
line, not the video. Every row kind it reads (style, timing, select) gives the ticket's exact
sentence and the hold. The phone worker uses the same reader, so an approved video could have been
cut there. The saved brief of the run was not available; if the model itself also typed a start
line, this fix does not change that.

## Fix

- A start word that belongs to a line ("line that starts with", "sentence starting with",
  "ile başlayan her cümle") no longer means the video, unless the sentence also says to start there
  ("start at the line that starts with", "cut everything before the line that starts with").
- On a Talking edit such an ask is answered "A Talking video can't do this, so it stays as filmed",
  on the draft and on the finished video, and the draft goes ahead with the rest.

Kria still can't zoom on spoken lines in a Talking video. A start line the model typed still wins
over the words. No prompt changed. German start words were never read here and still are not.

Switch: `SPOKEN_LINE_EFFECTS_ENABLED`, default on; off is the old reading.

## Checks

`bash scripts/check-api.sh test tests/kria/test_kri1970_effect_on_spoken_lines.py`. The ways this
could fail were written first and are listed at the top of that file. The draft half runs the real
readiness check, the finished half the real review.

Not covered: no live model, no phone.

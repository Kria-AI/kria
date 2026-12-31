# KRI-1979: the part of the song is already in the message

## What the creator saw

2026-12-30, a new Lip-sync video, several clips and the creator's own song. The message "Added the
right one, time stamp is from 1:19 to 1:30" was answered with "Which part of the song did you film?
Pick it below, or use the whole song."

## Why

The planner's song step asks when a clip fits more than one place in the song. It read only the
range stored by the card or by the app's song setting. Nothing read the message.

## Fix

Before asking, the step looks at the creator's newest message with clock times:

- exactly two times, in order, at least 5 s apart and inside the song ("from 1:19 to 1:30",
  "1:19'dan 1:30'a"). It reads the numbers, never the words, so it works in every language;
- the clips must agree: at least one has a place there, and no surely placed clip loses its place.

Then the clips are matched inside that part, the reply says "I matched your clips to 1:19–1:30 of
your song.", and the draft stores the part exactly where the card's answer goes, so the render uses
it too. Otherwise the card is shown as before. A part the creator set, cleared or was asked about
after that message wins.

Switch: `SONG_RANGE_FROM_MESSAGE_ENABLED`, default on; off asks as before. No prompt and no app
change. The card itself is not prefilled when it still has to be shown.

## Checks

`bash scripts/check-api.sh test tests/kria/test_kri1979_typed_song_part.py`. The ways this could
fail were written first and are listed at the top of that file. With the switch off 5 of the 22
cases fail. One case runs a whole turn on Postgres and reads the stored part back.

Not covered: the production records of the reported chat were not read, so the song and the clips'
places are made up. No live model, no phone. The planner still decides whether the video is a
lip-sync one.

# KRI-1979: the part of the song is already in the message

## What the creator saw

2026-12-30, a new Lip-sync video, several clips and the creator's own song. The message "Added the
right one, time stamp is from 1:19 to 1:30" was answered with "Which part of the song did you film?
Pick it below, or use the whole song."

## Why

The planner's song step asks when a clip fits more than one place in the song. It read only the
range stored by the card or by the app's song setting. Nothing read the message.

## Fix

The model that reads the message records the part the creator chose, in seconds, in a new strategy
field `song_part`. It leaves it empty for a part they do not want, a trim or place inside a clip, a
time in the finished video or a time of day. The song step uses the part only when:

- one of the creator's messages carries both clock times ("1:19 to 1:30", "1:19'dan 1:30'a"), at
  least 5 s apart and inside the song, so a part nobody typed is never used. This check reads
  numbers, never words;
- the clips must agree: at least one has a place there, and no surely placed clip loses its place.

Then the clips are matched inside that part, the reply says "I matched your clips to 1:19–1:30 of
your song.", and the draft stores the part exactly where the card's answer goes, so the render uses
it too. Otherwise the card is shown as before. A part the creator set, cleared or was asked about
after that message wins.

Switch: `SONG_RANGE_FROM_MESSAGE_ENABLED`, default on; off asks as before and takes the
paragraph out of the prompt. No app change. The card itself is not prefilled when it still has to be shown.

## Checks

`bash scripts/check-api.sh test tests/kria/test_kri1979_typed_song_part.py`. The ways this could
fail were written first and are listed at the top of that file. The review of the first version
found that times alone cannot tell "use 1:19-1:30" from "don't use 1:19-1:30"; those cases, on the
same clips, are now tests. One case runs a whole turn on Postgres and reads the stored part back.

Not covered: the production records of the reported chat were not read, so the song and the clips'
places are made up. No phone. **No live model run: how often the model fills `song_part` correctly is not
measured.** When it leaves it empty the card is shown as before. The planner still decides whether the video is a
lip-sync one.

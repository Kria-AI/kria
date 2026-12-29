# A Montage that loops (KRI-1831)

The last frames of the video are replaced by a clip that travels to its first picture. The file keeps
its length and every sound, and when it plays again it goes on without a visible end. It is one more
use of [an effect on a cut](cut-effects.md), with the pictures, prices, checks and versions of
[transitions](transitions.md).

Off by default, behind the same switches and client token. `GENERATED_EFFECTS_ENABLED_IDS` without 08
stops prices and new versions. No protocol number and no migration.

## Where it sits

With `n` frames, the loop covers the last `n` output frames. The frame before them stays visible. The
take ends on frame 0 of the video, which is the next picture on the second pass, so that last frame is
not played: it would be shown twice. The take has `n + 2` frames, like any other.

A loop is a group of **version 2** (`placement.type` `loop`, `sound`). A server from before it keeps a
version it does not know, does not edit it, and plays the original end. A video has one loop.

## When an opening is the loop

An illustrated opening may already lead from the last shot to the first. Then `opening_closes` is true,
and nothing is offered or ordered. It counts when all of this holds:

- it is on screen at frame 0 with an active take;
- its first picture is 1 to 3 source frames after the last picture of the video, uncropped;
- its end picture still has `sha256`, which the opening keeps only while it ends on her shot.

An opening made from the very last frame would show that frame twice, and does not count. Any other
opening is in the way (`full_screen_visual`).

## When there is no loop

Nothing loops unless she adds it. `recommended` is `original_end` when the two pictures do not connect.
Codes beside those of a cut effect:

| Code | When |
| --- | --- |
| `loop_moved` | Another clip is first or last now. `POST /loop` puts the loop there and keeps the versions |
| `end_fade`, `colour_effect` | The end fades, or a colour effect lies on either side of the join |
| `opening_closes_loop` | See above |
| `take_stale` | A trim changed one of the two pictures or the length. Ask for a price again |

In all of them the original end plays, picture and sound.

## The sound

`sound: "fade"` gives the music a rise of 1 s at the start and a fall of 1 s at the end. It needs no
take, and changing it never makes one stale. Speech and the sound of the clips are not touched, so a
sentence that is cut at the end stays cut. Lining the join up with the beat is not built: it would move
the length of the video.

## Routes

Under `/plan-items/{item_id}/loop`, iPhone only, with the errors of [transitions](transitions.md#routes).
All but `options` and `quote` answer with the same body.

The ideas of the loop come from [the transitions route](transitions.md#ideas) with `loop: true`. The routes
with an `idea` of fields are for older app builds.

| Route | Does |
| --- | --- |
| `GET ""` | `{loop, opening_closes, has_music, preview}`. Poll while `loop.pending` |
| `POST /options` | Lengths, best connected first, `recommended` (`loop` or `original_end`), and starters |
| `POST ""` `{duration_s}` | Adds the loop, or moves it to the clips that are first and last now |
| `POST /change` `{duration_s?, bypassed?, sound?}` | `bypassed` true is the original end exactly |
| `DELETE ""` | Takes it out |
| `POST /quote` `{idea: {detail, motif}}`, `POST /takes` `{idea, digest}`, `POST /takes/{take_id}/choose` | As for a transition |

`preview` is `{passes: 2, pass_s, wraps_at_s, look_from_s, look_to_s}`: play the edit twice, back to
back, and show from `look_from_s` to `look_to_s` on that joined clock. The title enters again on the
second pass, because it is a layer of the video. It is never part of a take.

The prompt is `Travel from the closing {detail} through {motif} and resolve into the exact first shot.
Match its perspective and direction of motion. One continuous shot, no cuts, no titles.` The routes of
a transition answer 404 for the loop, so it is only bought here, under its own effect id.

## What is checked

`test_loops_postgres.py` plays the saved recipe with a test player, joins the file to itself, and
compares the frames and the samples at the join. A doubled frame, the original end and a hard music
edge are controls that it must catch. The player is not the phone's renderer, so a real export joined
to itself is still to be checked.

`test_cut_effects_wire_postgres.py` makes one whole order of a transition and of a loop with the
requests the iPhone app sends, and compares the answers with `tests/fixtures/cut_effects_wire.json`,
which the app's own test reads.

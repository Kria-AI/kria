# Clip grade: the colours of one clip

The `grade` part of a generated moment ([`video-groups.md`](video-groups.md)) colours that moment's own
picture and nothing else on screen. Edit-wide looks and colour moments colour everything, so they cannot
do this. Drawn on the iPhone only.

## What can go wrong

Written before the code. The number is in the name of the case that covers it:
`tests/kria/test_clip_grades_postgres.py` for the server, `ClipGradeCompositionTests` for the drawing.

1. A clip without a grade gets another recipe, or a pixel of it changes.
2. A grade colours the creator's own clips, the title, the captions or the sound.
3. The preview and the export, or the server's number and the phone's, mean different colours.
4. The colour is worked out in linear light, or runs past black or white and wraps.
5. A title that hides behind a person loses the person because the graded picture is searched.
6. A drag of the slider rebuilds the preview, or draws something a rebuild would not.
7. An app that does not know the field gets a recipe it cannot read, or its Save deletes the grade.
8. A Save of the grade alone makes no new video, or a Save of nothing makes one.
9. A grade stays on a clip after its moment, its picture or its grade is gone.
10. The feature is switched off and Saves start to fail.

## Contract

`grade` on a recipe clip: `brightness`, `contrast`, `saturation` and `warmth`, each -1 to 1, 0 is as it
is. It is left out when all four are 0. It is allowed on the main video track and on a placed overlay.
It needs the capability `clipGrade`.

On sRGB-encoded channels, 0 to 1, in this order:

1. `r *= 1 + 0.25 * warmth`, `b *= 1 - 0.25 * warmth`
2. `c = (c - 0.5) * (1 + 0.5 * contrast) + 0.5 + 0.25 * brightness`
3. `c = y + (c - y) * (1 + saturation)`, with `y = 0.2126 r + 0.7152 g + 0.0722 b`
4. clamp to 0..1

`src/apps/api/tests/fixtures/clip-grade/v1.json` holds colours in and out. The compositor is checked against it.
The grade is put on the decoded frame before it is cropped, placed, dimmed or faded.

## Where it comes from

The group record is the only place a grade is stored. Every Save reads it again and puts it on the
recipe clip of the group's picture (`app/services/clip_grades.py`), after the lanes are compiled. So no
lane row carries it, and a trim, a reorder or a chat edit cannot lose it.

| Picture's lane | Recipe clip |
| --- | --- |
| `timeline_slots` | the slot id |
| `visual_blocks` | `editor-media-<row id>` |
| `media_overlays` | `subtitled-overlay-<row id>` |
| none, on a cut | the cut effect's own clip |

## Gates

- `EFFECT_GROUPS_ENABLED`, as for every group.
- `clipGrade` in `PHONE_RENDER_VERIFIED_FEATURES`. Add it only after a physical iPhone has shown the
  same colours in the preview and in the export.
- The app that saves has `CLIP_GRADE_PROTOCOL`. An older app's Save makes the video without the grade
  and keeps the record. An older app that opens a video saved by a newer one is told to update
  (426 `client_update_required`, `clip_grade`).

Rollback: take `clipGrade` out of the verified features. The next Save draws the plain colours.

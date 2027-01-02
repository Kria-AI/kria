# Golden Hour in later edits (KRI-1996)

Limit 7 of the approved limits list. A new video could carry Golden Hour on footage that exactly fits the frame; every
later edit refused a look.

## What was in the way

1. The server closed looks on every phone edit, in the editor's capability map and in chat.
2. The iPhone renderer refused a look unless the source was exactly the canvas, upright, 8-bit H.264 and Rec.709. An
   ordinary iPhone clip is stored rotated, and usually HEVC and HDR. Opening the server alone would have produced
   videos that could not be rendered.

The renderer's rule came from matching the cloud renderer pixel for pixel. The grade itself is a fixed table applied to
each pixel of an 8-bit Rec.709 picture, and AVFoundation already hands the compositor that format for every source in a
video with a look. So the grade now runs on the decoded picture and the clip is rotated and framed after it.

## What changed for a creator

| Ask | Before | After |
|---|---|---|
| "Give every clip a golden hour look" on a finished video | Refused | Every video clip gets it; photos stay as they are |
| The Look control on a clip in the iPhone editor | Hidden | Original or Golden Hour |
| "Give it an olive film look" | Refused | Refused, naming Golden Hour as the look this edit has |
| A tilted clip | Refused | Refused: straighten it first |

An app build older than `PHONE_CLIP_LOOK_PROTOCOL` is not offered the look.

## Checks

- `tests/routes/test_phone_clip_look_editor_save.py`: gates, Save, recipe, old build, closed gate, letterbox, new videos.
- `tests/agents/test_phone_clip_look_ai.py`: chat through the real parser and compiler.
- `GoldenHourAnySourceTests`: preview and export of landscape, larger and rotated sources match an exact-canvas clip of
  the same colour within 6 of 255 levels; letterbox, 10-bit HEVC HLG, odd sizes, overlay refusal.
- Not run: a live model, and a real iPhone.

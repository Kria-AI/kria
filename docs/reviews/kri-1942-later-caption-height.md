# KRI-1942: a later "move all captions" was lost over an unsaved height

## What was wrong

The captions' height is stored twice: lane-wide (`caption_meta.y_frac`) and inside the look
(`caption_meta.appearance.position_y_frac`). The look's own height wins everywhere. The chat's
lane-wide move (`set_caption_meta`) wrote only `y_frac`, so an older height that the unsaved draft
already held in its look kept winning. The captions stayed put and the chat said "Done".

| Case | Draft before | The chat asks for | Before | Now |
| --- | --- | --- | --- | --- |
| 1. A second move in a row, Editor open | look 0.6 | 0.4 | stays 0.6 | 0.4 |
| 2. A move after an unsaved hand edit | look 0.8 | 0.6 | stays 0.8 | 0.6 |
| 3. Every line to 0.5, then lane-wide 0.7, in two messages or in one | look 0.5 | 0.7 | stays 0.5 | 0.7 |

## The fix

The server is the only side that knows which height came last, so it decides when the move is made:
`_op_set_caption_meta` moves the look's height too, but only when the unsaved draft, or this same
message, already holds one there. The rest of that look is carried along.

- An explicit look height that arrives together with a lane-wide one, or after it, still wins (#2944).
- A height that is only in the *saved* look is not written by the chat. The Save and the iPhone
  already move it (#2944), so that draft is unchanged.
- "Undo that" brings back the draft's own look from before the move, not one mixed with the saved look.
- `project_editor_draft` read the two heights in the order of the draft's keys. The look's own is
  now read last, whatever the order.

The review found the same two causes in nearby places, fixed here too:

- The look is sent whole, so a change to one line, or to the outline, dropped the rest of the
  unsaved look and with it the height every caption was drawn at. Both now start from the draft's look.
- The reply counted everything in the look as this turn's change: a line's own older height read as
  "that isn't what you asked for". Only what changed counts now (`_caption_changes`), and a move
  that touches both heights is one change, told by the height that is drawn.
- A step ("a bit lower") after a lane-wide move in the same message started from the saved height.

No iPhone code changed: it already takes the look height that the server sends.

## Tests

`later_moves` in `KRI1925CaptionHeights.json` holds the cases once, and both sides are held to them.

- Server, `test_caption_height_round_trip.py`, for a guided and a Talking video: the draft after each
  turn, the Save, the reopened Editor and the drawn height; one receipt line; the rest of the look
  stays (size, colour, width, side position, one line's own height); undo; key order; one line's or the
  outline's change; what the reply counts; a step after a move. Without the fix 17 of 32 fail.
- iPhone, `ChatDraftStagingTests.testAChatLaneHeightOverASavedHeightShowsSavesAndReopens`: the open
  Editor moves the captions, what Save sends, and the reopened Editor.

## Not covered

- A check on an iPhone, and a run with the live model.

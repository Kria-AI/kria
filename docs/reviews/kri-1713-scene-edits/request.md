# Animated scene changes

The creator reported that editing an existing generated overlay kept reproducing the
initial prompt. They asked for transparent footage, a more detailed drawing, and no
rectangle behind the title. After comparing the same two edits across three models,
they selected Claude Opus 5.5 as the default and asked to remove the four-second limit.

## Acceptance

- Keep the title, coral sun and waterline in a five-second sunset scene. Remove the
  navy fill so the moving footage is visible between and inside the letters.
- For a more detailed version, add a moving ferry with three windows, two gulls
  above the sun and gold reflections below it. An unchanged drawing or a renamed
  copy is a failed edit. Preserve the earlier scene if the replacement fails.
- Use Opus for design and repairs. Word replacement should need no model. An older
  phone must get an update request before it could show a black rectangle.
- Keep the entire 5.18-second Turkish quote from KRI-1781, including the goal statistic.
  Let covers, pauses and beat-matched scene clips use the existing renderer range up to
  240 frames. Reject a quote too long for the renderer. Keep ordinary cutaways at four seconds.

## Failure modes

A model could ignore the previous drawing, return opaque pixels with a transparent
declaration, or supply a box around the words. A worker could discard the mask, a phone
could decode the wrong track, or a seek could leave the mask behind the picture. A stale
client could replace a usable scene with a clip it cannot display. Changing only the prompt
could still let placement truncate a sentence or the montage planner reject long beat spans.

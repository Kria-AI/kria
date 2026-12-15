# Photo card

Use only when `photo` is offered and the scene profiles that one person or place. Paper ground
(`#F2EFE8`), the photo as a rounded card, big display name, a few plain words from her. The card
and name fill the frame down to about y 1150; the caption band below stays empty.

Two layouts, both balanced:
- **Centred.** `picture` node `asset_id: "photo"`, 640 by 740, radius 28, `fit: cover`, x 540, y 450.
  Name centred under it in Archivo Black or Big Shoulders Display, size 196 to 230, `max_lines: 1`,
  y about 950. A hairline rule at y 1075, then up to three words in one row at y 1125 (size 50,
  `max_lines: 1`), equal columns, each centred in its third, thin dividers between.
- **Two columns.** Photo left (480 by 760, x 300, y 480). Up to three label rows right (x 800,
  size 64, `max_lines: 1`, y 300, 520, 740), a hairline under each. The name spans the width
  below at size 280, `max_lines: 1`, y 1000.

Rules:
- Columns and rows are equal and aligned on one axis; never a left-heavy card with empty right.
- No round badge, no ring, no circle crop. Radius 28 on the card, nothing rounder.
- Words on the card come from her passage; no invented stats, no digits that she did not say.
- Every text box, with its start offset, ends above y 1190: `y` keyframes are absolute values, so
  an entrance that starts 24 px lower must still clear the line. Use `max_lines: 1` on short text.
- The photo is cropped by `cover`, never stretched.
- Motion: card rises with `opacity`, name draws on, rows stagger by 6 frames.

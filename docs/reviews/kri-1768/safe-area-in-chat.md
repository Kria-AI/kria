# The safe area reaches the chat (KRI-1994)

Follow-up to KRI-1768, whose measurements are in `safe-zone-measurements.md`.

## Incident

Production Montage, job `aafcfec2-a79f-435e-a3e7-1eaaf9515405`. The creator asked in chat for the
opening title's centre about 11% down from the top edge. Kria applied y 0.11 and said nothing
about the apps. Posted on Instagram, the account name and the audio row cover the title.

The exported 1080x1920 file has the letters of the two lines at about 6.8-10% and 12.4-15.9% of
the height. The top line of the KRI-1768 safe area is 15%.

## Root cause

The KRI-1768 numbers were only in the iPhone editor's guide, drawn while a text is dragged by
hand. The chat and the named positions kept 12% as "the top".

## What changes

| Ask | Before | After |
| --- | --- | --- |
| "Put it at the top" in the chat (named, or the y 0.12 the prompt teaches) | y 0.12 | the block's top edge at 15%, for any number of lines |
| An exact spot the apps cover | applied, no word | applied as asked, and the reply names the text and what covers it (EN, DE, TR) |
| An exact spot that is clear | applied | the same |
| An edit that leaves the text's place, size and words alone | no move | no move, no word |
| Label and title style positions `top_left`, `top`, `top_right` | y 0.12 | y 0.17 |

Landscape videos and captions are left out. No prompt changed.

## Replay of the incident row

The production title row, through `keep_text_clear_of_apps`. Boxes are the measured text block
(top to bottom, fraction of the height).

| Edit | Result |
| --- | --- |
| y 0.11 (the incident) | stays 0.11, block 0.058-0.162, reply warns about the account name |
| y 0.12 (what the prompt teaches for "top") | y 0.20156, block 0.150-0.253, x stays 0.06 |
| position `top` | the same height and side |

## Still open

- Instagram's profile "Posts" view and a Reel shared to a story were not measured. They crop the
  video or add their own rows, so 15% is not proven for them.
- Corner texts (`PIN_TOP_Y`), list labels and score/topic labels still start at 12%.
- "Title at the top" on a Montage's first draft is still declined: KRI-1985.
- No export was made with the change.

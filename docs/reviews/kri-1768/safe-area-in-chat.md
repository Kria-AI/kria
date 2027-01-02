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
| "Put it at the bottom" | y 0.85, a two-line text under the description | the same spot, or higher when the block would pass 88% |
| An exact spot the apps cover | applied, no word | applied as asked, and the reply names the text and what covers it (EN, DE, TR) |
| An exact spot that is clear | applied | the same |
| An edit that names no place for the text | no move | no move, no word |
| An edit that moves the text sideways only | applied | applied, no word about its height |
| Label and title style positions `top_left`, `top`, `top_right` | y 0.12 | y 0.17 |

Landscape videos and captions are left out. No prompt changed.

The typed op says which was asked, per text. The recordings of the live model show three shapes:
"put the title at the top" sends the word (`position: top`), a corner sends x and y together
(0.08, 0.12), and "down to 85 percent of the frame height" sends the height alone. So the word and a
whole taught corner are named spots and clear the apps; a height alone is exact, is kept, and the
reply says what covers it. The parser keeps the word (`named_spot`) when it turns "top" with a side
into numbers. The creator's message is not read for this.

"The top" is saved as an exact height, so three readers learned it: the receipt that says whether
a text is where it was asked, the repair that takes back a move outside the flagged sections, and
the finished-video review.

## Replay of the incident row

The production title row, through `keep_text_clear_of_apps`. Boxes are the measured text block
(top to bottom, fraction of the height).

| Edit | Result |
| --- | --- |
| y 0.11 (the incident) | stays 0.11, block 0.058-0.162, reply warns about the account name |
| y 0.12 (what the prompt teaches for "top") | y 0.20156, block 0.150-0.253, x stays 0.06 |
| position `top` | the same height and side |

## Still open

- A corner spelled with a side of its own (left, x 0.3, y 0.12; seen once in production for "near
  top left") reads as an exact spot: the text stays at 12% and the reply says what covers it.
- "12% down and 8% from the left" is the taught top left corner number for number, so it reads as
  that corner.
- Instagram's profile "Posts" view and a Reel shared to a story were not measured. They crop the
  video or add their own rows, so 15% is not proven for them.
- Corner texts (`PIN_TOP_Y`), list labels and score/topic labels still start at 12%.
- "Title at the top" on a Montage's first draft is still declined: KRI-1985.
- No export was made with the change.

# KRI-1778: automatic Talking captions fit one row

Linear: KRI-1778 (reported by Emir Erben, 2026-12-06).

## Acceptance (from the issue)

- Automatic phrase/sentence captions are measured with the chosen font and size against the caption box
  actually available inside the video frame.
- A cue too wide for one row is shown as shorter groups in sequence: no stacked rows, and ordinary
  captions are not silently made smaller.
- Every word, punctuation mark and speech time is kept; the chosen alignment is kept.
- Word by Word still shows one word at a time (KRI-1777 owns that mode).
- An explicit rule for unusually long unbreakable words.
- Authored text/layout stays separate from automatic grouping.
- The same groups, timing, alignment and one-row output in editor playback, Save/reopen and the export.

## The rule (server `phone_captions.single_line_pieces`, iPhone `CaptionLineFit.pieces`)

1. Box width = the caption's width, narrowed to the frame (`authored_safe_width` /
   `AuthoredTextFit.safeWidth`) and to the Kria mark's keep-out when the caption sits beside it, minus
   the outline on both sides.
2. Words are grouped greedily while the group measures within the box at the chosen size. Every such
   group is drawn at the chosen size.
3. A word wider than the box on its own is shown alone at the largest size that fits (the usual
   shrink steps), never below 24 px (or the chosen size when that is smaller). Its neighbours keep the
   chosen size.
4. A word still too wide at that floor is split between grapheme clusters into rows that fit at the
   floor, so nothing runs off the frame and no letter or emoji is broken.
5. Timing: a group starts at its first word's spoken start; pieces of one split word share that
   word's time by letters; without usable word times the cue's time is shared by word. Groups are
   back to back and the cue's start and end are unchanged.

Before this change (KRI-1570) words were grouped at min(size, 44 px) and the whole cue was then shrunk
to fit, down to 24 px, so a creator's 120 px caption could be drawn at 58 px.

## Ways it can fail (written before the code)

1. A piece measured to fit still wraps to a second row in the layout.
2. Pieces are grouped at another size than the one drawn, so a line shrinks.
3. A piece of two or more words, or a word that fits, is drawn below the chosen size.
4. A word is dropped, repeated or reordered, or a grapheme cluster is split.
5. An unusually long word shrinks its neighbours or drops below 24 px.
6. The preview's CoreText widths split a line where the saved video's Skia widths do not.
7. The preview and the saved video time a piece differently, so captions jump on Save.
8. A landscape or square canvas, a side alignment or a dragged box is fitted with the portrait centre box.
9. A caption beside the Kria mark runs under it.

## Evidence

- `src/apps/api/tests/pipeline/test_caption_single_line_fit.py`: 13 piece cases (English and Turkish,
  short and long words, TikTok Sans, Anybody, Inter, Montserrat, 78-160 px, boxes 400-1628 px) and 7
  Talking documents (portrait, landscape, square; centre, left, right; dragged box; beside the mark).
  Checks one row at the chosen size, reflow on font, size and box width, the old rule rejected, timing,
  frame bounds, and fixture drift.
- `src/apps/ios/Tests/Fixtures/KRI1778OneLineCaptions.json`: the server's pieces and caption layers.
- `KriaMediaEngineTests.CaptionLineFitTests`: the iPhone engine splits every case exactly as the server
  (texts, sizes, places), every piece lays out on one row, the old rule is rejected, emoji clusters stay
  whole.
- `KriaTests.OneLineCaptionParityTests` (CI only): the editor preview compiles the same pieces, sizes and
  times as the saved video for every document.

## Not covered here

- Narrated and Voiceover captions still use multi-row captions by design
  (`testOneLineCaptionFittingAppliesOnlyToTalking`).
- No physical iPhone export or Save/reopen run with this build yet.

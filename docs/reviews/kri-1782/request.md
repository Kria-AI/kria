# KRI-1782: a very wide word in the full-line word sweep runs past the screen edge

## Original request (Linear KRI-1782, filed 2026-12-06 from the KRI-1777 / KRI-1779 findings)

At large caption sizes the server draws a single word wider than the video at full size, so it
runs off both screen edges. This is the full-line word sweep (the whole line shows and each word
lights up as it is spoken). The iPhone editor draws the same caption smaller, so the first draft
and the edited preview disagree. KRI-1779 measured it on `_WIDE_CAPTIONS` (centred, 1080x1920):
the widest overhang at 160 px is 139 px for TikTok Sans, 231 px for Montserrat Bold and 475 px for
Anybody. At 240 px those reach 476, 614 and 980 px.

## Acceptance criteria (written before the code)

1. A full-line karaoke caption (`effect="karaoke-line"`) never draws a word past the frame edge
   when the word fits there at 24 px: 0 px overhang on `_WIDE_CAPTIONS` up to 240 px for TikTok
   Sans, Montserrat Bold, Anybody and Inter, sweep look and highlighted look alike.
2. The size it picks is the iPhone's (`AuthoredTextLayout.compileHighlightedWords`, KRI-1192):
   only when a word is wider than the caption box, the whole cue steps down
   (`min(size - 1, floor(size * 0.9))`, the KRI-826 rule) until its widest word fits the frame
   room at the anchor (`text_fit.authored_safe_width`), never below `min(size, 24)`.
   Every word keeps one size and stays whole. A shared fixture is asserted on both sides.
3. Rows stay as today (computed at the asked size). Only the size and the positions it drives
   change.
4. A cue whose words all fit the box compiles byte-identically, and so does every other effect.
   The off-state goldens, the KRI-548 watermark guard and KRI-1777's one-word layers are
   unchanged.

Still wrong after a fix: a word past the frame edge; a cue that shrinks although every word fits
the box; a word cut between letters; a size that differs from the iPhone preview.

## Where

- Server: `portable_text_layout._compile_karaoke_overlay` (phone recipe karaoke layers: word
  captions on builds without one-word support or with the highlight unset, highlighted sentence
  captions, song lyrics).
- iPhone: `AuthoredTextLayout.compileHighlightedWords` already does this; it is the reference.
- Talking captions on the single-line path are fitted per piece by KRI-1778 before they reach
  this function. This change covers every other path (narrated, authored timeline, lyrics).

## Ways this could fail (listed before the tests)

1. The cue still draws at the asked size and its wide word leaves the frame.
2. The fit triggers on a cue whose words all fit the box, so ordinary captions shrink and the
   goldens move.
3. The server picks a different size from the iPhone: another step rule, the box instead of the
   frame room, hinted (Linux) widths, or the trigger measured at a different size.
4. Words in one cue end up at different sizes, or rows are re-broken at the new size.
5. A token too wide even at 24 px is cut or dropped, or the compile throws.
6. Positions are computed at the old size, so words overlap or drift off the anchor.
7. Highlight timing (`karaoke.starts`, active-only) changes.
8. Arabic (shaped) cues or forced rows (`karaoke_row_sizes`) break.

## Case matrix

| Case | Where checked |
| --- | --- |
| `_WIDE_CAPTIONS` x TikTok Sans/Montserrat/Anybody/Inter x 120-240 x y 0.62/0.8 x highlight unset/on | cloud `test_a_wide_word_in_a_full_line_caption_never_leaves_the_frame` |
| Sizes match the iPhone (fonts x boxes 0.5/0.85/0.9 x sizes 90-300) | `src/apps/api/tests/fixtures/kri1782_karaoke_fit.json`, cloud + iOS `HighlightedWordsFitTests` |
| Word wider than the box but inside the frame keeps the asked size | cloud test |
| Token too wide at 24 px stays whole at 24 px | cloud + iOS |
| Cues that fit the box are byte-identical | cloud no-change test + existing goldens |
| Timing and highlight unchanged | cloud test |

## Evidence (2026-12-06, local, offline)

- Red control: the new cloud tests against `origin/main`'s `portable_text_layout.py` fail 9 of 10.
  The 10th is the control ("wider than the box but inside the frame keeps the asked size"),
  which passes on both.
- Wrong-content controls (temporary mutations, reverted):
  - fit to the box instead of the frame room: 2 failures;
  - largest whole px instead of the 0.9 step: 1 failure (the parity fixture);
  - hinted widths: passes on macOS (CoreText does not hint). Only Linux CI, which runs the
    fixture test, can show this one.
- iPhone engine (`swift test --arch arm64`, macOS): `HighlightedWordsFitTests` matches all 181
  fixture cases exactly; `AuthoredTextFitTests` passes.
- Cloud: `pytest tests/pipeline/test_phone_karaoke_frame_fit.py` 10 passed. Every test file that
  imports `portable_text_layout`, `phone_captions`, `compile_text_overlay` or karaoke (162 files):
  6647 passed. The only failures are 28 in `tests/services/test_creator_direction_postgres.py`,
  which needs a local Postgres role this machine does not have.
- Before -> after on KRI-1779's corpus (widest overhang past the frame edge, px, at
  120/160/200/240):
  - TikTok Sans: 0/139/307/476 -> 0 everywhere
  - Montserrat Bold: 39/231/422/614 -> 0 everywhere
  - Anybody: 223/475/727/980 -> 0 everywhere

## Remaining gaps

- The cloud Skia karaoke burn (`text_overlay_skia`, cloud renders, not the iPhone) still draws an
  over-wide word at full size. Out of Kria product scope here.
- Both the iPhone and the server shrink only when a word is wider than the box. So an off-centre
  caption (x moved, or a left/right anchor) whose word fits the box but not the room to the frame
  edge still overhangs on both sides. The two sides stay identical.
- Line breaks still differ between the iPhone (CoreText greedy) and the server (balanced wrap) for
  ordinary captions. That predates this change; KRI-1778 covers Talking captions.
- Physical iPhone check of a narrated caption at 160+ px with Anybody (owner: KRI-1782).

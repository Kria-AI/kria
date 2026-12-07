# KRI-1779: iPhone captions: expand the font-size range

## Request

Linear KRI-1779: the caption size slider tops out too soon. Creators want substantially larger
captions, especially Word by Word. Extend the upper end with a meaningful visible increase, keep the usual sizes easy
to pick, keep every saved edit as it is, and do not silently switch caption mode, clip text, or shrink normal cases
back to the old top. Coordinate with Word by Word (KRI-1777) and single-line captions (KRI-1778).

## Acceptance

- One limit: `app/services/editor_limits.py` `CAPTION_SIZE_MIN_PX` 36, `CAPTION_SIZE_MAX_PX` 240 (was 160, kept as
  `CAPTION_SIZE_EARLIER_MAX_PX`), generated into the app's `EditorLimits`. Every reader uses it: the Save models, the
  phone recipe compile, the cloud reburn, chat (`patch_caption_line`, `set_caption_meta`), the editor's size slider,
  pinch, setters and inspector.
- The size slider reaches 240. Sizes 36-160 keep three quarters of its track (`CaptionSize`), so the usual sizes stay
  easy to pick, and every whole size comes back from its own slider position (a saved 78 opens as 78).
- Saved sizes are unchanged: nothing rewrites a stored size on open, and a size the editor offered before compiles
  exactly as before.
- Chat sizes captions past 160 only for an app build whose slider shows it (`LARGE_CAPTION_SIZE_PROTOCOL`); an older
  build, or a message with no build, keeps 160 and reads the same prompt as before.
- A caption sized past 160 still never inks under the Kria mark.

## Fit of a single unusually long word

- Talking (one row, `single_line=True`): KRI-1778 (#2715) shrinks an over-wide word alone with no step cap, down to
  24 px, then breaks it; measured 0 px past the edge at 160-240 on that branch.
- Sentence captions over several rows: the line shrinks to fit the caption box. The renderer's shrink
  (`text_overlay_skia._shrink_to_fit`) stops after six x0.85 steps, about 38% of the asked size, so on `main` at 240
  Anybody Expanded's "Yeldeğirmeni'nde." stops at 89 px where it needs about 73 px and runs 22 px past each edge.
  This PR's `phone_captions._fit_large_caption_size` carries the shrink on until every line fits (or 24 px) for a
  cue sized past 160 only, so every size the editor offered before compiles as it did. The iPhone preview's fit
  (`AuthoredTextFit`) already shrinks to the fit size with no step cap.
- Highlighted words over a full line (`style="word"` without one-word mode, the server's karaoke sweep
  `_compile_karaoke_overlay`) never shrank before KRI-1782: a word wider than the box was drawn at full size,
  already past the frame edge at 140-160 px (TikTok Sans 138 px at 160, Anybody 471 px), while the iPhone preview
  shrinks the whole cue (`compileHighlightedWords`). KRI-1782 (#2718, on `main`) gives the server that same rule at every size;
  nothing in the corpus below passes the edge up to 240 px in TikTok Sans, Montserrat, Anybody and Inter.
  This PR leaves the sweep to it (a second shrink here would make the saved video smaller than the preview).
- Word by Word (one word on screen at a time): KRI-1777 (#2713) fits an over-wide word alone, tested 36-300 px on both
  sides; the corpus below overhangs 0 px at 120-240 in all three fonts. It is on `main`; this PR leaves
  one-word cues to it.
- Checked by `test_a_long_word_past_the_earlier_top_stays_inside_the_frame` (Anybody, TikTok Sans and Montserrat;
  200 and 240; sentence and the highlighted full-line sweep; 0 px past the edge),
  `test_the_long_word_fit_leaves_earlier_sizes_alone` and `test_the_long_word_fit_leaves_the_highlighted_sweep_to_its_own_fit`.

## Measured (PIL, 1080-wide canvas, centre caption box 920 px)

Largest size at which one word still fits the box:

| Font | "so" | "the" | "really" | "amazing" | "everything" |
| --- | --- | --- | --- | --- | --- |
| Anybody Expanded ExtraBold | 527 | 377 | 221 | 156 | 116 |
| TikTok Sans Bold | | | 336 | 222 | 173 |

Server compile before KRI-1782, widest overhang past the frame edge in px (sentence style plus `style="word"` without
one-word mode; all of it is the highlighted full-line sweep except Anybody at 240, 22 px, sentence):

| Size | 120 | 140 | 160 | 180 | 200 | 220 | 240 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| TikTok Sans | 0 | 53 | 138 | 222 | 307 | 392 | 477 |
| Montserrat | 42 | 139 | 236 | 334 | 431 | 528 | 625 |
| Anybody | 218 | 344 | 471 | 597 | 723 | 849 | 976 |

## Failure modes (written before the tests)

1. A clamp still at 160 somewhere (Save model, compile, chat, setter, pinch, inspector) silently shrinks a 161-240
   pick back to 160, or Save refuses it.
2. An existing saved size changes: the new slider writes on open, or a stored whole size does not round-trip through
   the slider track (78 opens as 77).
3. The slider track runs backwards, skips a size, has wrong ends (0 is not 36, 1 is not 240), or gives the usual
   sizes (36-160) less than three quarters of the track.
4. Chat writes past 160 for an older build, whose slider and pinch cannot show it.
5. The chat prompt changes for an older or unknown build, so its recorded answers go stale.
6. The generated Swift limits drift from Python.
7. KRI-1703 left guide: at 240 with a 12 px outline the server's mark pass moves a left caption off its guide, so
   the preview and the saved video differ.
8. Bigger captions ink under the Kria mark.
9. Word by Word at 240 falls back to full sentences (KRI-1777, #2713, on `main`).
10. Pinch cannot pass 160 (its range read the old top).
11. A long word in a sentence caption sized past 160 runs past the frame edge: the renderer's shrink stops after
    six steps.
12. The long-word fit reaches captions at 160 or below, one word at a time cues (KRI-1777's) or the highlighted
    full-line sweep (KRI-1782's, the iPhone's rule).

Where each is checked: see the PR's Evidence section.

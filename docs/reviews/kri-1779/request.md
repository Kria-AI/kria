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

- Talking (one row, `single_line=True`): KRI-1778's caption pieces (on main since #2733) shrink an over-wide word
  alone with no step cap, down to 24 px, then break it; measured 0 px past the edge at 160-240 on #2715's branch.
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

## Tadic's check (#prs, 2026-12-07): build 2207 and the 240 px round trip

Ask: verify that build 2207 (client protocol `EDITORIAL_LAYOUTS_PROTOCOL`, 73) still caps chat at 160 px and that
the new build's (`LARGE_CAPTION_SIZE_PROTOCOL`) 240 px survives preview, Save/reopen and export.

The new build is the one the app ships: `LARGE_CAPTION_SIZE_PROTOCOL` (75 since #2733 took 74 for KRI-1778's
`CAPTION_PIECES_PROTOCOL`), and it also names `captionPieces`, so a Talking cue too wide for one row is shown in
one-row pieces at the size asked. Build 2207 names no `captionPieces` and keeps KRI-1570 (the whole cue shrunk).

Failure modes, written before the tests (`tests/routes/test_kri1779_caption_size_e2e.py`, real routes and
PostgreSQL; `CaptionAnimationTests.testTheLargestCaptionSizeSurvivesPreviewSaveAndReopen`, iPhone, CI only):

- F1 build 2207, or a chat message that names no build, asks for 240: the chat draft, the Save, the reopened edit
  or the export goes past 160.
- F2 the new build asks chat for 240: the draft, the Save, the reopened edit, the next chat turn or the export cuts
  it back to 160.
- F3 the new build's editor Save of 240 is refused or stored smaller.
- F4 the edit the editor reloads (`GET /generative-jobs/{id}/status`) or the next chat turn no longer says 240.
- F5 the recipe the phone exports (`GET /me/jobs/{id}/device-render`) draws a caption that fits one row at 240
  smaller than 240.
- F6 a Talking cue too wide for one row at 240 loses a word, puts a piece on two rows, draws a piece that fits
  at 240 smaller, or draws any piece above the pick.
- F7 a size offered before (78) changes on its way to the export.
- F8 the checks cannot fail. Negative controls: with the phone compile's top back at 160 the export check reads 160;
  with the chat gate opened at build 2207's protocol, 2207's draft reads 240.
- F9 the iPhone preview draws a short line under 240, the Save sends less, or reopening changes the size.

Measured (local PostgreSQL, cues "Hey" and "Hello everyone", chat asked for 240):

| Sender | Chat draft | Reopened | Next chat turn | Export "Hey" | Export "Hello everyone" |
| --- | --- | --- | --- | --- | --- |
| Build 2207 (protocol 73) | 160 | 160 | 160 | 160 | 92, one row (KRI-1570) |
| No build named | 160 | 160 | 160 | 160 | 92, one row (KRI-1570) |
| Build 2219 (74 + `captionPieces`) | 160 | 160 | 160 | 160 | pieces: "Hello" 160, "everyone" 148 |
| New build (75 + `captionPieces`) | 240 | 240 | 240 | 240 | pieces: "Hello" 240, "everyone" 148 |
| New build, editor Save 240 | | 240 | 240 | 240 | pieces: "Hello" 240, "everyone" 148 |
| New build, editor Save 78 | | 78 | 78 | 78 | 78, one piece |

"Hello everyone" does not fit one row at 160 either. Build 2207 draws the whole cue at its one-row size (KRI-1570),
the rule its preview uses (`testTalkingCaptionsFitOneRowWithEachFont`). The new build shows it as two pieces at the
size asked, and "everyone" alone is too wide at 240, so only that word is drawn smaller (KRI-1778, the rule the
iPhone's `CaptionLineFit` previews).

## Tadic's follow-up check (#prs): build 2219, protocol 74 naming `captionPieces`

Build 2219 (TestFlight, `Services.swift` at e80e7c8) sends protocol 74 (`CAPTION_PIECES_PROTOCOL`) and names
`captionPieces`, but its slider stops at 160. The e2e test now sends each build's protocol and features as that build
does (`Build`, `APP_FEATURES`), never derived from the number. Build 2219 replays the 240 control's chat ask (no model
call) and holds 160 at the draft, Save, reopen, next chat turn and exported recipe, with "Hello everyone" in one-row
pieces in order (row above). Failure modes F10-F14 are in the test's docstring. Controls: the same ask from 75 with the
same features keeps 240; with the chat gate opened at 74, build 2219's draft and export read 240; with its
`captionPieces` dropped, the split-cue check fails (the cue comes back as one row).

## Tadic's pre-merge check (#prs, 2026-12-12): build 2219 saves a 240 px edit

The new build (protocol 75) leaves a 240 px caption edit, by chat or by its own slider Save. The creator then opens it
in build 2219 (protocol 74, `captionPieces`) and saves something unrelated. Build 2219 opens the edit from the status
read and its Save sends only the sections it changed (`commitRequest` at e80e7c8); a caption change sends the whole
caption section it loaded (`normalizedCaptionMeta`, which never clamps on load; only its slider and pinch stop at 160).
`test_build_2219_unrelated_save_keeps_a_240_draft_at_240[chat|editor]` replays two such Saves with build 2219's
headers: retyped title text (no caption section), then a caption colour change that echoes the loaded 240. After each,
the reopened edit, the next chat turn by either build and the recipe either build exports all stay at 240, with
"Hello everyone" in 240 px pieces. Failure modes F15-F19 are in the test's docstring. Controls: had build 2219 echoed
its slider's 160 top, every hop reads 160 (`test_negative_control_the_2219_save_check_sees_a_size_cut_to_160`); a
server Save that cut the size to the sending build's chat top fails only the new test (mutation run locally, not
committed). The real-phone check stays on TestFlight after merge.

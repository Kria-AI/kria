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

## One size per sentence (KRI-1955)

At a large size rule 3 drew neighbouring words at very different sizes (at 240 px "var" at 240 and
"sakatlanıyordum" at 84). A build that declares `CAPTION_SENTENCE_SIZE_PROTOCOL` **and** names
`captionSentenceSize` now draws a whole Talking sentence at one size: the largest at which its longest
word fits. Every other build keeps the rule above, unchanged.

- A sentence runs over consecutive caption lines until a line ends it (`captions.text_ends_sentence`,
  `CaptionLineFit.endsSentence`). Speech without any punctuation is therefore one sentence.
- Every caption line of the edit counts, drawn or not (hidden behind a full-screen picture, past the
  end of the video), on both sides; otherwise sizes would change on Save.
- Lines share only with lines of the same chosen size, so a line sized by hand neither gives nor takes.
- A word too wide even at 24 px (a link) is still split there and does not pull its sentence down.
- Word by Word on a Talking video follows the same rule.
- Grouping and box are as above, at the shared size; a caption background is scaled for that size.
- One face per font: when a caption needs letters the chosen font lacks (another script), every
  caption in that font is measured and drawn in the face that covers them all, in the preview and in
  the saved video (`_with_caption_faces`, `NativeEditorRenderCompiler.captionLayers`). When no face
  covers them all (Hangul and Arabic in one edit), each line falls back on its own, on both sides.
- Word by Word: the parity test also compares each word's start and the layer's end, and that every
  word is one whole run shown alone.
- Out of scope: Narrated and Voiceover captions. They keep their multi-row layout, with sizes and
  fallback faces picked line by line in the saved video, for every app build.
- Shared cases: `sentence_documents`, `sentence_layers` and `sentence_ends` in
  `KRI1778OneLineCaptions.json`.

## Which app builds get it (Tadic, #prs 2026-12-07)

An app build from before this change previews the KRI-1570 rule, so the saved video must keep that
rule for it or Save would show different pieces than the preview. The server groups one-row
captions with the new rule only for a build that declares `CAPTION_PIECES_PROTOCOL` (74, from
`scripts/bump-protocol.py caption-pieces`) **and** names `captionPieces` in
`X-Kria-Client-Features` (a build of the same number from another branch has no new preview).
Every other build, and work for no build, gets `_fit_kri1570_single_line_cues`, main's function
kept byte for byte.

Which build a compile is for:
- an editor Save (HTTP): the calling build's headers;
- the first Talking plan (`_run_phone_subtitled_job`): the approving build stamped on the Job
  (`creator_client_protocol` / `creator_client_features`);
- a chat edit's Save (`_claim_approval_dispatch`): the build recorded on the approval.

Proof the mismatch was real: on the fixture's 7 Talking edits the KRI-1570 layers and the new
pieces differ (e.g. the 120 px centred edit: the old rule saves 7 layers with the long cues
shrunk to 47-49 px; the new rule saves 17 one-row pieces, every multi-word one at 120 px). Proof the old output is unchanged: the old-build output equals
main's own `compile_caption_layers` in 141 of 141 comparisons (7 edits x 3 kinds of old build,
plus the `_WIDE_CAPTIONS` corpus at 4 sizes, 5 heights, 3 alignments, compared as full layer dumps).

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
10. An older build (below protocol 74, a 74 build without `captionPieces`, or no build) is saved
    the new pieces, so its preview and the saved video disagree.
11. The KRI-1570 output for an older build changes at all.
12. A build that previews pieces is saved the KRI-1570 rule.
13. A worker acting for a build (first Talking plan, chat edit) groups for the wrong build.
14. A bound build outlives its block, or one request's build reaches the next.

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
- Build gate, same server test module: an older build is saved `kri1570_layers` (pinned from main);
  the two rules differ on these edits (negative control); the header matrix (no build, 73, 74
  without the feature, 74 with it); a Talking Save from each kind of build through
  `prepare_editor_commit`; the first Talking plan through the real dispatch for each Job stamp; a
  structural check that the chat-edit Save runs inside `caption_preview_build`.

## Not covered here

- Narrated and Voiceover captions still use multi-row captions by design
  (`testOneLineCaptionFittingAppliesOnlyToTalking`).
- No physical iPhone export or Save/reopen run with this build yet.

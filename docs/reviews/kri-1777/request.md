# KRI-1777: keep Word by Word from switching to full sentences

## Original request (Linear KRI-1777, Emir, 2026-12-06)

In the iPhone captions editor, select **Word by Word**, choose **Anybody**, and raise the font size
through roughly 120: some captions become full sentences, and the threshold varies by font. During
playback a full sentence can also flash and then go back to one word at a time.

## Acceptance criteria (written before the code)

1. Changing font, size or caption-box width never changes the chosen display mode: in Word by Word
   every cue shows one word at a time, at every size the slider offers (and beyond, for KRI-1779).
2. A word wider than the box is fitted on its own: only that word gets smaller, to the largest whole
   pixel size at which it fits the box (and the frame's room at the anchor), never below 24 px; at
   that floor it stays whole. Its neighbours keep the caption size and position.
3. A cue without usable word timings (none at all, or a timed word holding a space) still shows one
   word at a time, its own words spread evenly across it; it is never drawn as the whole sentence.
4. The iPhone preview (native compile) and the saved video (cloud phone recipe) pick the same sizes.
5. Intentional Sentence display still shows whole sentences; the legacy unset-highlight word style
   keeps its full-line sweep; the single-word off-state goldens are unchanged.

Still wrong after a fix: a cue that becomes a full-line karaoke layer or a fade-in sentence; a long
word cut between letters; a whole cue that shrinks; a word smaller than it needs to be.

## Root cause

- iOS `AuthoredTextLayout.compileSingleWords` returned nil when CoreText broke one word into two lines
  at the box width; `NativeEditorRenderCompiler` then drew the cue as a full-line karaoke layer.
- Cloud `phone_captions._compile_single_word_cue` returned None when a word measured wider than the
  box (or held a space), with the same full-line fallback.
- Anybody is a very wide face: "unbelievable" is 1075 px at 120 px, over the 920 px default box.
- Cloud only: in one-word mode a cue with no `words` became a fade-in sentence layer, while the iOS
  preview spread its words evenly. That is a whole sentence between one-word cues in the saved video.

## Ways this could fail (listed before the tests)

1. Some font/size/box still falls back to the full sentence.
2. The fit shrinks or moves the neighbouring words instead of only the wide one.
3. The wide word is broken into two runs (cut between letters) or refused by the single-word contract.
4. The wide word is smaller than it must be, or still wider than the box when it could fit.
5. Preview and saved video pick different sizes, so the word jumps after Save.
6. A token too wide even at 24 px throws or is cut instead of staying whole.
7. Untimed or space-holding cues still burn as whole sentences in the saved video.
8. Re-timing touches cues whose words spell the text without matching its spaces (CJK-style).
9. Sentence display, the unset-highlight sweep or the off-state goldens change.

## Case matrix

| Case | Where checked |
| --- | --- |
| Anybody / TikTok Sans / Inter x sizes 36-300 x box 0.5/0.7/0.9 x highlight on/off | cloud `test_a_word_wider_than_the_box_...`, iOS `SingleWordCaptionFitTests` |
| Same sizes on both sides (45 cases, exact) | `src/apps/api/tests/fixtures/kri1777_single_word_fit.json`, both sides |
| URL wider than the frame at 24 px | cloud + iOS floor tests, `AuthoredTextFitTests` |
| No word timings / timed word with a space / words that spell the text | cloud `test_a_cue_without_usable_word_timings_...`; iOS editor test uses an untimed cue |
| Sentence display, unset highlight | cloud `test_sentence_display_and_the_unset_highlight_...`, existing goldens |
| Exported frames of a fitted word | iOS `SingleWordCaptionTests.testAWordWiderThanTheBoxExportsAloneAndInsideTheFrame` (macOS AVFoundation export) |
| Full editor path, Anybody/Inter x 96/120/160 x box default/0.5 x highlight | `NativeEditorRenderCompilerTests.testWordDisplayKeepsACueWithAWordWiderThanTheBoxOneWordAtATime` (CI only) |

Not covered here: the box caption shape (chat-set, draws each 1-2-word cue on one box by design) and
EN/TR wording (no text parsing changes).

## Evidence (2026-12-06, local, offline)

- Red control: the new cloud tests against the pre-fix `phone_captions.py` (HEAD~1): 8 of 9 fail; the
  9th is the Sentence/unset control, which passes on both.
- Wrong-content controls (temporary mutations, reverted): the wide word always at the 24 px floor ->
  7 failures; the whole cue shrunk to the wide word's size -> 8 failures.
- Cloud: `pytest tests/pipeline/test_phone_single_word_captions.py` 38 passed; every test file that
  imports `phone_captions` or `single_word` (45 files) 2256 passed.
- iOS engine (`swift test --arch arm64`, macOS): `SingleWordCaptionFitTests`, `SingleWordCaptionTests`,
  `AuthoredTextFitTests`, `DesignedTextAnimationTests` all pass; the parity fixture matches exactly.
- Not run locally (disk rule for this batch): the app unit test in `NativeEditorRenderCompilerTests`
  runs in PR CI only.

## Remaining gaps

- Physical iPhone check of preview, Save/reopen and exported frames with Anybody at 120 and a second
  font (owner: KRI-1777).
- Sibling KRI-1778 (one-line fit) and KRI-1779 (larger size range) reuse the fit rule above.

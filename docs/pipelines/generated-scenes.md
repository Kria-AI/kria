# Generated scenes: document, checker and server renderer

A generated scene is a short silent 1080x1920 MP4 made on the server from a
scene document. The phone plays it as an ordinary video, so a better scene
needs no app release. This file is the contract for the later steps in the
Generated scenes project (P-KRI-30): the render task (KRI-1706) and the
designer agent (KRI-1707) import the names below and nothing else.

Step 1 (KRI-1705) ships the document, the checker, the renderer and five
hand-written reference scenes. Nothing calls them yet, so there is no flag.

## Stable Python surface

| Name | Module | What it does |
| --- | --- | --- |
| `SceneDoc` | `app.pipeline.scene_doc` | The pydantic document. Parse model output with `SceneDoc.model_validate`. |
| `check_scene_doc(doc)` | `app.pipeline.scene_doc` | Takes a `SceneDoc` or a raw mapping. Returns `SceneCheck(doc, repairs, errors)`. `ok` is true when there are no errors. `doc` is the repaired document. |
| `SceneIssue` | `app.pipeline.scene_doc` | One repair or error: a stable `code`, a JSON `path` and a sentence a model can act on. |
| `SceneDoc.asset_ids()` | `app.pipeline.scene_doc` | Every picture `asset_id` the document draws. |
| `render_scene(doc, out_path, *, assets=None, render_scale=1.0)` | `app.pipeline.scene_render` | Checks, renders and encodes. Returns a `SceneReceipt` (render seconds, renderer timings, one `TextVerdict` per text, the checker's repairs). Raises `SceneCheckError` (carries the `SceneCheck`) when the checker refuses and `SceneRenderError` (carries the receipt when there is one) when the renderer fails or the drawn text is clipped or unreadable. Writes `out_path` only on success. |

`scene_doc` imports no settings, storage or renderer code, so an agent can use
it without the worker environment. `scene_render` needs the worker image
(Deno, the CanvasKit cache, FFmpeg and the font bundle) and the API settings.

`assets` maps each `asset_id` the document uses to a local image file. The
caller owns downloading and ownership checks. `render_scene` bounds each file
with the same still-image normalization the motion lane uses.

`render_unchecked` skips the checker. Only the verifier's negative controls use
it.

## The document

All lengths are design units on a 1080x1920 canvas, whatever size the frames
are rendered at. Frames are integers at 30 fps.

- `duration_frames`: 60 to 240 (2 to 8 seconds).
- `background`: one of `solid` (`color`), `gradient` (2 to 4 `colors`, `angle`
  in degrees), `picture` (`asset_id`, `dim`, `zoom`) or `field` (a moving
  `dots` or `grid` pattern: `color`, `ink`, `ink_opacity`, `speed`).
- `nodes`: drawn in order, back to front. At least one.

Every node has an `id`, a centre (`x`, `y`), `scale`, `rotation` (degrees),
`opacity`, `draw` (0 to 1) and optional `keyframes`. `keyframes` maps a
property (`x`, `y`, `scale`, `rotation`, `opacity`, `draw`) to a list of
`{frame, value, easing}`. Before the first key the property holds the first
value, after the last key it holds the last value. The easing on a key shapes
the segment that arrives at it. Easings: `linear`, `ease-in-cubic`,
`ease-out-cubic`, `ease-in-out-cubic`, `ease-out-back`, `hold`.

`draw` reveals a node: it trims strokes (lines, arrows, paths, rect and circle
outlines, with a path's marker riding the trimmed end), wipes a picture from
the left, and reveals text from its reading start. Fills ignore `draw`; fade
them with `opacity`.

Primitive nodes:

| Type | Fields |
| --- | --- |
| `text` | `text`, `font` (registry family), `size`, `color`, `width` (box width), `max_lines`, `align`, `line_height`, optional `backing` (`color`, `padding`, `radius`), optional `on` (id of the filled node it sits on), optional `counter` (`from_value`, `to_value`, `decimals`, `prefix`, `suffix`) |
| `rect` | `width`, `height`, `radius`, `fill`, `stroke`, `stroke_width` |
| `circle` | `radius`, `fill`, `stroke`, `stroke_width` |
| `line` | `points` (relative to the centre), `smooth`, `color`, `width` |
| `arrow` | as `line`, plus `head` (head length) |
| `path` | `points`, `smooth`, `closed`, `fill`, `stroke`, `stroke_width`, optional `marker` (`radius`, `color`) |
| `picture` | `asset_id`, `width`, `height`, `radius`, `fit` (`cover` or `contain`) |
| `group` | `children`: child centres are relative to the group's centre; transforms and opacity compose |

A text box is `width` wide and `max_lines * size * line_height` tall, centred
on the node. The renderer wraps inside the box and shrinks the size until the
text fits, never below the readable minimum. A counter replaces the text with
the counted value; its `draw` drives the count instead of a reveal.

Ready-made parts compile to groups of primitives:

| Type | What it draws |
| --- | --- |
| `pitch` | A portrait football pitch in its box with 11 players placed by `formation`, numbered, optional names |
| `list` | Up to six rows, numbered badges, rows entering one after another |
| `big_number` | A large counted value with prefix, suffix and an optional label |
| `route` | An optional land shape and a route drawn on, with start and end pins and labels; points are fractions of the part's box |
| `comparison` | Two panels side by side with a title and a value each, and an optional "vs" badge |

Parts take `start_frame` and their own entrance timing; their own keyframes
move the whole part.

## The checker

`check_scene_doc` parses, then compiles parts and groups to primitives, then
samples every frame. It repairs what has one clear fix and refuses the rest.

| Rule | Verdict | Code |
| --- | --- | --- |
| Schema violation (unknown field, bad colour, NaN, out-of-range number) | refuse | `invalid` |
| No nodes | refuse | `invalid` |
| More than 96 primitives after parts and groups expand, or more than 24 text primitives | refuse | `too_many_nodes`, `too_many_text` |
| Groups nested deeper than 3 | refuse | `group_too_deep` |
| Two nodes with one id | refuse | `duplicate_id` |
| Keyframes out of frame order | repair: sort | `keyframe_order` |
| Two keyframes on one property at one frame | repair: keep the last | `keyframe_duplicate` |
| A keyframe outside `0..duration_frames` | refuse | `keyframe_out_of_range` |
| A font not in the registry | repair: `Inter` | `unknown_font` |
| A font that cannot draw the text (Turkish letters, a non-Latin script) | repair: the registry's whole-run fallback | `glyph_fallback` |
| No registry font can draw the text | refuse | `glyphs_missing` |
| Text outside the safe frame or in the caption zone while visible | refuse | `text_off_canvas`, `text_in_caption_zone` |
| Text below 36 units at its most visible frame | refuse | `text_too_small` |
| Text that never reaches 0.6 opacity | refuse | `text_never_visible` |
| Text contrast under 4.5:1 (3:1 at 64 units and up) against what it declares it sits on | repair: black or white ink | `low_contrast` |
| Still under the contrast bar after the repair | refuse | `low_contrast` |
| `on` names no earlier filled node | refuse | `unknown_on` |

The safe frame is 54 units from the sides, 96 from the top, and the caption
zone starts at `CAPTION_BAND_TOP_FRAC` of the height
(`app/pipeline/phone_subtitled_lanes.py`), because captions keep running
over a scene that covers the creator's words. Visible means a composed
opacity of at least 0.02. The checker measures the declared text box, not the
glyphs, so a box that passes is a box the renderer can fill.

## The renderer

`render_scene` compiles the checked document to a render plan, runs
`src/packages/motion-runtime/server/render-scene.ts` in Deno and pipes its
stdout (raw RGBA frames, nothing else) into FFmpeg's stdin. Python owns all
keyframe and group maths: the plan carries one affine matrix, opacity and
`draw` value per primitive per frame (one value when it never changes). The
Deno side only lays out text and draws.

- Deno runs `--cached-only --no-config --node-modules-dir=none` with read
  access to the runtime package, the Deno cache, the fonts and the request
  directory, and write access to the request directory only. No network, no
  subprocess, no environment.
- Text uses the CanvasKit Paragraph API with the registry font first and Noto
  Color Emoji second, so shaping, bidi and emoji come from HarfBuzz and ICU.
  RTL text gets an RTL paragraph.
- The encode is the final output: `_encoding_args(preset="fast")`, bt709
  matrix and tags, `-movflags +faststart`. `render_scale` below 1 renders
  smaller frames and FFmpeg scales them to 1080x1920.
- The scene renderer is not part of `MOTION_RUNTIME_HASH`, the Creator Block
  catalog or the iOS bundle: nothing under `src/packages/motion-runtime/src/`
  changes for it.

After the frames, the renderer measures each text primitive at its probe
frame (the middle of its longest fully-visible run): the fitted size, the
measured glyph box, unresolved codepoints, the drawn ink box with the text
drawn alone, and the luminance of everything else under that ink box.
`SceneReceipt.text` turns those into verdicts. A clipped, overflowing,
too-small, low-contrast or tofu text fails the render.

## Failure list (written before the code)

Each case has one declared verdict. `make verify-scenes` runs every one.

| Case | Expected |
| --- | --- |
| Empty or whitespace-only text | refuse (`invalid`) |
| Emoji in text ("⚽ 3-1 🔥") | render in colour; no unresolved codepoints |
| Turkish dotted and dotless i ("İstanbul ışığı") in a face that lacks them | repair the face (`glyph_fallback`), render with no tofu |
| RTL Arabic | render as an RTL paragraph in Noto Sans Arabic; no unresolved codepoints |
| RTL Hebrew (no registry face draws it) | refuse (`glyphs_missing`) |
| 0 nodes | refuse (`invalid`) |
| Exactly 96 primitives | accept and render |
| 97 primitives | refuse (`too_many_nodes`) |
| 8 seconds (240 frames) | accept; the MP4 has exactly 240 frames |
| 241 frames | refuse (`invalid`) |
| Overlapping keyframes (one property, one frame, twice) | repair (`keyframe_duplicate`): the last key wins |
| Keyframes out of order | repair (`keyframe_order`) |
| A keyframe past the end | refuse (`keyframe_out_of_range`) |
| Renderer crash mid-stream | `SceneRenderError`; no file at `out_path` |
| Short frame count in the MP4 | `SceneRenderError` |
| A 6-second scene on a zooming picture background (the slowest draw path) | renders in under 60 s at the worker's size |

Negative controls skip the checker and must fail the render verdicts: text
pushed past the canvas edge, text in the caption zone, grey text on a black
background, a long word in a one-line box that cannot fit, and text drawn
below the readable size.

## Verification

```bash
make verify-scenes
```

Builds the prod image and runs `python -m app.cli.verify_scenes` with
`--cpus=4 --memory=4g`, the shared-cpu-4x worker's size. It writes
`.scene-verify/` with `report.json`, `montage.png` (three decoded frames per
reference scene, then the failure-list and control stills) and one MP4 per
reference scene. The report records render seconds per scene and the cgroup
CPU and memory limits it ran under. It exits 1 when a reference scene fails,
a failure-list case deviates from the table above, a control passes, or a
6-second scene takes 60 seconds or more.

## The designer (KRI-1707): `app/agents/scene_designer.py`

A prompt and the creator's spoken passage become a checked `SceneDoc`. Dark: nothing calls it
yet (KRI-1706 renders the document, KRI-1709 asks for it).

```python
design_scene(
    input: SceneDesignInput,          # language, prompt, passage words with times, kept facts, look
    *, client=None, ctx=None,         # default_client(); pass the job's RunContext
    model=None, thinking_level=None,  # a compare arm; default SCENE_DESIGNER_MODEL, "medium"
) -> SceneDesign                      # outcome, doc, reason, calls, turns, repairs, facts
```

- **Input.** `SceneDesignInput(language, prompt, passage=[PassageWord(text, start_s, end_s)],
  facts=[str], look=SceneLook(font, ink, accent, background))`. The passage's span is the
  scene's length (60 to 240 frames); the server owns `duration_frames`. The prompt is the idea
  she picked or wrote, so its figures count as hers.
- **Answer.** `{"scene": SceneDoc, "facts": [{"shown", "source", "quote"}]}`: data only, no
  response schema (the recursive document is checked by `check_scene_doc` instead).
- **Gates, in order.** Duration set by the server; faces outside `SCENE_FONTS` set to the edit's
  face; `check_scene_doc`; then `scene_design_rules`: no pictures (`picture_not_offered`), no
  emoji (`emoji_not_offered`: the colour emoji face exists only in the worker image), text
  that fits its box at the smallest size (`text_overflow`, measured with the face's advance
  widths because the checker measures only the box), and facts from her words
  (`ungrounded_number`, `quote_not_found`).
- **Facts.** Every digit group on screen (including a pitch formation and a counted value) must
  appear in her passage, a kept fact or her prompt, or in a citation whose quote is verbatim in
  the named source (case, Turkish i and accents folded). The model maps spoken numbers to digits
  in its citation; no number words or language tables live in code (DECISIONS.md 2026-10-21).
  Not caught: an uncited invented name (no digits), a real quote cited for the wrong number, a
  wrong claim built from her words, and pitch shirt numbers (skipped as slot numbers, though
  they sit beside real names). `test_an_uncited_invented_name_is_not_caught_by_the_server`
  keeps the first gap visible. Open for KRI-1709: the prompt counts as her words because she
  picks or writes it, but if Kria proposes the prompt, a figure the proposing model invented
  would ground itself; the idea step must ground its own figures or pass them as kept facts.
- **One repair, then the fallback.** A refused answer goes back once with its codes, paths and
  the previous answer; the checker's black-or-white ink flip (`low_contrast`) also earns that
  turn and is accepted on the last one. A second refusal gives `simplified`: her own words, page
  by page as she says them, in the edit's face and ink. At most two paid calls, each reserved
  on the cost ledger by the agent runtime. Provider errors, refusals and budget stops raise.
- **Zero-call outcomes.** No passage (`no_passage`) and a letter no bundled face draws
  (`unsupported_script`, Hebrew today) return before any call.
- **Taste.** The `scene-design` skill plus `prompts/scene_teardowns.json` (five teardowns, each
  with the reference scene as its English example and a Turkish scene of its own; authored from
  the references, not from creator videos). The catalogue and limits in the prompt are rendered
  from the schema. `prompt_version` fingerprints all of it.
- **Faces.** `SCENE_FONTS` is Inter and Noto Sans Arabic Bold, the faces with a passing scene
  render. The taste rulings ask for editorial serifs; a serif joins once it has a passing render
  in `make verify-scenes`. Open decision for Emir.

Failure list: the module docstring. Checks: `tests/evals/test_scene_designer_evals.py` (free
structural replay of ten hand-authored cassettes, five kinds in English and Turkish, and every
failure-list case through the real loop with the provider replayed).

### Blind compare (Emir's)

```bash
python -m app.cli.compare_scene_models estimate                                   # free
python -m app.cli.compare_scene_models controls --json-out fit-controls.json      # free: fit rule vs renderer
python -m app.cli.compare_scene_models build --mode replay --out .scene-compare   # free: checks the tool
python -m app.cli.compare_scene_models build --mode live --passages <ids> \
  --test-run-id scene-compare-<date>-<n> --max-cost-usd 2 --approve-reservation --out .scene-compare-<n>
python -m app.cli.compare_scene_models score --key .scene-compare-<n>/key.json --picks picks.json
```

`build` runs the 20 fixed passages (`tests/evals/scene_designer/compare_passages.json`, ten
English and ten Turkish) through the real loop once per arm and draws three stills of each scene
with the real renderer (measure-only). The board (`index.html`, `montage.png`) shows the arms as
letters in a random order per passage; `key.json` is sealed by its sha256 on the page. Live mode
needs `AI_COST_CONTROL_ENABLED=true` with a migrated ledger database (tests/evals/README.md), and
the OpenAI and Anthropic budgets for the Sol and Sonnet arms. The ledger stops a run at its
approved cap; arms run per passage, so a stop leaves at most one row incomplete, and `score`
leaves out every row where an arm errored. `--arms` takes registered models only.

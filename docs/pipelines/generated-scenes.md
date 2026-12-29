# Generated scenes: document, checker and server renderer

A generated scene is a short silent 1080x1920 MP4 made on the server from a
scene document. The phone plays it as an ordinary video, so a better scene
needs no app release. This file is the contract for the later steps in the
Generated scenes project (P-KRI-30): the render task (KRI-1706) and the
designer agent (KRI-1707) import the names below and nothing else.

Step 1 (KRI-1705) ships the document, the checker, the renderer and five
hand-written reference scenes. Step 2 (KRI-1706) makes a scene into a video in
the creator's Visuals and places it full screen over a Talking edit, behind
`GENERATED_SCENES_ENABLED` (see "Making and placing a scene" below).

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

- `duration_frames`: at least 60 frames. The upper bound is the shared editor timeline in seconds multiplied by 30 fps.
- `background`: one of `solid` (`color`), `gradient` (2 to 4 `colors`, `angle`
  in degrees), `picture` (`asset_id`, `dim`, `zoom`), `transparent` or `field` (a moving
  `dots` or `grid` pattern: `color`, `ink`, `ink_opacity`, `speed`).
- `nodes`: drawn in order, back to front. At least one.

Transparent scenes draw letters directly over the footage. The compiler removes text
backings after expanding groups and parts, including any supplied by the designer.
The server stores two synchronized H.264 tracks in one
`.scene-alpha.mp4` file. The first holds color and the second holds opacity. The iPhone
uses the mask in preview and export so footage shows through. This requires protocol 72
and the `sceneAlpha` feature. Run `src/apps/api/.venv/bin/python scripts/ios/verify-scene-alpha.py`
on macOS to check both paths against moving graphics and a changing background.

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
| 12 seconds (360 frames) | render all 360 frames |
| One frame past the editor timeline | refuse (`invalid`) |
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

## Styles and taste (scene taste, 2026-12-12)

The designer picks one named style per scene from `app/agents/skills/scene-design/styles/*.md`
(Field, Board, Index), carried in the payload's `styles`. A style file is rules (ground, type,
composition, motion, bans), never a fixed layout. The face menu is `SCENE_FONTS`
(`scene_design_rules.py`): Inter and four display faces (`STYLE_FONTS`: Anybody, Big Shoulders
Display, Archivo Black, Bricolage Grotesque) plus Host Grotesk for labels; every face needs a
passing Turkish render. The five reference scenes and their teardowns were restyled to these
styles and the old dashboard look is on the banned list in `scene-design/SKILL.md`. See-through
scenes are whole-frame washes or a light dim, never a panel over part of the footage.

Judging and changing taste: the developer skill `.agents/skills/scene-taste/` and the board tool
`python -m app.cli.scene_review_board` (see its docstring). Prod frame-check failures are mostly
`off_idea` verdicts on scenes that only show her sentence, so "show the thing" lives in the skill
and the proposer prompt (`scene_proposer.txt`: the `shows` line must name something to draw).

### Real photos (scene photos)

A named real person or place can be shown as their photo: `app/services/scene_photos.py`, behind
`SCENE_PHOTOS_ENABLED` (default `false`; apply with a fly secret and a restart of api and worker).
It is free (no ledger, no generated image) and resolved BEFORE the designer runs:

1. The proposer may set `photo: {name, said, kind}` on an idea (`name` the full name when her words leave no doubt, `said` as spoken) (only when the input says photos are
   offered). `scene_ideas._photo_of` keeps it only when `said` is spoken in the idea's quote, its words are words of `name`, and
   `photo_options` (Wikidata-matched, one entity) has photos; otherwise the idea is dropped
   (`no_photo`), unless she asked for it, which keeps the idea without a photo.
2. At the make, `scene_photos.fetch` downloads one file from `upload.wikimedia.org` (https, no
   redirect, 12 MB cap), applies EXIF, re-encodes a PNG (the renderer rejects some JPEGs) and
   stores it as a ready Visuals image (`analysis.source == "wikimedia"`, with the source URL and
   entity for later credits, KRI-1774). A retry finds it by its own key and downloads nothing.
3. The designer is offered it as `photo` (id, shape, size, never the asset id) with the
   `photo-wash` and `photo-card` styles, which are sent only then. It draws it by `asset_id:
   "photo"`; `scene_pictures.realize` swaps in the Visuals id. No ask, no `pictures` entry.

The designer must draw the photo (`photo_not_drawn`) at least 480 by 600 (`photo_too_small`); either sends the answer back once. A photo that cannot be stored fails the make as `design_failed` before any paid design. Failure

Two more rules send the answer back once (2026-12-16, from a real thread). `line_over_text`: a line or arrow drawn across a text node in a colour under 3:1 against it (a yellow strike over a white figure) would only fail at render, where the retry repeated it. `plain_captions`: three or more text nodes only, one face, sizes within 1.5x, is her words again; it needs a figure, shape, picture or a jump in scale. The proposer no longer offers a comparison unless both sides have a value in her words. When the designer cannot satisfy its rules in two calls the model-free fallback of her own words is still placed (a decision left open: it looks like captions).
list S1 to S11: the docstring of `scene_photos.py`; tests `tests/services/test_scene_photos.py`
and `tests/routes/test_scene_photo_chain.py`.

## The designer (KRI-1707): `app/agents/scene_designer.py`

A prompt and the creator's spoken passage become a checked `SceneDoc`. The scene set's backend
(`app/services/scene_set_backend.py`, KRI-1723) calls it for each picked scene.
Claude Opus 5.5 designs new scenes, prompt edits, retries and repairs at medium effort.
Changing only the words skips the designer. The scene proposer and frame checker choose
their models separately. Configure `ANTHROPIC_API_KEY` on services that design scenes.
With cost control enabled, design calls count against `AI_ANTHROPIC_MONTHLY_BUDGET_USD`
and live comparisons also need `AI_ANTHROPIC_EVALUATION_BUDGET_USD`.

```python
design_scene(
    input: SceneDesignInput,          # language, prompt, passage words with times, kept facts, look
    *, client=None, ctx=None,         # default_client(); pass the job's RunContext
    model=None, thinking_level=None,  # a compare arm; default SCENE_DESIGNER_MODEL, "medium"
) -> SceneDesign                      # outcome, doc, reason, calls, turns, repairs, facts
```

- **Input.** `SceneDesignInput(language, prompt, passage=[PassageWord(text, start_s, end_s)],
  facts=[str], look=SceneLook(font, ink, accent, background))`. The server sets `duration_frames` from the booked window,
  including silence. Older requests fall back to the passage span. The prompt is the idea
  she picked or wrote, so its figures count as hers. `earlier` (Try again only, KRI-1713) is the
  scene she is replacing, built by `earlier_scene(stored_doc)`. It adds a `try_again` key (a fixed
  ask for a clearly different scene, with the earlier background type and node kinds) and
  `untrusted.earlier_words` (its words, never a fact source). Without it the request is
  byte-identical to before, so the pinned cassettes still replay.
- **Answer.** `{"scene": SceneDoc, "facts": [{"shown", "source", "quote"}]}`: data only, no
  response schema (the recursive document is checked by `check_scene_doc` instead).
- **Gates, in order.** Duration set by the server; faces outside `SCENE_FONTS` set to the edit's
  face; `check_scene_doc`; then `scene_design_rules`: pictures only as many as she agreed to,
  asked for and cited (`picture_not_offered` and the rest, KRI-1714, `scene-pictures.md`), no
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
  keeps the first gap visible. The prompt counts as her words only when she wrote or edited it
  (`prompt_is_hers`, KRI-1723): an idea's line as the proposer wrote it is not a fact source, so a
  figure the proposer invented cannot ground itself. The payload says so (`prompt_by`: `creator`
  or `kria`, KRI-1731), and the prompt and skill tell the model never to cite Kria's line; a
  model that still does is refused `quote_not_found` and repaired once, as before.
- **Look** (KRI-1731). The scene set passes the edit's own look (`services/scene_look.py`): her
  captions' face, ink and lit-word colour as the accent, from the edit as a chat turn sees it now.
  A face outside `SCENE_FONTS` is set in the menu's face (Inter); the look's colours are kept.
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
the OpenAI and Anthropic budgets for the Sol, Opus and Sonnet arms. The ledger stops a run at its
approved cap; arms run per passage, so a stop leaves at most one row incomplete, and `score`
leaves out every row where an arm errored. `--arms` takes registered models only.

## Making and placing a scene (KRI-1706)

A scene is asset generation, not a video render. It makes no Job, calls no
provider, and the creator's edit is still rendered on the phone. So the cloud
render policy (`CLOUD_RENDER_EXECUTION_ENABLED`, native-device-only mode) never
refuses one.

### Switches

| Setting | Default | Meaning |
| --- | --- | --- |
| `GENERATED_SCENES_ENABLED` | `false` | Kill switch. Off: no scene is offered or made, and a queued render fails as `scenes_disabled`. |
| `GENERATED_SCENES_USER_IDS` | `[]` | JSON list of account ids; `["*"]` admits every account. Never a comma list. |
| `GENERATED_SCENES_DAILY_LIMIT` | `20` | Scenes one creator may start in 24 hours, failed ones included, except one refused `visuals_full` (her Visuals filled while it was made, KRI-1727): she gets nothing for it, so only its Retry counts. A remake or fallback after a failed frame check (KRI-1732) is part of the scene she started: it does not count and is never refused by the limit. A change of a made scene counts like any scene, an Edit words change included: it holds the render worker (decided by Emir, 2026-12-03). A scene she names in chat is made at once and counts like any make. |

`generated_scenes_available(user_id)` also needs the full-screen video card a
Talking edit already has: `PHONE_SUBTITLED_FULLSCREEN_OVERLAYS_ENABLED` and
`phone_subtitled_video_overlays_supported()` (which needs `visualVideos`
verified). The native capability is `generated_scenes` in
`GET /creation-threads/capabilities`. Apply: Fly secrets, then restart api and
worker.

The budget is worker time, not provider credit: rendering spends nothing on a
provider, and the credit ledger (`ai_cost_control`) only books OpenAI and
Anthropic calls, so a scene makes no reservation. The daily limit bounds how
long one creator can hold the one shared render worker. The designer (KRI-1707)
and pictures (KRI-1714) are paid and reserve their own calls.

### Python surface for the later steps

| Name | Module | What it does |
| --- | --- | --- |
| `SceneRequest(client_event_id, prompt, title, scene)` | `app.services.generated_scenes` | One scene to make. `scene` is the raw document. |
| `request_scene(db, *, owner_id, item_id, body)` | same | Checks the document, records a `scene` operation and publishes the render. A repeat of the same event returns the first operation (and publishes again while it is still `pending`). Raises `SceneRefused(code, message)`: `scenes_unavailable`, `idempotency_conflict`, `scene_check_failed`, `scene_picture_missing` and `too_many_pictures` (a picture that is not a ready image of the item, more than two; KRI-1714, `scene-pictures.md`), `scene_limit_reached`, `visuals_full` (KRI-1727; a repeat of an earlier event still returns its operation). |
| `operation_response(operation)` | `app.services.generated_media` | The status shape the generated-media routes already return. `GET /plan-items/{item}/generated-media/{operation}` and `/by-event/{event}` read scenes too. |
| `scene_source(db, *, owner_id, item_id, asset_id)` | `app.services.generated_scenes` | The document, prompt and title a ready scene was made from. |
| `scene_words(doc)`, `reword(raw, edits)` | `app.pipeline.scene_words` | A scene's words by key, and the stored document with new words, checked as a designed scene is (KRI-1713, see `scene-sets.md`). |
| `add_overlay` with the scene's pool id | chat editor ops | Places it full screen; `display_mode: pip` is refused. |

### Lifecycle

```
pending --claim--> rendering --admit--> ready
pending | rendering --refused, render, storage, kill switch--> failed
rendering --its frames fail the look (KRI-1732)--> failed (scene_frames_failed)
rendering, lease expired (worker died) --claim again, at most twice--> rendering
pending | rendering, untouched for 45 minutes --reconcile--> failed (scene_render_lost)
```

- `tasks.render_generated_scene` runs on `overlay-jobs`, a render-worker queue,
  so publishing wakes the autostopped worker; never on `light`. Soft and hard
  limits are 420 s and 480 s; the hard limit is the claim lease, and the
  renderer's own subprocess timeout (300 s) fires first.
- A redelivery inside the lease waits (a Celery retry at the lease's end). One
  after it renders again; the first worker's late finish is fenced off by the
  attempt number, so there is never a second Visuals row.
- `reconcile_generated_media` never marks a scene `unknown` (the image rule after
  5 minutes): a scene may wait behind a long render.
- Failure codes: `scene_check_failed`, `scene_render_failed` (renderer error, or
  a file the phone could not compose), `scene_picture_missing` (a picture it draws left Visuals),
  `scene_frames_failed` (its frames failed the look, KRI-1732), `storage_failed`,
  `scene_admission_failed`, `scene_render_timeout`, `scenes_disabled`,
  `scene_render_lost`, `enqueue_failed`, `visuals_full` (her Visuals filled
  before its turn or while it was drawn, KRI-1727). Storage retry does not apply:
  a scene keeps no bytes, its document makes it again.
- `visuals_full` after the render (KRI-1727 review): the room is checked again before the file
  is stored, so a scene that lost the 100th place while it was drawn is never stored. If the
  place goes between storing and the admission's locked check, the admission refuses it and the
  task deletes exactly the stored generation (`_drop_stored`; a failed delete is logged as
  `generated_scene_refused_file_kept`). The phone shows "Your Visuals are full. Remove one, then
  tap Retry." on the row. Race tests on real Postgres: `tests/routes/
  test_scene_visuals_full_race_kri1727.py`.

### The Visuals row

Admission runs the bind-time probe (`probed_phone_video`) on the encoded bytes
and requires an upright 1080x1920 frame as long as the document, so a scene
fails when it is made, never when an edit binds it. The MP4 is stored
immutably at `users/{user}/plan/{item}/pool/{operation}/{sha256}.mp4` and read
back to prove its digest. It becomes a `PlanItemAsset` with `kind="video"`,
`status="ready"`, the probed duration, and `analysis.source = "generated_scene"`
with the codec facts a pool video records, `has_audio: false`, and the title
(or prompt) as its description. It skips pool analysis. The poster comes from
the same task that backfills any video's. The operation keeps the checked
document (`scene_doc`) and the prompt (`request_metadata.prompt`).

A scene shows only where she places it: a scene card, a scene segment, or a
Montage's own scene clip (KRI-1727). Every reader that picks Visuals on its own,
or shows them to a model, skips rows with that source through
`generated_scenes.not_a_scene()` (SQL) or `without_scenes()` (rows already
loaded): the creator manifest and its mirrors (clip intents, the turn's media
snapshot, the preparation snapshot, the phone destination's kinds), the unified
montage and its dispatch gate, the guided story pool and the direction digest it
is checked against, the edit guide, the speaker-background pool, slides from
"all my Visuals", Smart Captions, the cloud and Talking overlay matchers, the
visual-block planner, the stale-analysis refresh and on-demand clip questions.
Readers by id (a scene card, a slide she picks, a background she names) and
book-keeping (quota, retention, erasure, admin) still accept it. Mirrors skip it
on both sides, so a new scene never changes the manifest hash or a proposal's
media digest. `tests/test_scene_pool_readers.py` lists every pool reader with
that decision and fails when a new one is not listed;
`tests/services/test_scene_readers_kri1727.py` runs the skipping ones on
Postgres. Chat cannot move a placed scene on top: `add_overlay`,
`set_overlay_display` and `patch_overlay` refuse `pip` for a scene card, and
"put my pictures on top" leaves it full screen. A card is known by its path
(`scene_video_path`), since a Save's runtime passes no pool.

A scene takes one of the item's 100 Visuals places, counted the way uploads are
(`visual_pool_capacity`): a request for full Visuals is refused, the render
checks again before drawing, and admission takes the place under the item's
row lock the upload routes take, so it is never the 101st row. It lives under the
owner's pool prefix, so retention and account erasure treat it like any other
Visual.

### Placement

`generated_overlay_pool` lists ready scenes of the item as `kind: "scene"` (with
`duration_s`) in the editor snapshot's `overlays.asset_pool`, next to accepted
generated images, each behind its own switch. With scenes off the pool is
byte-identical to the image-only pool. `add_overlay` on a scene writes a
full-screen video card (`clip_trim_start_s: 0`). The card's window is what the
render shows: a passage shorter than the scene cuts the scene at the passage's
end, and a longer passage gets the speaker back when the scene ends
(`_compile_fullscreen_track` never holds a last frame). A Save pins the scene's
exact bytes as a video visual; the device recipe plays it on the
`subtitled-fullscreen` track, muted, while the speaker's own track and audio run
unchanged under it.

### Trimming a placed scene (KRI-1790)

On the iPhone a placed scene's edges trim it the way a clip's edges trim its footage. What a trim
may change depends on how the scene plays:

| Mode | Where it lives | Trim | Underlying footage and neighbours |
| --- | --- | --- | --- |
| Over the video: full screen (a cover) or on top, Talking and Voiceover | `media_overlays` video card | Both edges, inside the scene's own first and last frame | None move. The speaker (or her footage) and her voice play on under the card, so a second trimmed away shows her take. Captions, text, sounds and other cards stay where they are. |
| Its own part of the video (a paused take, KRI-1715) | `media_overlays` row, `display_mode: segment` | Locked | The pause is always the whole scene: the Save refuses any other length (`length_changed`) and every later lane was rippled by `L`. A trim would need a source window on the insert and a re-ripple first. |
| A clip of a Montage (KRI-1717) | guided v2 slot `scene-<asset id>` | Locked, and not shown by any iPhone build yet (KRI-1741) | The Save refuses a changed length (`length_changed`); every later clip and the song's cuts moved by `L`. |

For a scene over the video (`NativeSceneTrim`, `NativeEditorSession.sceneTrimContext`):

- **Leading edge.** `start_s` and `clip_trim_start_s` move by the same amount, so the scene's frames
  stay on the video's clock: in drops its first frames, back out brings them back. It stops at the
  scene's first frame (`clip_trim_start_s` 0).
- **Trailing edge.** `end_s` moves. It stops at the scene's last frame
  (`clip_trim_start_s + end_s - start_s` = the scene's length), so the scene is never held,
  stretched or looped. A card already longer than its scene may only shrink.
- **Room.** Either edge also stops at the video's ends and at a card the Save would refuse it to
  overlap (`validate_fullscreen_constraints`: anything, for a full-screen scene; a full-screen card
  or a paused-take row, for one on top). The window never drops under 0.3 s (`_MIN_FULLSCREEN_S`).
- **Feedback.** While the finger holds an edge at a limit the timeline says "Start of the scene",
  "End of the scene" or "Another visual is here" (EN/DE/TR).
- **Undo.** One drag is one Undo step, as for any timed item. A drag that lands where it began
  writes nothing.
- **Which cards.** A card is a scene when her Visuals list its file as `generated_scene`; nothing on
  the card itself says so. The editor reads them in the background when an edit has a video card it
  does not know yet. Until a read answers for that card its edges wait: the timeline says "Checking
  this visual…", nothing moves, and a drag that ends meanwhile lands when the answer comes (as a trim
  for a scene, as Timing for an upload, one Undo step), unless the edit changed in between. The first
  answer that settles the card is enough: a read someone else asked for meanwhile (the Visuals panel
  opening) is not waited for (KRI-1910). "Unless the edit changed" counts from the start of the drag:
  an Undo or a move with a second finger, or another item opened, while the edge waits also drops it. A failed
  read drops the waiting drag with "Couldn’t check this visual. Try again." A guess would save a
  slide for a trim, so the scene would replay from its first frame. An uploaded video
  keeps Timing (edges) and Trim (the source window) apart (KRI-1769). The asset and any other
  placement of it are untouched: only the dragged card's row changes.
- **Server.** Nothing new. The Save already reads `clip_trim_start_s` and the window
  (`_overlays_from_sections`), the export plays the scene from that second for the window and ends it
  at the scene's last frame (`_compile_fullscreen_track`, `_compile_video_overlay_clip`), and the
  editor read projects `clip_trim_start_s` back, so a reopen shows the trim. Inside these bounds the
  preview plays the same frames (`NativeEditorRenderCompiler` holds a last frame only past the
  scene's end). A KRI-1713 change designs the new scene for the trimmed window and resets
  `clip_trim_start_s` to 0 (`replace_overlay_media`).

### A new version keeps the scenes (KRI-1864)

A re-plan ("redo", or any approved strategy draft on an item that has a video) makes the whole
video again. The scenes placed in the edit the creator has now come along: the same file, the same
card (id, trim, mode, position), muted, and the speaker's own sound plays on under it. Nothing is
generated, designed or charged. Code: `app/services/carried_scenes.py` (which scenes, where they
go), `app/kria/scene_remake.py` (what the chat knows and says).

- **Anchor.** A scene is tied to the words under it, never to a second of the old video. Talking:
  the source clip and the seconds of it where the words are said, so a repeated phrase is no
  question. Voiceover: the words and which of their occurrences it was, because a cleanup rewrites
  the recording's clock; any other number of occurrences is `words_unclear`. A filler ("um",
  `silence_cut.is_filler_token`) is never an anchor: one version has it and the next one cut it.
- **Read** (`in_edit`) when the new version is planned, from the edit as the creator left it: the
  saved video, an unsaved draft, or the phone's own unsaved lanes. So a scene they took out is
  never seen again, and one they put back is. A plan that was held, denied or failed to render
  still carries its scenes; one taken out in the chat since is left out (`_taken_out`). That list
  counts only while the video is the one it was read from (`Carried.generation`): after a Save on
  the phone the saved edit does, also when the plan was made before the Save and is approved after
  it (`at_approval`, in the approval's claim).
- **Storage.** `brief_coverage["carried_scenes"]` of the strategy draft, the job's
  `all_candidates["carried_scenes"]`, and the variant's `carried_scenes` receipt (`placed`,
  `left_out`). Server-owned: no client writes it.
- **Placed** by the Talking and Voiceover workers after their own cards (`on_take`,
  `on_voiceover`). A scene that does not fit is left out with a reason and stays in Visuals:
  `words_gone`, `clip_gone`, `words_unclear`, `overlaps_card`, `past_end`, `asset_gone`,
  `not_shown`. It is never moved, shortened or guessed, and never fails the render or another
  scene. Two scenes that touch meet at one second (`_TOUCH_S`), because the compiler refuses the
  least overlap and drops every picture with it.
- **Not carried yet:** a scene that pauses the take (KRI-1715), a Montage's scene clip (KRI-1717),
  and any scene when the new version does not play the words it is tied to: a format without
  speech, a recording instead of the take, or the take instead of a recording (`scene_remake._host`
  reads the planned route). The plan says so. A Talking video of several speaking takes has no
  picture lanes and keeps no transcript, so it neither gives nor takes a scene.
- **Before the first video.** Scenes picked before it are placed by its own pass
  (`planned_scenes`). When that video failed, the plan counts them as shown (`Carried.first`).
- **The request.** The Main Creator reads the made scenes and the asks that may be asks for one
  (`MainCreatorInput.kria_scenes`) and answers with typed links (`scene_asks`: requirement id,
  scene ids). The server takes only ids it offered. A linked ask stays in the request. The plan
  and the finished video say what became of it (`scene_ask_receipt`: kept, some, stays, not made).
  It gets no row when the creator took the scene out: that is neither done nor failed. An ask that
  is not linked, or that also asks for something else, is judged as before.
- **A link never overrules a checker.** It is the model's word, so it answers only what nothing
  else answers. A title, caption or photo that its own checker finds missing, or that this kind of
  video cannot do, is said and held as without a scene, and the link is dropped from the plan
  (`scene_remake.answered`), so the finished video is not judged by it either. One checker reads
  the link itself (`PlanFacts.scene_asks`): what is shown at a spoken word, where a scene is one
  more thing that can be shown. For such an ask a link counts only when each phrase it names has
  one of the linked scenes, where the scene was made for or where it lies now (`Remake.needs`).
- **A file the request names is that file.** An ask whose typed record names one (`clip:<id>`) is
  answered by a scene only when the file is the scene, or the take the scene lies in; "match my
  pictures to what I say" (`visuals_match_speech`) never is (`brief_checks.named_media`). An ask
  that records no file ("show the medal photo when I say medal") cannot be told apart this way.
- **The finished video** names every scene the plan promised and it does not show, why, and the
  two ways on: choose a time for it in Visuals, or leave it out (`review_note`).

Failure lists and tests: `tests/kria/test_kri1864_scenes_kept_postgres.py` (Talking, chat to
finished video) and `tests/kria/test_kri1864_scenes_kept_voiceover_postgres.py`.

### Verification

`tests/services/test_generated_scenes.py` (lifecycle failure list L1-L11) and
`tests/e2e_suggestions/test_scene_place_fullscreen.py` (placement S1-S7) run on
real Postgres with the renderer replaced by an FFmpeg encode of the same length
(the API test job has no Deno). `scripts/ios/generated-scene-render-e2e.py`
renders the real scene and exports a Talking edit on the iPhone simulator:

```bash
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py prepare --out DIR
# then the printed xcodebuild command, then:
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py check --out DIR
```

## Scenes on Voiceover edits (KRI-1717)

A phone Voiceover edit (`narrated`) takes a scene as a cover: the scene replaces the picture over
part of her recorded voiceover, and the voice, the captions and the video's length stay as they
are. Nothing pauses a Voiceover edit, so an idea is always a cover (a `segment` answer is kept as a
cover over its quote, also for a build that shows a paused take). Code:
`app/services/scene_host.py` (which edits take a scene, and her words on the video's clock).

- **Host.** `scene_host(variant)`: `talking` for a phone `subtitled` edit, `voiceover` for a phone
  `narrated` edit while its editor lanes are open (`phone_voiceover_editor_lanes_supported`,
  server side), else none (not offered). `scene_placement.Editable.host` carries it; the montage
  `voiceover` archetype (a montage under a recorded voice) is not a host.
- **Words.** `_run_phone_narrated_job` keeps the words the render aligned to (cleaned or raw) as
  `narration_words` (`{word, start_s, end_s}` on the recording's clock), only for an account
  `GENERATED_SCENES_ENABLED` and `GENERATED_SCENES_USER_IDS` admit; for anyone else the variant
  is unchanged. `voiceover_take` maps them through the pinned recipe's `narration-voice` clip
  (`timeline_start`, `source_start`, `source_duration`) onto the video's clock and leaves out what
  a shorter video no longer plays. A Voiceover edit with no kept words gets no ideas
  (`no_speech`, no model call) and her own prompt finds no room. Caption cues are never read:
  they may be translated, dropped or edited.
- **Cards.** A never-Saved Voiceover edit keeps the cards its first render compiled in the pinned
  recipe only. `scene_placement.edit_base` derives them as the editor read does, so a scene's
  draft keeps them and the ideas and placement keep clear of them.
- **Save.** The creator's Save pins the scene (`generated_overlay_pool.pins_for`; chat's own pool
  stays Talking) and recompiles the Voiceover lanes (`phone_narrated_plan.replace_editor_lanes`):
  the scene plays muted on the `subtitled-fullscreen` track over the footage; the `narration`
  track is untouched.
- **Not changed.** The proposer's prompt (its `pause ok` column reads "no" on every sentence), the
  designer, the frame check, Edit prompt / Try again / Edit words (KRI-1713), Undo, and the
  planned-before-video open (KRI-1716), which stays Talking only.

Failure list V1 to V7 and its tests: `tests/routes/test_scene_voiceover.py`; the words a render
keeps: `test_narrated_keeps_*` in `tests/tasks/test_phone_subtitled_narrated_dispatch.py`.
Simulator export:

```bash
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py prepare --mode voiceover --out DIR
# then the printed xcodebuild command (testVoiceoverNarrationRendersOnTheIPhone), then:
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py check --out DIR
```

`check` holds the export to her footage before the scene, the scene over the passage (a different
scene is the control that must fail), her footage after it, the video's length, and her voice at
one level under the scene and around it (one second silenced is the control that must fail).

## Scenes on Montage edits (KRI-1717)

A phone Montage takes a scene as a clip of its sequence: an opening clip, or a clip between two of
hers, played whole and silent. Nobody speaks in a Montage, so there are no words to quote: a scene
is her own prompt made into a clip. It is dark for every build until the gate opens for an iPhone
build that shows a scene clip (the contract below, met by KRI-1741). Code: `app/services/scene_clips.py` (where,
how long, identity, admission), `scene_host.py` (the host), `scene_placement.place_clip` (the
draft), `add_scene_clip` in `app/agents/editor_ops_v2/scene_segments.py` (the op).

- **Host.** `scene_host(variant, job)` is `montage` for a device `guided_story` variant that has a
  unified-montage receipt (`assembly_plan["unified_montage"]`), no narration in its plan, no
  lip-sync song (its takes are pinned to the song), and the guided v2 editor that admits a Visuals
  video (`_phone_editor_media_available`). Without the job it is never a host. A lip-sync song
  montage, a guided story with a voice over it, and the `montage` archetype are not hosts.
- **Gate.** `GENERATED_SCENES_ENABLED` and `GENERATED_SCENES_USER_IDS` as today, plus the account's
  id (or `"*"`) in `SCENE_CLIPS_USER_IDS` (default `[]`: nobody, KRI-1851), and a build at
  `scene_clips_min_client_protocol` (default `999`: no build) that names `sceneClips` in
  `X-Kria-Client-Features` (`generated_scenes.scene_clips_available`). It gates the offer and a new
  make only. A scene already placed keeps its Undo and its Save whatever it says. Closed: opening a
  set answers 502 (`not_editable`, as for any edit that is not a host), a make fails
  `scenes_unavailable` before any design, and Talking and Voiceover are unchanged.
- **Grounding.** `propose_ideas` asks no model and reads no clip record: the set opens with no
  idea and `skipped: "no_speech"`, and she writes her own prompts. The design input is her prompt
  (`prompt_is_hers`), the thread's language, and a passage of her prompt's words spread evenly over
  the scene's own clock (0 to `L`). Nothing about her clips reaches it. A designer `simplified`
  outcome or a frame-check fallback would print her instruction on screen, so on a Montage they fail
  the make (`scene_not_designed`, `scene_frames_failed`) and never render (`scene_host.speaks`).
  This is also true when a remake is identical to the render that failed.
- **Length.** A stated scene duration wins, rounded to the nearest frame. Otherwise
  `L` defaults to 3 s. With a background song and a ready analysis of its generation,
  `L` comes from the song's beats on the video clock (`beats_s` minus the song's start in the edit;
  her moved start wins over the plan's). It is the span of whole beat intervals nearest 3 s that fits the timeline, from the beat nearest the insertion point, in whole frames. The song keeps its start and
  re-windows to the longer video, so every later cut moves by `L` and a cut that was on a beat stays
  on one. An insertion point within a frame of its beat (a snapped cut, or an earlier scene's frame
  rounding) is taken up into `L`. The scene then ends on the beat and the rounding never adds up
  scene after scene. A point further off, such as a song that starts between beats, keeps the plain
  span. The opening scene's own end is then off the beat by that offset. `L` is decided before the
  design and the scene is designed and rendered at exactly `L`. The make reports it
  (`SceneMade.length_s`) and the pipeline trace records `scene_clip`/`length` with `on_beats`.
- **Where.** The first scene opens the video. Each later one goes at the first boundary after her
  clip 1, clip 2, ... that is not next to another scene, and never after the last clip
  (`next_index`). Scenes still rendering reserve their rooms, so a scene with no room left is
  refused `no_room` before its design. A one-clip montage takes only an opening scene. A scene
  that would take the edit past the editor's slots, length or source limits is refused
  `placement_refused` before its design (`fits`).
- **The op.** `add_scene_clip {asset_id, at_index}` is compile-only. Chat is not taught it, and no
  copilot prompt changes. It inserts the scene before active slot `at_index` as slot
  `scene-<asset id>` (also the scene set's `placement_id`). The slot is the scene's own length,
  from its first frame, rate 1, muted, full screen, with hard cuts on both sides: a transition the
  clip before had is set to a cut. Her clips keep their windows. The video grows by `L`, plus the
  overlap of a transition the insert turned into cuts. The text lane follows the guided timeline
  rebase: a bar on a clip moves with it.
- **Admission.** Before the op, `place_clip` admits the scene as an editor source, the server's
  side of the phone's own `POST .../editor-sources` for a Visuals video. It reads the bytes back and
  probes them outside the locks (`bind_phone_visual_assets`), then `_admit` under them. The source
  row carries `scene_clip: {length_s, at_s, on_beats}`. That marker is what makes a source a scene
  clip, and `on_beats` is the snap receipt at the place it went. The admission and the draft
  revision commit together. One draft revision per add.
- **Undo, change, Save.** The scene set's Undo removes exactly that slot (`remove_clip`) in one
  revision. Later clips move back by `L`, and the transition that became a cut stays a cut. A
  KRI-1713 change (Edit prompt, Try again, Edit words) is `placement_refused` in `card_window`
  before anything is designed, rendered or counted. A Save whose segment cuts, trims, retimes or
  holds a scene clip beyond one frame is a 422 `length_changed`
  (`_guided_v2_revision_for_write`); a longer slot is already `TIMELINE_SOURCE_BOUNDS`. A chat
  edit that would do it is refused in `compile_editor_ops`, so no draft dead-ends at the Save.
  Moving a whole scene clip is allowed.
- **Lanes refused.** Colour moments and exact-timed cards keep the video seconds they were pinned
  at, and drawings are not projected through a timeline change. An edit with any of them refuses
  the scene (`placement_refused`) before the design.
- **Not changed.** Talking, Voiceover, segments, the proposer and its prompt, the designer and its
  prompt, the frame check, and the planned-before-video open (Talking only). The server open
  writes nothing on a Montage: it has no ideas.

### The six timeline decisions

1. **Duration source.** The guided v2 revision's segments (`build_guided_segments`), compiled by
   `compile_guided_runtime_plan`: her clips plus each scene's `L`, plus the overlap of a transition
   the insert turned into cuts.
2. **Ripple policy.** Every clip after the insert point moves by `L`; a text bar on a clip moves with
   it. Not moved: her song (it keeps its start and plays on under the silent scene), text anchored
   at 0 s (an opening title stays over an opening scene) and whole-video text (it spans the scenes).
   Lanes with no rule refuse the scene: colour moments, exact-timed cards, drawings.
3. **Scrub bounds.** The recipe's duration, the revision's total.
4. **Resize behaviour.** None: a scene slot is never cut, trimmed, retimed or held (a Save is a 422
   `length_changed` beyond one 30 fps frame; chat is refused). Moving the whole clip is allowed.
5. **Undo.** One draft revision per add and per remove; removing closes the gap.
6. **Preview/render parity.** `--mode montage` holds the export and the editor's preview, before and
   after the Save, to one check: order, cut frames on beats, the song under the scenes.

### What the iPhone editor does before the gate opens (KRI-1741)

The iPhone half is `NativeSceneClips.swift`, `SceneSetCoordinator.openNew` and the `clip` row mode
of `docs/pipelines/scene-sets.md`. `scene_clips_min_client_protocol` stays at 999 until the build
that does all of this and names `sceneClips` takes its protocol with `scripts/bump-protocol.py scene-clips --config-field
scene_clips_min_client_protocol`:

1. **A video clip of its own length.** A slot whose `slot_id` is `scene-<asset id>`
   (the draft row and, after a Save, the revision's `segment_id`; its source is `lane: "asset"`,
   `kind: "video"`) must be a video clip of the source's `duration_s`, from 0, at rate 1. That id
   is the only scene signal the editor read carries today: the generated pool that lists
   `kind: "scene"` is Talking only, and the `scene_clip` marker sits in the private
   `_editor_sources_v1` registry. If the iPhone needs more, the server adds a public flag first.
2. **Muted.** The slot's `muted: true` is kept, and the song plays on under it.
3. **Locked like a segment row.** No trim or split handles, no speed, freeze or transition editor
   on either edge. Its draft row is posted back unchanged; a changed length is a 422
   `length_changed`. Moving it whole is allowed.
4. **Undo and chat remove it.** The editor's Undo steps back the one revision that added it. The
   scene set's Undo (`POST .../undo`) and chat's `remove_clip` take it out.
5. **An entry point to open a montage scene set.** The server open writes nothing on a Montage (no
   ideas), so the chat offers "Add a scene" (`chat-add-scene`) once the edit is loaded and its
   `editor_capabilities.scene_clips` is true. It calls `POST /scene-sets {set_id}`
   (the set opens with `skipped: "no_speech"` and no rows) and lets her write her own prompts.
6. **Preview equals export.** The editor's preview of the draft shows the scene clip where the
   export plays it (the KRI-1737 preview export pattern).

### Failure list

| # | Case | Expected | Test |
| --- | --- | --- | --- |
| M1 | Two own prompts | No proposer call; designed once each from her prompt; opening clip and a clip between clips 1 and 2; one revision each; exact lengths, rate 1, muted, cuts; clips unchanged; Save plays them muted; Undo removes one slot in one revision | `test_m1_...` |
| M2 | One-clip montage | Opening only; a second scene is `no_room` before its design, also when both are picked together | `test_m2_...` |
| M3 | Crossfade at the insert point | Hard cuts on both sides; the video grows by `L` plus the removed overlap | `test_m3_...` |
| M4 | Beat-synced song, on-beat and off-beat start | `L` is whole beats nearest 3 s in whole frames, `on_beats` recorded; every cut that was on a beat stays on one; a scene between clips ends on its beat; the song keeps its start, plays on, not ducked | `test_m4_...` |
| M5 | No song | `L` = 3 s, not snapped | `test_m1_...`, `test_l_snaps_...` |
| M6 | KRI-1713 change | `placement_refused` before any design, render or count | `test_m6_...` |
| M7 | Save or chat changes a scene clip | 422 `length_changed` (a longer slot `TIMELINE_SOURCE_BOUNDS`); half a frame passes; chat refused; a whole move allowed | `test_m7_...` |
| M8 | Turkish own prompt | Design input `tr`, her Turkish words; no word list | `test_m8_...` |
| M9 | Old build, no `sceneClips`, scenes off | Not offered (502), make `scenes_unavailable`, nothing designed | `test_m9_...` |
| M10 | Lip-sync song, voice over it, not unified-montage | Not a host | `test_m10_...` |
| M11 | Clip analysis | A sentinel in her clips' records and the approved media never reaches the designer | `test_m11_...` |
| M12 | `simplified` design, frame-check fallback | `scene_not_designed` / `scene_frames_failed`; her prompt is never rendered | `test_m12_...` |
| M13 | Colour moments, timed cards, drawings | `placement_refused` before the design | `test_m13_...` |
| M14 | A Save under her bound render contract | The order is re-pinned with the scenes as `asset-<id>`, the length with them | `test_m1_a_save_under_her_render_contract...` |
| M15 | The gate closes after a scene was placed | Its Save and its Undo still work | `test_m9_a_scene_placed_before_the_gate_closed...` |
| M16 | A scene past the editor's length limit | `placement_refused` before the design | `test_m2_a_video_at_the_editor_s_length_limit...` |
| M18 | Chat or a Save puts a transition on a scene clip's edge | A Save is a 422 `scene_hard_cut`; a chat edit that only softens such an edge is refused, one that also changes other clips is taken with the scene's edges left cut; a move cuts the scene's new edges | `test_m18_...` |

All in `tests/routes/test_scene_montage.py` (real routes on Postgres, the designer with the
provider replayed, the real render task with the FFmpeg ink stand-in, the real draft and Save).
`tests/routes/test_scene_set_backend.py` W13 keeps the `montage` archetype unoffered.

Not covered: a creator who moved the song's start in an unsaved draft (beats are read from the
saved revision); scenes made in parallel take `L` for the room as it was when each was designed
(still whole beats); a scene added from Visuals through the editor's own picker is a plain Visuals
video, not a scene clip. A scene that is ready but not yet placed does not reserve its room. Open product
calls: an opening title anchored at 0 s stays at 0 s and is drawn over an opening scene
(`test_known_gap_an_opening_title...` pins it; the export evidence has no title); text that spans
the whole video spans the scenes; song lyrics follow the song and keep playing in the caption
band over a scene.

### Verification

```bash
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py prepare --mode montage --out DIR
# then, from src/apps/ios, the cover mode's xcodebuild command with
# -only-testing:KriaTests/DeviceMontageRenderE2ETests/testLicensedMusicBedReplacesOriginalAudioOnTheIPhone
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py check --out DIR
# the editor's live preview, of the draft and after its Save, against the same checks and controls:
# -only-testing:KriaTests/SceneClipPreviewE2ETests
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py check --out DIR --video preview-draft.mp4
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py check --out DIR --video preview-saved.mp4
```

The journey itself (ask in the chat, the locked clip, a whole move, the Save) is
`KriaUITests/SceneClipUITests`, against `SceneClipUITestFixture`.

`prepare --mode montage` builds a unified-montage edit of three silent colour clips (4, 5 and 4
beats long) under her song. The song is a click on every beat of 16 frames (112.5 BPM) over a quiet
220 Hz bed, starting on its tenth beat. It renders two reference scenes at the `L` the beats give
(six beats, 3.2 s) and places them through `admit`, `add_scene_clip` and the real Save. `check`
labels every exported frame by its colour and holds the order and the cuts to the clips' lengths
and the beat grid; a 3 s scene is the wrong-length control. It holds the scene frames to the right
scene (a different scene is the control) and the song's clicks in the export's audio to the beat
grid, under the scenes too (half a beat later is the control). Evidence: `docs/reviews/kri-1717/montage/`.

## Variety, reference intake and the frame check (KRI-1718)

Three dev and CI tools keep designed scenes varied and catch a bad render before the creator
sees it. Rules and their reasons live in each module's docstring.

**Variety report**: `cd src/apps/api && python -m app.cli.scene_variety_report` reads the corpus
(the five references, the inline Turkish teardown scenes and the ten replay cassettes: 20 today)
and describes each scene on four axes (`app/pipeline/scene_variety.py`): layout (geometry only:
header or not, then `stack`, `rows`, `split` or `diagram`, then where the mass sits), palette
(background kind and tone, accent hue), part kinds and entrance moves. It fails when more than
half of the scenes share a layout (a plain count: 11 of 20 fails, 10 of 20 passes), per language
too, when another axis passes `min(0.85, max(0.5, 2.5/k))`, when the three most common looks
cover more than 75 percent, or when a corpus scene is refused by the checker. Five controls run
with it: the same scene 20 times, one scene, one scene re-worded and re-coloured into 11 of 20,
a collapse in Turkish only (all must fail) and the 10 of 20 boundary (must pass). Outputs
`.scene-variety/report.json`; where the scene renderer runs, also `montage.png` (three frames per
scene, labelled with its layout) and `pixel_check` (the frame check's free half over every
scene's MP4, made and decoded as the make path will: `render_scene`, then `frames_from_video`). In CI it is `tests/pipeline/test_scene_variety.py` in the `test-api` shards
(documents only: the job has no Deno), journey `kri-1718-scene-variety-frame-check`.

**Reference intake**: `python -m app.cli.scene_intake` (`draft`, `review`, `approve`) turns a
creator reference (an MP4 or still frames) into a teardown for `prompts/scene_teardowns.json`.
`draft` measures the frames for free (background, tone, ink, accent, ink blocks, motion) and
starts from the nearest teardown's examples, recoloured; without `--live` or `--replay` no model
is called. `--live` is one vision call reserved on the ledger under `live_eval` (it needs
`--test-run-id`, `--max-cost-usd` up to $2, `--approve-reservation` and
`AI_COST_CONTROL_ENABLED=true`); CI never runs it. `review` refuses copied words, a reused id,
a scene the designer's gates refuse and an entry that would tip the variety report; `approve`
asks y/N and writes the file in its exact format. Approving moves the designer's
`prompt_version`. Tests: `tests/pipeline/test_scene_intake.py`.

**Frame check**: `check_scene_frames(doc, idea=, language=, frames=, run_context=,
idempotency_key=)` in `app/services/scene_frame_check.py` looks at three frames of a made scene
(`scene_frames.check_frames`: first legible, settled, and between) and returns `pass`, `fail` or
`unchecked`, with `next_step(attempt)`: `keep`, `remake` (first fail) or `fallback` (second
fail, the designer's `simplified` scene). The free pixel reading runs first
(`app/pipeline/scene_frames.py`: black frame, empty settled frame, text missing, low contrast,
text on a busy background; text is judged only where it is at full strength); a pixel fail never
makes a paid call. It also catches what the checker and the renderer's own text verdict cannot:
the `late_panel` case, a light panel fading in behind white text after the frame the renderer
reads that text at. Frames the pixels pass go once to
`nova.compose.scene_frame_check` (OpenAI vision through the bounded image transport) on its own
ledger capability `scene_frame_check`, budget `AI_OPENAI_SCENE_FRAME_CHECK_BUDGET_USD` (default
`0`: every reserve is refused and the scene is `unchecked`). A budget stop, a ledger outage, an
unknown provider outcome or an unjudgeable reply is `unchecked`: kept as rendered, never remade.

Where it runs (KRI-1732): the render task (`tasks/scene_render.py`), not the scene set backend,
because the render, the MP4 and admission all live there. Below. Tests: `tests/evals/test_scene_frame_check_evals.py` (replay only: real frames recorded
with `python -m app.cli.record_scene_frames`, hand-written replies, no paid call). The replies
are not recorded model output, so replay proves the contract and the policy; that a model sees
an unreadable or off-idea scene needs an approved live run.

### On the make path (KRI-1732)

Every scene the scene set makes carries a frame check on its request (`SceneRequest.frame_check`:
the stage, the idea, the edit's language, the job, and the designer's input so a remake or the
fallback can be made from the operation alone). A request without one (an operation recorded
before this change) is rendered and admitted unchecked, as before.

1. **Look.** After `render_scene` and `inspect_scene_video`, before the MP4 is stored:
   `frames_from_video`, then `look_at_render`. The look is written to the operation
   (`request_metadata.frames`: status, codes, findings and ignored problems as
   `[code, text_id, frame]`, reason, stage, look, the frames judged, frames digest, prompt
   version) before anything else, and a fail fails the operation `scene_frames_failed`: the scene
   never becomes a Visual. A look that cannot be taken (an exception) is `unchecked`
   (`look_error`), never a fail. Each text is told to the model as it reads at its last check
   frame and is asked about only in the frames that draw exactly that (a counter still counting
   draws another number earlier). A reply's problem about a text in a frame it was not asked
   about is not counted (`scene_frame_check.counted`): the first check frame lands mid-entrance by
   design, so a text fading, sliding, drawing or counting in is visible there. It is kept as
   `ignored` (2026-12-04 incident; failure list F10-F14 in
   `tests/routes/test_scene_frame_findings.py`).
2. **Stages** (`scene_frame_check.LOOKS`, `after_fail`). `first` and `remake` may pay for a look
   (looks 1 and 2); `fallback` and an Edit words render (`words`) are read by the pixels only.
   With `AI_OPENAI_SCENE_FRAME_CHECK_BUDGET_USD` at 0 (the default) the ledger is not asked and a
   scene whose pixels pass is `unchecked` (`budget_off`).
3. **Follow** (`SceneSetBackend._follow`, on the set's next poll). A first render that failed is
   designed once more (`design_scene` with the findings as its repair issues and the failed
   document as `previous`), under the event id `uuid5(event_id, "remake")`, and rendered and
   looked at again. A remake that failed falls back to `fallback_scene` (her own words, no model)
   under `uuid5(event_id, "fallback")`. A fallback that fails its pixels fails the make
   (`scene_frames_failed`, retryable): an unreadable scene of her own words must not reach her.
   A remake identical to a document already refused (the replayed or real designer answered the
   same) is not rendered: the make goes straight to the fallback. A fallback identical to one
   (the designer itself fell back to her words) is not rendered either: the make fails the same
   way. A change (Edit prompt, Try again) follows
   the same chain, checking first that the card still shows the scene it changes; an Edit words
   render has no designer, so a pixel fail fails the change and the earlier scene stays.
4. **Spend.** At most two paid looks and two designs (each up to the designer's two turns) per
   attempt. A remake design takes a lease (`REMAKE_LEASE`, 480 s) on the failed operation, so a
   poll that arrives while it runs answers `making` instead of paying again. A redelivered render
   reuses the look kept on its operation and never looks again. The ledger key is one per
   operation and look (`frame_check_key`), so a worker that died between the paid call and the
   write leaves that key reserved and the redelivery is `unchecked` (the ledger refuses the
   repeated key), never a second payment.
5. **Daily limit.** The scene she started counts once. Its remake and fallback neither count nor
   are refused (`FOLLOW_UP_STAGES`): she did not ask for them, and refusing one after a paid design
   would strand the scene. The render worker's bound becomes at most three renders per started
   scene.
6. **Admin job-debug.** The render task records `scene_frame_check` with the look's status
   (`pass`, `fail`, `unchecked`) and the backend records `remake` and `fallback` when it starts
   one, under `pipeline_trace_for(job_id)`, outside any row lock, codes only. A scene made before
   the thread's first video has no job, so the trace drops it; the render task also logs every
   look (`scene_frame_look`: operation, stage, status, codes, findings, ignored, frames; codes and
   the designer's node ids, never the text a scene draws). Support reads every scene of a thread with its look and its document, to
   render it again: `python scripts/admin.py --prod GET creation-threads/<thread_id>/scenes`.
7. **Row.** The scene set row reports `frames` and `frames_codes` (`docs/pipelines/scene-sets.md`),
   codes only: findings, text ids and ignored problems never reach the creator. A row stays
   `making`, its `frames` null, until the scene is placed: a planned scene made before the first
   video settles only once that video exists.

Failure list K1 to K14: `app/services/scene_set_backend.py`; tests:
`tests/routes/test_scene_frames_make.py` (real routes, agents with the provider replayed, render
task and frame check on real Postgres; the renderer is the FFmpeg ink stand-in
`scene_harness.ink_renderer`, which draws each text as bars of its colour in its box so the pixel
reading runs on real decoded frames). Replay: `make kria-replay FIXTURE=kri1732_scene_frames`.

Real renderer: the same replay with `--real-renderer` (Deno and the CanvasKit cache) renders the
late-panel scene with `render_scene`; the pixels refuse it and the remake and fallback pass
(`docs/reviews/kri-1732/README.md`, `montage.png`: the three check frames of every render).

Not proven here: that a vision model spots an off-idea or unreadable scene (the replies are
hand-written). `app/cli/scene_frame_look.py` runs the production prompt, schema and reply judge on
the recorded frames: a healthy scene with its own idea and with an idea it does not show, and two
unreadable scenes the pixels already refuse. Free by default (pixels and a cost estimate, about
$0.18 reserved for the four looks); the live run waits for approval (cap $2):

```bash
cd src/apps/api && AI_COST_CONTROL_ENABLED=true AI_OPENAI_MONTHLY_BUDGET_USD=2 \
  AI_OPENAI_EVALUATION_BUDGET_USD=2 python -m app.cli.scene_frame_look --live \
  --test-run-id scene-frame-look-<date> --max-cost-usd 2 --approve-reservation
```

It books feature `scene_frame_check_eval` on the `evaluation` capability, not the product's
`scene_frame_check` budget, and needs a migrated ledger database in `DATABASE_URL`.

## A scene as its own segment (KRI-1715)

A scene can also play as its own part of the video: the take pauses, the scene plays silent for
its whole length, and the take resumes at the second it stopped. The video grows by the scene's
length and no word is lost. It reuses the Talking insert lane (`PhoneInsert`, parent KRI-1151)
with a Visuals video in place of one of her clips. Code: `app/pipeline/phone_scene_segments.py`
(rows, clocks, ripple), `app/agents/editor_ops_v2/scene_segments.py` (the op), the Save in
`app/services/phone_editor.py` (`_scene_segment_inserts`).

### The six timeline decisions

1. **Duration source.** The pinned recipe's main track. A segment is an `insert-<n>` clip over
   the scene's `visual-<id>` asset at volume 0; `compile_phone_subtitled_plan` owns the order and
   the total (talk + every insert + ending clip + closing card).
2. **Ripple policy.** When a draft adds a scene at video second `p` (length `L`): captions, text
   rows, cards (other segments included) and sound effects at or after `p` move by `L`; a caption
   across `p` splits by word, a text row or card across `p` splits in two (`-b`, a part under
   0.3 s dropped, a video card's second part resumes its footage); a sound that already started
   plays on. Not moved: the music bed (it plays under the silent scene) and rows marked "whole
   video" (the compiler stretches them to the end). A lane with no rule refuses the scene:
   speaker background, colour moments, footage cutaways, tilted speaker clips, pictures
   (`visual_blocks`), camera effects, timed cards, drawings, more than one take. The scene set
   then places the scene as a cover; chat says why.
3. **Scrub bounds.** The recipe duration (the iPhone editor reads it from the pinned recipe).
4. **Resize behaviour.** None: a segment row is never moved or resized. It plays its whole scene
   (`LENGTH_TOLERANCE_S`, one frame, for wire rounding); to move it, take it out and add it again.
5. **Undo.** One draft revision per add or remove. Removing a scene closes the gap: what was
   drawn on the scene goes with it, everything after moves back by `L`. Parts a ripple split stay
   two parts that meet at `p` (a split text row's entrance plays twice, as after any insert).
6. **Preview/render parity.** `scripts/ios/generated-scene-render-e2e.py --mode segment`
   exports the compiled recipe with the real engine on the simulator and checks the frames, the
   take's position, the audio splice and the caption times (below).

### Clocks

| Clock | Holds |
| --- | --- |
| Original take | `overlay_transcript`, scene ideas, `speech_source_windows`, the speaker's kept segments |
| Cut take (kept seconds, no pause) | `PhoneInsert.at_take_s`, `phone_insert_clips.placed[].at_take_s` |
| Video (every cut and every pause) | captions, text, cards, segment rows, sounds, the recipe |

`scene_placement.Clock` maps the original take onto the video (a second inside a removed span
is the seam it falls in) and back. The scene set places both covers and segments through it, so
a scene placed after another one, or on a cleaned-up take, lands on its words.

### Where it lives

- **Editor row.** A `media_overlays` row with `display_mode: "segment"` and id
  `scene-segment-<asset id>`, on the video clock, as long as its scene (`segment_row`). The Save
  route validates it apart from the card schema and the phone Save turns it into an insert.
- **Between Saves.** The pinned recipe. `project_phone_subtitled_editor_sections` and the Save
  derive the rows from its scene `insert-` clips (`rows_from_recipe`), and
  `inserts_from_recipe(recipe, bindings, visuals)` reads them back.
- **Receipt.** A Save that changes the scenes rewrites `phone_insert_clips.placed`; a scene row
  carries `scene: true`. An iPhone build that does not know scenes finds no source clip for it
  and previews the finished MP4.
- **The Save.** A posted `media_overlays` section is the scene set: its rows, merged with the
  footage the pinned recipe pauses for (`merge_pauses`). No section keeps the pinned scenes. A
  changed set is refused when scenes are off or the edit carries a lane that cannot move.

### Gate

`GENERATED_SCENES_ENABLED` + `GENERATED_SCENES_USER_IDS` (`generated_scenes_available`), and a
build at `scene_segments_min_client_protocol` that names `sceneSegments` in
`X-Kria-Client-Features` (a chat turn's worker reads the sending build's protocol). Anything
missing: the scene set places a `segment` idea as a cover over its quote (as before) and chat is
not offered `add_scene_segment`. A Save keeps segments already pinned whatever the gate says.

The floor is protocol 69 (KRI-1737), the first iPhone editor that previews a paused take and
locks a segment row; it names `sceneSegments`. An older editor still gets the row (the editor read
does not depend on the build) and draws it as a card, and its preview of a pinned scene is the
finished MP4 (the receipt's scene row is not one of its clips). A Save that leaves the row as it
is keeps the scene. A Save from a build without the feature that moves or deletes the row is a
426 `client_update_required` (`scene_segments`): it cannot move the lanes after the scene.

### The iPhone editor (KRI-1737)

- **Preview.** `NativePhoneTalkingSource.hydrate` pauses the take for every segment row of the
  document it hydrates, on the video clock (the server's `merge_pauses`: her own inserted clips
  keep their take points). Under a scene the take holds one muted frame for the scene's length;
  the compiler draws the row full screen over exactly that gap, under every card and caption. A
  document whose gap disagrees with its row is not previewed (`unsupportedLane("scene segment")`).
- **Chat drafts and Undo.** The session keeps the open preview's hydration and re-applies it to a
  staged chat draft, a lane put back and a same-generation rebase, so adding or taking out a scene
  opens or closes the gap; Undo restores the document before it, gap and all.
- **Lock.** A segment row is listed on the timeline and can be selected, but it has no move or trim
  handles, no canvas gestures, no layer order, style, rotation or remove; Range is closed while one
  is in the document. Removal is Undo or chat (`remove_overlay`). The panel says it keeps its whole
  length; a scene over the video trims (KRI-1790, "Trimming a placed scene" above).
- **Cards.** An idea that plays on its own says so and how much longer the video gets; a made
  scene says so when it was placed that way (`placement_id` `scene-segment-`). A cover says nothing
  new.
- **Not closed yet.** The clip Tilt and Dim tools (both off by default) stay open while a scene
  pauses the take; turning either on together with scenes needs that gate first.

### The opening scene and the hook rule

The proposer keeps its first-seconds rule (F8 in `scene-ideas.md`): an idea never pauses the
take inside the first 2.5 s. An opening scene is an explicit ask: chat's
`add_scene_segment {asset_id, at_s: 0}` (or the editor) places it before her first word, the
way an explicit insert ask overrides the hook window (`place_inserts`). No prompt or eval of the
proposer changes.

### Failure list (written before the tests)

| Case | Expected | Checked by |
| --- | --- | --- |
| Scene at 0 (opening) | Plays first; the take starts at its first second after it; every caption later by `L` | E2E; `test_an_opening_scene_plays_first...` |
| Scene after the last word | Plays after the talk, before an ending clip or closing card | `test_a_scene_after_her_last_word...`, `test_a_scene_after_the_last_word...` |
| Two scenes at one point | Play one after the other; a Save round trip keeps their order | `test_two_scenes_at_one_point...` |
| A point inside another pause | Refused (`inside_pause` at Save; a sentence in chat) | `test_a_point_inside_another_pause...`, `test_a_scene_row_that_starts_inside...` |
| A cleaned-up take | The pause is on the cut take; an original second inside a removed span is the seam | `test_a_second_inside_a_cleanup_cut...`, `test_the_scene_sets_clock...` |
| A point inside a word | Moved to the end of that word: no word is split; a cue the pause cuts keeps its id before it and is `<id>-b` after | `test_a_point_inside_a_word...` |
| A sound that started before `p` | Plays on over the scene; a later one moves by `L` | `test_a_scene_between_two_sentences...`, `test_an_opening_scene...` |
| Music bed across the scene | Not moved; plays under the silent scene, not ducked there | `test_the_bed_plays_on_under_a_silent_scene...` |
| A card or text row across `p` | Split around the scene; nothing is drawn on the scene; rows keep their order | `test_a_scene_between_two_sentences...`, `test_text_rows_move_with_the_scenes...` |
| Two scenes in one chat bundle | The second reads its `at_s` on the snapshot's clock | `test_one_bundle_with_an_opening_and_a_between_scene...`; E2E |
| Undo before and after Save | The gap closes; the recipe is back to the take's length | `test_taking_the_scene_out...`, W16 |
| A scene replaced by a different one (KRI-1713) | Refused as `placement_refused` before anything is designed, rendered or counted; the scene stays. Swapping the asset on a segment row in place would desync the pause from the new length, so a change is remove, then add (not built) | `test_c16_a_scene_playing_as_its_own_part...` |
| A segment row whose length was edited | Refused at Save (`length_changed`) | `test_a_scene_row_whose_length_was_edited...` |
| A build without `sceneSegments`, or scenes off | Cover, as before; a Save keeps a pinned segment | `test_an_older_build...`, `test_a_save_keeps_a_pinned_scene...`, W16 |
| A lane that cannot move (see 2) | Refused; the scene set places a cover | `test_a_lane_the_pause_cannot_move...` |
| A scene file with no audio track | The engine plays silence (no gap in the take's audio, no sliver of it in the scene) | E2E |
| A segment row dragged, trimmed or deleted on the iPhone | Not offered; Undo or chat takes it out | `NativeSceneSegmentUITests` |
| A build without `sceneSegments` moves or deletes a row | 426 at Save; an untouched row saves | `test_an_older_build_keeps_a_scene_it_leaves_alone...` |
| The iPhone preview of a paused take | The same checks as the export (`check --video preview.mp4`) | `SceneSegmentPreviewE2ETests` |

Not handled: a chat turn that keeps the text unchanged (`preserve_text`) refuses a scene pause,
because the pause moves the text rows; and ops after `add_scene_segment` in one bundle read the
drafted clock, not the snapshot's.

### Verification

```bash
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py prepare --mode segment --out DIR
# then the xcodebuild command the cover mode prints (same simulator test), then:
src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py check --out DIR
```

`prepare --mode segment` renders two reference scenes at 3 s, places one at the start and one
between her first two sentences through the chat op and the Save, and pins the recipe the Save
compiles. `check` writes `DIR/check/report.json` and `montage.png`: the scene frames against
the right and the wrong scene, the frame on each side of every edge, the take's marker (its
second on screen) after each scene, the export's audio against the take spliced at the scenes
(an unshifted take and a silenced second are the controls that must fail), the loudest 20 ms
just inside each scene edge, and every caption's start against its word plus the scenes before
it. `tests/routes/test_scene_segment_commit.py` and `tests/pipeline/test_phone_scene_segments.py`
cover the failure list through the op, the Save and the compiler.

## Generated cutaways (KRI-1817, KRI-1822)

A cutaway is a short model-made video shown full screen over words the creator says, while her
voice keeps running. It works on Talking and Voiceover edits. fal makes the video
(`docs/pipelines/generated-media-fal.md`), the draft holds the card, and the phone renders it.
Code: `app/services/cutaways.py` and `app/routes/cutaways.py`.

It is off by default. An account needs `GENERATED_CUTAWAYS_ENABLED`, its id (or `"*"`) in
`GENERATED_CUTAWAYS_USER_IDS`, and generated scenes, and `GENERATED_EFFECTS_ENABLED_IDS` must allow
effect `09` or `10`, one shared switch (it allows all by default; KRI-1834). With a family switch
off, every route here is 404 `unavailable`, with a `reason` naming the switch. With only the effect
list closed, the quote, Make clip and another-take routes are 404 `unavailable` with `effect_off`,
and the routes for clips already bought (list, poll, choose, Undo) still answer. Cards already in an
edit still play, save and undo. The capabilities answer adds `cutaways_unavailable`: that reason, or
`update_app`, when `cutaways` is false. Reasons: `generated-media-fal.md`, "Per-effect access and
reasons".

`GET /creation-threads/capabilities` answers `cutaways: true` when this account and this app may
use clips. It is the gate of the routes for clips already bought (`cutaways.capability`); a closed
effect list leaves it true and refuses the next quote. The app must name `generatedCutaways`
in `X-Kria-Client-Features` and have protocol `GENERATED_CUTAWAYS_PROTOCOL` or later
(`cutaways.build_ok`). Every route answers an older app 426.

### Data

A **take** is one `GeneratedMediaOperation` with capability `video`. It never changes what it
shows. Its video is a ready Visual with `analysis.source = "generated_scene"` and
`analysis.cutaway = true`. A **cutaway** is all the takes made for one passage of one edit. There is
no cutaway table: `request_metadata.cutaway` on each take holds the cutaway's id, the quoted words
and the moves in the draft. The active take is read from the draft, so an editor Undo or Save can
never disagree with it.

### Wire contract (frozen for the chat and iPhone work)

All routes need the iPhone app and start with `/plan-items/{item_id}/cutaways`. The server writes
the prompt, the model and its settings. No response holds a price.

| Route | Body | Answer |
| --- | --- | --- |
| `GET` (the base path) | | `{"cutaways": [Cutaway]}`, oldest first. Changes nothing. |
| `POST /quote` | `{"quote": "...", "said_at_s": 9.8}` or `{"cutaway_id": "..."}` | `Quote`. Pays for nothing. |
| `POST` (the base path) | `{"quote": "...", "said_at_s": 9.8, "digest": "..."}` | `Cutaway`. "Make clip". |
| `POST /{cutaway_id}/takes` | `{"digest": "..."}` | `Cutaway`. "Try another version". |
| `POST /{cutaway_id}/poll` | `{"left_take_id": "...", "left_trim_s": 0.4}`, or none | `Cutaway`. Places a finished take. Send it every 3 s while `pending`. |
| `POST /{cutaway_id}/takes/{take_id}/choose` | `{"left_take_id": "...", "left_trim_s": 0.4}`, or none | `Cutaway`. Shows this take. Never pays. |
| `POST /{cutaway_id}/changes/{change_id}/undo` | `{"left_take_id": "...", "left_trim_s": 0.4}`, or none | `Cutaway`. Takes back the newest change. |

The three moves may say which version the phone shows on the card and where in its file it starts
(KRI-1888). The phone never writes the draft, so a trim made there and not saved yet reaches the server
only this way. The server keeps it as where that version starts when it comes back (`left_trim_s`, and
the change's `from_trim_s` for Undo) when the take is the one on the card and starts inside its file;
otherwise it keeps the draft's own. Both fields or neither; a negative or not-a-number start is 422.

```json
{
  "cutaway_id": "6f0c...", "quote": "I scored 12 goals", "said_at_s": 9.8,
  "digest": "9b1e...", "start_s": 9.8, "length_s": 2.0
}
```

```json
{
  "cutaway": true, "cutaway_id": "6f0c...", "quote": "I scored 12 goals",
  "pending": false, "needs_review": false,
  "active_take_id": "77aa...", "card_id": "c41d...", "start_s": 9.8, "end_s": 11.8,
  "undo_change_id": "0d2b...",
  "takes": [
    {"take_id": "77aa...", "state": "ready", "can_choose": true, "asset_id": "51fe...",
     "code": null, "reason": null, "message": null, "created_at": "2026-12-19T01:02:03Z"}
  ]
}
```

- **Digest.** It names one approval: these words at this time in the edit, this prompt, model and
  price, after the newest take so far. Sending it again finds the same take and pays nothing. A take needs
  a new quote, so "Try another version" is `POST /quote` with the `cutaway_id`, then `POST .../takes`.
- **Quote.** The words must be said one after another. Case and punctuation do not matter, but "ı"
  and "i" are different letters. The clip never moves to another place that says the same. It starts
  with the first word and runs for as long as the words take, at least 2 s and at most 3 s. It stops before the next card, and is refused when less than 1.5 s is left. Words longer
  than 3 s get their first 3 s covered. A new take for a card she trimmed keeps the card's window, so
  a card shorter than 1.5 s is refused until she makes it longer. `start_s`, `length_s` and `end_s` are seconds of the video.
- **`said_at_s`** picks the place when the words are said more than once. It is optional. It is the
  second of the first word, and the nearest place is used. On a Talking edit it is a second of her
  recording, before any cut, so a later cut does not change it. A Voiceover edit has no cut, and it is
  a second of the video. Without
  it the first place is used. `Quote` returns the exact value: send it back unchanged with "Make clip".
- **After a relaunch** the app needs no digest: `GET` lists the cutaways and `poll` goes on.
- **Finished take.** The first poll after a take is ready puts it in the draft, once. A later take
  replaces the earlier one in the same card.
- **Her last move stands.** When she undoes, chooses a take (also the one already showing) or
  takes the card out while a newer take is being made or waits, the newer take does not place itself. It is `ready` in the list, for `choose`.
- **`pending`** means "poll again": a take is being made, or a chat turn holds the draft.
- **`active_take_id`, `card_id`, `start_s`, `end_s`** are null when no card shows the cutaway.
- **`can_choose`** is true when `choose` would work. On a take whose video could not be stored it
  stores the paid file again.
- **`needs_review`** means "Check this clip". Since the take was put there, the words were cut, the
  captions over them were reworded, or the card no longer covers the first word. Nothing is made or
  moved. Choosing a take accepts the edit as it is and clears it.
- **Undo** takes back the newest change. It brings the earlier take back with its length and its
  trimmed start, or takes the card out when there was none or she deleted it from Visuals. Both takes
  stay in Visuals. Undoing the same change twice changes nothing: a change belongs to one card, so her
  own copy of that card stays.

Take states:

| `state` | `code` | Meaning |
| --- | --- | --- |
| `making` | | fal or our storage is working, or storage will try again by itself. |
| `ready` | | The take is in Visuals. |
| `ready` | `no_room`, `video_ends`, `quote_not_found`, `words_unavailable`, `talking_words_unavailable`, `placement_refused` | It is paid for and in Visuals, but could not be put in the edit. `choose` tries again. |
| `failed` | `visuals_full`, `storage_failed` | The paid file waits for `choose`, for a day. |
| `failed` | `budget_unavailable` | The spending limit refused it. Nothing was paid. `reason` is `daily_limit` when it was the account's daily count, otherwise `budget_out`. |
| `failed` | `consent_required` | She withdrew consent while it was made. |
| `failed` | `clip_failed` | No usable video came back. |
| `failed` | `take_removed` | She deleted it from Visuals. |
| `failed` | `clip_lost` | fal never confirmed the request, so there is nothing to wait for. If fal's answer comes after all, the take is `making` again. She can make another take. |
| `unknown` | `outcome_unknown` | fal has the request, but we lost contact. It may still finish. She can make another take. |

Refusals are `{"detail": {"code": "...", "message": "..."}}` with a sentence in the chat's language.
`unavailable` and `budget_unavailable` add `"reason"` (KRI-1834); other codes have no such key:

| Status | `code` | When |
| --- | --- | --- |
| 403 | `generated_media_consent_required` | She has not accepted the notice. |
| 404 | `unavailable` | A switch is off for this account (the effect list: only quote, Make clip and another take). |
| 404 | `not_found` | No such edit, cutaway, take or change of hers. |
| 409 | `project_archived` | The project is archived. Nothing opens it again, so the sentence asks for a new project. |
| 409 | `no_video` | The project has no video yet, or a new one is being made. |
| 409 | `not_editable` | The video takes no clips: a Montage, or any other video that is not a phone Talking or Voiceover edit. |
| 409 | `words_unavailable` | The Voiceover edit has no stored words, so no quote can be found. |
| 409 | `talking_words_unavailable` | The same for a Talking edit. |
| 409 | `quote_not_found` | The video does not say these words, or a cut removed them. |
| 409 | `no_room` | A card, or a scene or clip that pauses the video, leaves less than 1.5 s free. |
| 409 | `video_ends` | The video ends less than 1.5 s after the first word. With more than one source we only know where the speech ends, and that counts as the end. |
| 409 | `card_too_short` | The clip's card is shorter than 1.5 s. |
| 409 | `quote_changed` | The digest is stale. Quote again. |
| 409 | `take_in_progress` | A take of this cutaway, or of another one over the same words, is being made. |
| 409 | `visuals_full` | Visuals hold no more. |
| 409 | `budget_unavailable` | The spending limit on one request refuses it. |
| 409 | `take_unavailable` | This take cannot be chosen. |
| 409 | `change_not_current` | This is not the newest change the edit shows. |
| 409 | `busy` | A chat turn holds the draft. Try again. |
| 409 | `placement_refused` | The editor refused the card. |

A body that is not valid is 422 with FastAPI's list in `detail`, without its `input` field: what was sent
can be something JSON cannot hold, such as `NaN`.

Two older answers keep a plain sentence in `detail`: 404 for a caller that is not the iPhone app, and
426 for an app without the clip screens or older than the oldest one supported.

Any route can also answer 409 `concurrent_update`, when the database stopped one of two requests that
waited for each other. Sending it again is safe: nothing is bought or undone twice. It comes from `app/main.py`, with another shape, and the
app sends the same request again after `Retry-After` (1 s):
`{"detail": "That project was being updated at the same time. Try again.", "code": "concurrent_update", "retryable": true, ...}`.

The take's Visual is named by the quoted words. No route returns the prompt.

The scene routes (`/creation-threads/{id}/scene-cards/{card_id}/...`) answer 409 `not_a_scene` for
a cutaway's card. Operation routes from before cutaways never return a take, because older apps
cannot read its capability or states.

A creator never needs to cancel: a take stops being `making` within about half an hour, storage tries included, and the clip
can be undone. So there is no cancel route.

The phone plays our 1080x1920, 30 fps copy, not fal's 720x1280, 24 fps file. Three real clips went
through the iPhone's own exporter on a Mac, full screen over a 10 s Talking edit. Both files come out
at 1080x1920, 30 fps. fal's file comes out 6 to 9% darker and softer (sharpness 5.8, 4.5 and 7.5
against 7.9, 6.1 and 10.5). The same crop of one clip, as reference, fal's file and our copy:
`docs/reviews/generated-cutaways/phone-export-crops.jpg`.

### Failure list (written before the code; C27 to C57 come from its reviews, C58 and C59 from KRI-1888)

Tests: `tests/services/test_cutaways_postgres.py`. "Submits" counts paid requests to fal.

| # | What goes wrong | What must happen | Submits |
| --- | --- | --- | --- |
| C1 | Make clip is tapped twice, or its answer is lost | One take | 1 |
| C2 | "Try another take" is tapped twice from two quotes | One new take | 2 |
| C3 | The edit changed after the quote | 409 `quote_changed` | 0 |
| C4 | Another take while one is being made | 409 `take_in_progress`, at quote and at approval | 1 |
| C5 | Make, undo, then approve a new quote for the same words | A new take of the same cutaway | 2 |
| C6 | Make fails, then approve a new quote | A new take | 2 |
| C7 | The words are not said, or only inside a removed pause | 409 `quote_not_found` | 0 |
| C8 | Less than 1.5 s before the next card, or a card is there already | 409 `no_room`, the edit still plays | 0 |
| C9 | A card was placed there while the take was made | The take is ready with `no_room`; `choose` works after the card moves | 1 |
| C10 | The words moved on the video (a pause cut before them) | The card starts at the first word on the video | 1 |
| C11 | She takes the card out, then a poll arrives | It stays out | 1 |
| C12 | Two polls arrive together | One card, one draft revision | 1 |
| C13 | A chat turn holds the draft | `pending`; the next poll places it | 1 |
| C14 | Choose the earlier take | The card shows it, in the same window | 2 |
| C15 | Undo, twice | One draft revision; both takes stay in Visuals | 1 or 2 |
| C16 | Undo a change that is not the newest | 409 `change_not_current` | 2 |
| C17 | A quoted word is cut or its caption reworded | `needs_review`; another word's caption is not | 1 |
| C18 | Visuals are full when the file arrives | `visuals_full`; `choose` stores it after she makes room | 1 |
| C19 | fal's outcome is unknown | `unknown`, or `clip_lost` when fal never confirmed; another take can be made | 2 |
| C20 | Budget or consent refuses | A plain reason | 0 |
| C21 | Another creator's edit, cutaway or take | 404 | 0 |
| C22 | A switch is off | 404 `unavailable` on every route, and `cutaways` is false in the capabilities; a Save still pins and plays the card | 0 |
| C23 | A scene route is called for a cutaway's card | 409 `not_a_scene` | 0 |
| C24 | The chat planner lists Visuals | No take is offered as a scene | 0 |
| C25 | An older app reads operations | It never sees a take | 0 |
| C26 | A Save after placement | The phone plays the 1080x1920 copy, silent, over the words | 1 |
| C27 | The take on screen is deleted from Visuals | Another take still replaces it. Undo to a deleted take takes the card out | 2 |
| C28 | Two quotes share words, and both clips are made at once | The second gets 409 `take_in_progress`, at quote and at approval | 1 |
| C29 | She undoes or chooses (also the take that shows) while a newer take is made or waits | Her last move stands. The newer take waits in the list | 2 |
| C30 | She chooses a take whose file still has to be stored | It shows once it is stored, also when no card is left | 2 |
| C31 | Storing fails once and the server tries again | `making` until its three tries are used | 1 |
| C32 | The draft's own Undo brings back a card this API took out, also after another card was placed | The clip can be undone again here | 1 |
| C33 | The post is deleted, or the card placed, while a poll is refused | No 500, and no refusal on a placed take | 1 |
| C34 | The words are said twice, and the covered place is cut while the take is made | `quote_not_found`; the clip never moves to the other place | 1 |
| C35 | She takes the card out in the editor while another take is made | It stays out. The new take waits in the list | 2 |
| C36 | A worker writes to the video while a take is placed, chosen or undone | The worker waits, so the card is never written onto an old version | 1 |
| C37 | The take's Visual is listed, or sent to a matcher | It is named by the quoted words; our prompt is nowhere in an answer | 1 |
| C38 | The chat closes between two reads of the edit | The edit is read once; no 500 | 1 |
| C39 | She quotes "sınır" and "sinir" is said earlier | The clip covers "sınır"; a caption that changes one into the other needs review | 1 |
| C40 | Undo's answer is lost and sent again, and she has copied the card | Her copy stays | 1 |
| C41 | Undo to a take whose start she trimmed | It returns on the same frames | 2 |
| C42 | Another take for a card trimmed under 1.5 s | 409 `card_too_short`, at quote and at approval | 1 |
| C43 | fal never confirmed the request | `clip_lost`; it does not say it may still arrive | 1 |
| C44 | The video ends right after the words | `video_ends`; no card is blamed | 0 |
| C45 | The words are said twice and she picks the second place | `said_at_s` covers the second place; an approval without it is stale | 1 |
| C46 | "Take" is read as filming again | The sentences say "version", in every language | 0 |
| C47 | The project is archived, also when it has a finished Talking edit | 409 `project_archived` at quote, make, another version, choose and Undo. A take that is ready then is not settled | 0 or 1 |
| C48 | The video is a Montage, also one with her recorded voice, or another video that takes no clips | 409 `not_editable` on the same five. It never says that her voice is missing, and names only Talk to camera, because a new Voiceover is refused too while its editor lanes are closed | 0 or 1 |
| C49 | There is no video yet, or a new one is being made | 409 `no_video` on the same five | 0 or 1 |
| C50 | The edit has no stored words (a Voiceover edit made before they were kept, or with scenes off) | 409 `words_unavailable`, and as the code of a take that is ready. A new Voiceover video keeps its words | 0 or 1 |
| C51 | `said_at_s` is raw `NaN`, `Infinity` or `1e400` | 422 at quote and make, not a 500 | 0 |
| C52 | `quote` holds a NUL, another control character or half a surrogate pair | 422 at quote and make, so it never reaches the database or its error log. A line break or a tab is a space | 0 |
| C53 | A scene or her own inserted clip pauses the video at the words | `no_room` names a card, a scene and a clip, with a step that works for each | 0 |
| C54 | A Talking edit has no stored words (one made from several clips keeps none) | 409 `talking_words_unavailable`, with no next step: a new one like it keeps none either | 0 |
| C55 | An older app, or another branch's build with the same protocol number, calls | `cutaways` is false in the capabilities and every route is 426 | 0 |
| C56 | She goes back to a version she had trimmed at its start, by choosing it or by Undo | It starts where she left it (`left_trim_s`, kept when a version leaves the card) and ends inside its own file | as before |
| C57 | The app cannot read the clips (the list failed, or the switch is off) and a clip is in the edit | Her Visuals still say which video is a clip (`cutaway`), so no scene action is offered | 0 |
| C58 | She trimmed a version on the phone and did not save; a choice, Undo or another version takes it off the card; the app is closed; she goes back to it or taps Undo | It starts where the phone showed it. An edit waiting in the draft (Kria's, or her copy of the card) stays through Undo | as before |
| C59 | The phone names a version that is not on the card, a start past its last frame, or a malformed body | The draft's own start, or 422 and nothing moves. Undo shortens the window rather than play past the file's end | 0 |

### On the iPhone (KRI-1822)

Code: `Kria/Core/Cutaway.swift` (the answers above and the routes), `Kria/Core/CutawayCoordinator.swift`
(what the creator started and the 3 s poll) and `Kria/Features/CutawayCards.swift` (the chat card and
the editor's versions). The creator reads "version", never "take", and no price.

- **Chat.** The card shows the quoted words and asks for a quote when it appears, which pays nothing
  and gives it the time in the video. "Make clip" approves exactly that quote. When the server answers
  `quote_changed`, the card shows the new place and waits for a new tap.
- **Editor.** A selected clip shows its versions. A tap chooses one. "Try another version" quotes the
  clip and approves that quote, in one tap. Undo is the server's undo route. "Check this clip" is
  `needs_review`, and "Keep" chooses the version that shows. Trim is the scene trim
  (`NativeSceneTrim`), inside the version's own frames.
- **State.** The server's list is the only state. The app keeps no clip between launches: `GET` lists
  them and the poll goes on while one is `pending` and the chat or the editor is open. A refused check, an answer
  that cannot be read, or about a minute without a connection ends the poll: the version then says it could not be
  checked, and "Check again" reads the list, which pays nothing.
- **Preview.** A card is drawn from the file it names (`readsCardByPath`). The media already read for a card id is that
  card's only while the card names the file that media was read for. A Save does not change which file that was.
- **Unsaved edits.** A version the server puts in the edit lands on the creator's unsaved edits like any
  other draft (`applyingVideoReplacement`). The window belongs to the card, so one she changed stays. Where it
  starts in the file belongs to the version: the session keeps it (`versionsLeft`) when a version leaves the card, and
  a version that comes back starts there, saved or not. Either way the card ends inside the version's own file. A trim
  of a hidden version that was never saved is lost when the app closes. If she took a version back with the
  editor's own Undo, the server still has the other one. The app saves the edit before the next move.

**The chat's event.** The smallest event that can draw the card:

```json
{"event_type": "cutaway_offer",
 "payload": {"v": 1, "item_id": "8f1c...", "cutaway_id": "6f0c...", "quote": "I scored 12 goals", "said_at_s": 9.8}}
```

All four values come from `quote_cutaway`. `cutaway_id` is the same for the same words and place, so the card finds
its clip after a relaunch, also when the words are said twice. The event holds no time of the video and no
digest, because both go stale. The server must leave the event out of the thread read and the delta read for an app that
`cutaways.build_ok` refuses, as `scene_set.visible_events` does. The app draws nothing for another `v`, for an event it
cannot read, or for another edit than the project's current one. It draws one card per `cutaway_id`, where it was first offered. The card is an
offer, not a question: it never holds back the next ask, because she may ignore it.

Failure list, written before the code. Tests: `CutawayTests.swift` (the app's side of the contract),
`CutawayUITests.swift` (the screens), and `NativeEditorSessionTests.swift` for D12, D23, D25 and D26 (`testB1...`,
`testB2...`, `testD25...`, `testD26...`), because the offline editor fixture does not read the draft again. For D27 it
stands in for that read: its clip server keeps each version's start as `services/cutaways.py` does, puts the draft's card
on the editor after each move, and keeps both for a relaunch (`KRIA_GENERATED_MEDIA_PERSIST`).

| # | What goes wrong | What must happen |
| --- | --- | --- |
| D1 | "Make clip" is tapped twice before the consent notice or the answer | One approval is sent |
| D2 | The answer to "Make clip" is lost | The same digest is sent again. Never a new one |
| D3 | The edit changed after the quote | The server's sentence, a fresh quote, nothing sent until she taps again |
| D4 | She says "Not now" to the notice | Nothing is sent and the button comes back |
| D5 | The notice could not be loaded | The card says so; it is not read as "Not now" |
| D6 | She leaves, or the app is closed, while a clip is made | The card finds it again and goes on. No second approval |
| D7 | The server adds a state or a code this app does not know | The version is listed with the server's sentence. Nothing spins for ever |
| D8 | A refusal of any code, 403, 404 or 409 | The server's sentence, word for word |
| D9 | 409 `concurrent_update`, no connection, or a 5xx | Sent again unchanged, then a short sentence and the button |
| D10 | A poll gets no answer for a while | The clip still reads as being made, and the poll goes on. After 20 in a row it ends as in D21 |
| D11 | A clip's card is selected in the editor | No "Edit words", "Edit prompt", scene display choice, and no call to a scene route |
| D12 | She trimmed the clip and did not save, then chooses a version, goes back or undoes | Her trim stays, and a version comes back on the frames she left it on. Nothing plays past a version's last frame |
| D13 | She took a version back with the editor's Undo, then chooses or undoes here | The edit is saved first, so the server and the editor agree |
| D14 | She drags an edge past the clip's last frame | The edge stops there and the timeline says why |
| D15 | Another version is asked for while one is made | The button waits; other versions can still be chosen |
| D16 | The undo takes the clip out | The panel goes back to Visuals and the chat card offers the version again |
| D17 | The account has no clips, or the app is older | No card, no section, no request |
| D18 | The largest text size, VoiceOver, Turkish and German | Every action is on screen and has a name |
| D19 | The event is malformed, has another `v`, or is sent twice | Nothing, or one card |
| D20 | The editor is opened from the Gallery, without the chat | The same versions |
| D21 | A check is refused, or its answer cannot be read | The spinner ends. "Check again" reads the clip and buys nothing |
| D22 | The chat and the editor are closed while a clip is made | The checks end and nothing is kept alive. They go on when one opens |
| D23 | A chosen version is saved | The preview goes on playing that version, before, while and after the video is finished |
| D24 | The clips cannot be read, or the switch is off, and a clip is selected | No scene action |
| D25 | She trimmed a version and did not save, then a choice, Undo or another version takes it off the card, and the app is closed | Each move says where the editor shows that version, read after the edit is settled (C58). A reopened editor starts each version where the server kept it; in one session her own trim comes first. A drag past the 0.3 s shortest window sends the trim the editor kept |
| D26 | She has unsaved edits on the clip's card and taps its Undo | The earlier version comes back in her window, with her edits and the trim she left on it |
| D27 | She trims the version on the card with its handle, does not save, picks the other version, and the app is closed | Opened again, picking her version, or Undo, brings it back where she trimmed it. Lost when: the editor never tells the clip which version it shows, the lookup reads the saved card instead of her drag, the card's file is not found in her Visuals, the start sent is the window's instead of the file's, the reopened editor shows its own card instead of the server's, or the other version takes her trim |

### Joke clips timed to the punchline (KRI-1826)

A joke clip shows one nonliteral object doing one thing while she says a figurative phrase, and gives
the picture back to her as she reacts. Talking edits only. Code: `services/cutaway_ideas.py` (the
idea), `services/punchline.py` (where the clip may play, no I/O), `agents/punchline_idea.py` (the
writer). It is a cutaway whose takes carry `idea_id`, so everything above still holds unless said here.

The app must also name `punchlineClips` in `X-Kria-Client-Features`; an older app gets 426 on the idea
and cue routes and on a quote or Make clip with `idea_id`.

**The idea.** `POST /{item}/cutaways/ideas` `{quote, said_at_s?, another?}` writes one, or keeps hers
with `{quote, object, action}`. It starts `proposed`. Nothing is priced until it is `approved`
(`idea_not_approved`). `PATCH .../ideas/{id}` `{object?, action?, reaction_at_s?}` edits it; new text goes
back to `proposed` and an earlier digest is `quote_changed`. The prompt is built from the approved
fields alone (`joke_prompt`), is in the digest, and is what every take of the clip buys. It says that
the picture is a metaphor and not a real event, with no people, faces, words or logos. An idea that
names a person or a brand is refused (`idea_not_allowed`).

**The reaction.** It is the end of the phrase's last word in the recording. `basis` is `pause` when at least
0.3 s without words follows, and `words` when she talks on. No stored face or expression analysis covers
the recording, so the smile itself is not detected; her own `reaction_at_s` wins (`basis: creator`), up to 3 s after
the last word.

**The rule.** The clip plays between the first word of the phrase and the reaction, 2 s long when there
is room, ending at the reaction. The phrase and the reaction are stored as seconds of the recording
(`assembly_plan.punchlines`), and both are resolved again on every Save (all three Talking compile
paths) and every read of the clip. A card outside comes back in; her own shorter trim inside stays.
On an open timeline the clip follows its words when she puts the parts in another order; when the
words no longer play in one go, it uses the part that runs into the reaction, and of two such parts
the one that plays more of the words. The card and its cue
leave, and the speaker shows, with `punchline.reason`:

| `reason` | When |
| --- | --- |
| `too_short` | Less than 1.5 s is left between the words and the reaction |
| `words_changed` | The transcript no longer has the phrase there, or a cut took a word out |
| `idea_rejected` | She said no to the idea |
| `place_taken` | There is room, but another card of hers plays there. Once that one is away, choosing the take puts the clip back |

Her voice and the recording are never touched, and the paid takes stay in the list. Editing a caption is
not a change to the transcript.

**The cue sound.** `POST /{item}/cutaways/{id}/cue` `{sound_effect_id}` puts one catalog sound at the clip's
start as an ordinary `sound_effects` row; null takes it out. She can move it inside the clip. When it
is outside, for example because she dragged only the card, a Save or the next read of the clip puts it
back at the clip's start. The card and the sound share
`effect_group_id = "punchline:<cutaway_id>"`. Muting or removing the sound leaves the clip and its media
id. Removing the clip removes the sound. The job keeps the clip's files and the row ids of its cards
and cues (`assembly_plan.punchlines`, `paths`, `cards` and `cues`), so both are still known when a
phone sends them back without the group. A card or a sound she added herself has another id and stays,
also when it is the same clip or sound. After a no, no card may show the clip, hers included (J9).

| # | Failure | What must happen |
| --- | --- | --- |
| J1 | The clip is ready | 2 s ending at the reaction, never before the phrase; the group and media id survive a Save |
| J2 | A price before approval, or after an edit | `idea_not_approved`, then `quote_changed`; nothing is bought |
| J2b | The idea is edited after its clip was bought | Every answer names the object and action of the clip on screen, or of the one being made. The new text is in the idea |
| J2c | A no and Make clip at the same time; more than 20 ideas | They take turns, so a refused idea is never bought; a bought idea is never dropped |
| J3 | Another version, or an idea naming someone | The same prompt; `idea_not_allowed` |
| J4 | The card is moved or trimmed, or a cut or another order of the parts moves the words (rebuilt cut, Range, open timeline) | The clip stays between the words and the reaction |
| J4b | She drags only the card, and the cue is left outside it | The cue plays at the clip's start |
| J5 | Revised words, short interval, rejected idea, also while the clip is still being made | The speaker shows, voice untouched, the paid take kept. Approving again allows it back |
| J6 | Caption edited and cue muted, saved, reopened, saved again | The same media id and window |
| J7 | The clip or the cue is removed, also after a phone dropped the group of both | The clip takes its cue along; the cue leaves the clip |
| J8 | Her own reaction second | The clip ends there; out of bounds is `reaction_out_of_range` |
| J9 | A phone saves an old card after a rejection, without the group | The joke does not come back |
| J10 | Another account, an older app, effect 10 closed, a Voiceover, an archived project | 404, 426, `unavailable`, `needs_speaker`, `project_archived` |
| J11 | An ordinary clip | No new field in the edit, the project or the plan |
| J12 | The ideas, the clips, the project or the project list is read | No prompt in any answer (chat's stored offers included) |
| J13 | A chat turn holds the draft while she says no or adds a cue | `busy`, and nothing changes |
| J14 | An app with clips but without `punchlineClips` opens an edit with a joke | It reads and polls it like any clip |
| J15 | She places the joke's clip a second time herself | Her card stays where it is, and no answer takes it for the joke's own. After a no both go |

An idea is `{idea_id, cutaway_id, quote, said_at_s, object, action, status, by, basis, starts_at_s, reaction_at_s,
reason}`. Every cutaway answer has `punchline`, null for an ordinary clip: `{idea_id, object, action, shows: "clip" |
"speaker", reason, earliest_start_s, reaction_at_s, basis, cue_id, cue_sound_effect_id}`. `starts_at_s`,
`earliest_start_s` and `reaction_at_s` are seconds of the video. The refusals are 409 with a sentence, like the
others: `idea_not_found`, `idea_not_approved`, `idea_rejected`, `idea_not_allowed`, `idea_unavailable`,
`too_many_ideas`, `needs_speaker`, `joke_too_short`, `reaction_out_of_range`, `cue_needs_clip`, `sound_unavailable`.

**On the iPhone.** `Kria/Core/JokeIdea.swift` (the idea and its routes) and `Kria/Features/JokeCards.swift`
(the screens); `CutawayCoordinator` holds the ideas next to the clips. The chat's `cutaway_idea` event draws
the clip card with the idea on it. "Use this joke" approves, and only then does the card ask for a price and
offer "Make clip". "Change joke" edits the object and the action, which drops the price until she says yes again.
In the editor a joke's versions also show the idea, "End the joke at the playhead" (`reaction_at_s`) and the
sound: one from the sound catalog, or none. Its volume is in the Sounds panel, like any sound effect. Unsaved
edits are saved before each of these, because the server writes into the saved edit. Where the speaker shows,
the chat card says why. Failure list, written before the code (`CutawayTests`, `CutawayUITests`):

| # | What goes wrong | What must happen |
| --- | --- | --- |
| P1 | "Make clip" shows before she approved the idea | Only the idea and her answers show, and no price is asked for |
| P2 | "Use this joke" is tapped twice | One approval, then one price, for the idea and not for the words alone |
| P3 | She changes the joke after her yes | The old price is gone and the idea waits for a new yes |
| P4 | The idea is gone or cannot be read | A sentence and "Try again", never an endless spinner |
| P5 | The app is closed after her yes | The card comes back with its price and asks for no second yes |
| P6 | A sound is chosen or removed, also over an edit that cannot be saved | The versions stay the same; nothing is written over her unsaved edit |
| P7 | The speaker shows instead of the clip | The card says why, also for a reason this app does not know |
| P8 | An ordinary clip, or an event without its idea | No joke control, no card |
| P9 | The largest text in German | Every action is on screen and named |
| P10 | The clip is deleted and its sound plays on until the next Save | Both go at once and one Undo brings both back. A sound she added, or one of another group, stays |

**The "Joke clips" page.** In Visuals, `Kria/Features/JokeList.swift` asks for a joke without the chat. She types
the words she says, or picks a sentence of the captions and shortens it, and Kria writes an idea; "Write my own idea"
sends her object and action instead. Under the form is every idea of the edit, newest first and refused ones last,
on the same card as in the chat. The row shows only on a Talking edit whose server has listed the ideas. Asking for
words that already have an open idea makes another one beside it. An own idea, and another idea, are asked for only
once: after a lost answer the list says whether the idea was kept. Failure list, written before the code:

| # | What goes wrong | What must happen |
| --- | --- | --- |
| P11 | The page is offered in an edit that cannot have a joke, or before the server listed the ideas | No row in Visuals |
| P12 | "Get an idea" is tapped twice, or its answer is lost | One idea |
| P13 | The words already have an open idea | A new idea beside it; the old one keeps her answer |
| P14 | The words are not said, or leave no room for a joke | The server's sentence, and her words stay in the form |
| P15 | The edit has changes that are not saved | They are saved first. An edit that cannot be saved asks for nothing |
| P16 | An idea's clip is already in the video, or was taken out | "Open" selects its card; "Use this version" brings it back and makes nothing new |
| P17 | She answers an idea while the list is being read | Her answer stays |
| P18 | The largest text in German | Every action on the page is on screen and named |

Accepted limit: words she says more than once get the joke at the first place.

An open timeline with more than one source knows only the
first take's words, so a joke on a later take goes back to the speaker at that Save.

Accepted limit, rollback: code from before this feature refuses a saved lane row that has
`effect_group_id` (`extra="forbid"` in `phone_subtitled_lanes`). Once the first joke is saved, a
rollback past this feature breaks every later Save of that edit until the newer code is back. Edits
without a joke are not touched.

```bash
cd src/apps/api
.venv/bin/python -m pytest tests/services/test_punchline.py tests/services/test_punchline_clips_postgres.py
.venv/bin/python -m app.cli.verify_cutaways --out /tmp/cutaways --scenario punchline-tr
```

### Asking in chat (KRI-1822)

A creator can ask in chat for a clip over a spoken passage. The copilot answers
`request_cutaway {quote, said_at_s?, idea?}` only while `GENERATED_CUTAWAYS_ENABLED` is on for
the account, the edit is Talking or Voiceover, and `cutaways.build_ok` accepts the sending
build (protocol 78 and the `generatedCutaways` token). Closed: no `cutaway` family and no
`cutaways` section, so the copilot prompt is byte-identical.

The turn never pays. It finds the quoted words on the recording clock (the snapshot lists
`SPOKEN WORDS` with recording and cut-video seconds) and refuses a collision. When the creator's
own footage already shows the words, it suggests only that footage and offers no clip; a weaker
match names the footage and still offers one ("Her own footage first", below). After the commit,
`tasks.run_chat_cutaway_actions` writes a passage-specific prompt (a prompt that names a
title, a logo or a real person is rejected and the fixed template is used), stores it so the
later quote digest stays stable, and posts one `cutaway_offer` event. The template repeats the
spoken words and replaces only names on the known list, so places, days and teams stay. A
written prompt is rejected for a capitalised name from the quote, with or without a suffix
("Zidane's", "Zidane'nin"), never for letters inside another word. Asking again posts a new
`offer_id`, so the app draws a new card:

```json
{"event_type":"cutaway_offer","payload":{"v":1,"item_id":"...","offer_id":"...","cutaway_id":"...","quote":"...","said_at_s":9.8}}
```

**Joke ideas from chat** (KRI-1826). `request_joke {quote, said_at_s?, idea?}` is offered only on a
Talking edit and to a build that also names `punchlineClips`: the `cutaways` section then lists `jokes`
(the project's ideas), which opens the family `cutaway_joke` and its own fragment
(`prompts/edit_copilot_ops/cutaway_joke.txt`). Every other prompt is byte-identical. The turn checks that
the phrase leaves room for a clip and says that an idea is coming. After the commit the same task writes one
idea through `cutaway_ideas.propose_idea`, with what she asked to see (`wish`), and posts:

```json
{"event_type":"cutaway_idea","payload":{"v":1,"item_id":"...","idea_id":"...","cutaway_id":"...","quote":"...","said_at_s":9.8}}
```

The card reads the idea from `GET .../cutaways/ideas`, because she may change it. The price comes only
after she approves it there; chat cannot approve or reject. Asking again writes a new idea and leaves the
earlier ones. The idea's id comes from the turn, so a task that runs twice stores one idea and one card. If the
writer has no idea, chat says so once. Footage of hers that shows the phrase is named beside the idea,
which costs nothing. Failure list: `tests/kria/test_joke_chat_postgres.py`.

**Her own footage first** (owner decision, 25 Dec 2026). Footage already shows a passage
(`cutaway_chat.shows`) when it is a ready video the creator brought herself, never a generated
one, and at least two different content words and three quarters of all the different content words
of the quote stand in what Kria saw in the footage or in what the creator wrote about it.
Small words ("and", "bir", "und"), words under three letters and the file name do not count. Neither
do words for how a picture is filmed ("slow motion", "yakın çekim", "Zeitlupe"): they are left out of
both sides, and a word that may be either ("portrait", "camera") counts as missing. Forms of a word
are one word, hers and the footage's together ("moved" and "moving", "şehir" and "şehrin", "Haus" and
"Häuser"), and words that only begin alike are not ("star" and "start"). `services/word_forms.py`
knows the endings of English, Turkish and German; the small words tell the language.
A talking video from
Visuals that the edit already uses as a take is not footage here, for a weaker match either
(`visual_talking_takes.without_adopted`). With an `idea`, the footage must show the idea, alone or
together with the quote. The rule is strict on purpose: a miss only brings the footage and the offer
together, as before, and a wrong hit costs the creator one more message. The words are compared as
written, so a Turkish passage matches footage the creator described in Turkish, not Kria's English
description.
Accepted limit: only words are compared, not what the sentence says, so "I did not win the cup" counts
as shown by "a man lifting a cup after a win", and three words of four are enough, so "şarkı
söylerken sahneden düştüm" (I fell off the stage while singing) counts as shown by a girl who sings on
a stage. She gets the clip by asking again. `tests/fixtures/cutaway_chat/footage_pairs.json` holds labelled pairs in the three languages;
measure both kinds of error on it before changing the rule.

The reply repeats the spoken words, names the footage and says that asking again brings a new clip.
Nothing is started or stored but the passage itself, on the turn's own plan
(`plan_json["cutaway_footage"]`: `quote`, `item_id` and the seconds on the recording `from_s`,
`to_s`), written in the same commit as the reply. A later turn of the chat asks again when its
words share any time on the recording with such a passage, however they are phrased and whatever
was cut since. A turn never reads its own record, so a turn that runs twice answers the same.
Once she has asked again, the clip stays on offer for that passage.

`visible_events` leaves that event out of the thread read and the delta read for a build that
`cutaways.build_ok` refuses. Make clip is still the paid step. The clip is a muted overlay;
captions and the original audio stay.

Tests: `tests/kria/test_cutaway_chat_postgres.py`, `tests/kria/test_cutaway_footage_words.py`,
`tests/agents/test_cutaway_chat_ops.py`, `tests/agents/test_cutaway_prompt.py`.

| # | What goes wrong | What must happen | Submits |
| --- | --- | --- | --- |
| H1 | EN ask over quoted words | Offer event; nothing paid | 0 |
| H2 | TR ask | Turkish reply and the same offer | 0 |
| H3 | Pause cut before the words | `start_s` on the edited-video clock | 0 |
| H4 | Collision (`no_room`) | Chat refusal; no event | 0 |
| H5 | The creator's own footage already shows the words | Suggest only that footage; no offer, no claim that anything was prepared. Asking again for the passage (after a reload, in other words, after a later cut) brings the offer; a turn that runs twice answers the same | 0 |
| H5c | Footage shares one word (also in two forms), it is the edit's own talking take, only its file name matches, or it shows another picture than the idea | Name the footage, but never her own take, and still offer the clip | 0 |
| H6 | Flag off, protocol below 78, or no `generatedCutaways` token | No family, no offer, op dropped; the event is hidden | 0 |
| H7 | Quote after the offer | Stored prompt; digest stable | 0 |
| H8 | Writer names a logo or a player | Rejected; the template is stored | 0 |
| H9 | Host is neither Talking nor Voiceover | No family, no offer | 0 |
| H10 | Task redelivered | One offer | 0 |
| H11 | Asking again | A new `offer_id` and a new card | 0 |
| H12 | Two clip asks, or a clip beside a scene | Both start | 0 |
| H13 | Lost earlier offer after a later ask | The repair job still redrives the first | 0 |
| H14 | Repeated words after a pause cut | Video-clock second maps to the recording | 0 |
| H15 | Suggestion dismissed while the writer runs | The dismiss stays | 0 |
| H16 | Quote over 300 characters | Explain; no "Try again" | 0 |
| H17 | Question back with a clip ask | The clip request still starts | 0 |
| H18 | Refused clip beside another request | Do not claim changes were prepared | 0 |
| H19 | Older task redelivered after a newer offer | No extra writer calls | 0 |
| H20 | Asking again, then reload from Postgres JSONB | `cutaway_id` and the stored prompt are the newest offer | 0 |
| H21 | More than 20 stored offers, JSONB reload | The 20 newest offers stay | 0 |
| H22 | Cut-video second within 1s of another recording second | The later word keeps its recording second | 0 |
| H23 | A legacy offer with no `cutaway_offer_ids` entry, plus a newer listed offer | The listed offer stays newest | 0 |

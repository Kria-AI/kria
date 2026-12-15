---
name: scene-taste
description: Review, restyle or add styles for Kria's generated scenes (full-screen and see-through scenes the scene designer writes). Use when scenes look generic, when adding or changing a scene style, an engine move, or the scene-design skill, or when judging a batch of generated scenes.
---

# Scene taste

Kria's generated scenes should look like one designed frame sequence, not a dashboard. The
runtime skill the designer reads is `src/apps/api/app/agents/skills/scene-design/` (SKILL.md plus
`styles/*.md`). This skill is how we judge and change it. Never ship taste without a rendered board.

## The loop

1. **Collect.** Real scenes from prod (`python scripts/admin.py --prod GET creation-threads/<id>/scenes`, run from the main checkout) or the corpus. Failed scenes too: they show what the designer does when it has nothing to draw.
2. **Render a board.** `python -m app.cli.scene_review_board --scenes <json> | --docs-dir <dir> [--assets <dir>] --out <dir>` (set `STORAGE_BUCKET` and `DATABASE_URL` to placeholders). It writes `index.html`, MP4s and stills; see-through scenes sit on a gradient plate. Open it in the browser before asking anything.
3. **Ask by tile.** Number tiles the way the board does (natural order) and use the same ids in questions. A question about something Emir cannot see is refused.
4. **Prototype with real passages.** Author scene docs by hand for the real content (never lorem ipsum), run `check_scene_doc`, render, look. Fix spacing before showing.
5. **Write the ruling down.** `references/taste.md` and the memory file, dated.
6. **Change the runtime skill or a style file**, then bump nothing by hand: `prompt_version` is a fingerprint of the skill, styles, teardowns and references.
7. **Gates.** `pytest tests/evals/test_scene_designer_evals.py tests/pipeline/test_scene_doc.py tests/pipeline/test_scene_variety.py tests/pipeline/test_scene_intake.py`, `python -m app.cli.scene_variety_report`, `make verify-scenes` (prod image; the emoji case only passes there), free pixel checks (`frames_from_video` + `read_frames`) on any new reference.
8. **Paid steps need approval** (cap $2 a run): cassette re-record, `compare_scene_models`, `scene_intake --live`. Ask first.

## Adding a style

A style is a short file in `scene-design/styles/<id>.md`: ground, type, composition, motion, bans. It holds rules, never coordinates for a fixed layout. Add a reference scene in the style (`prompts/scene_references/`) and a teardown with EN and TR examples that pass the designer's gates. Check the variety report: no layout, palette or parts bucket may pass 50%.

## Traps found so far

- Any digit on screen must be in her words (`ungrounded_number`): never number rows with 1, 2, 3.
- `text` boxes: y is the box centre; keep every box above `captions_start_at_y` (y 1190) and inside the 54 px side margins; ink can overshoot the box (`ink text_off_canvas`).
- Anton at 480 dropped the "%" glyph; cap display figures near 400.
- A `picture` background cannot carry text directly; use a filled scrim node and set `on`.
- The frame check's `off_idea` is a real vision verdict: a scene that only shows a sentence of her words fails it. 18 of 46 prod scenes failed this way (about 7 ideas, one retried 7 times).
- Pictures in scenes come from the creator's own item media; real named-person photos need a supply path first.
- Host ffmpeg 8.1.1 reports JPEG duration 0.04 s, so `_normalize_motion_asset` rejects JPEGs there; PNG passes.

See `references/taste.md` (rulings), `references/anti-slop.md` (bans), `references/method.md` (tear down a reference, add an engine move).

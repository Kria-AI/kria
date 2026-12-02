# KRI-1732 evidence: the frame check on the make path, real renderer

Run on 2026-12-02 against a migrated scratch `*_test` database, with Deno and the CanvasKit cache:

```bash
src/apps/api/.venv/bin/python scripts/kria/score_kri1732_scene_frames.py --real-renderer
```

The chain of `tests/fixtures/kria_replay/kri1732_scene_frames/fixture.json`, every scene rendered by
`render_scene`. The designer (replayed) first answers each picked idea with the KRI-1718
late-panel scene. Verdict: **VERIFIED**, renderer `render_scene`.

- PASS: each first render fails its look and never becomes a Visual
- PASS: the scenes are placed remade and as her own words
- PASS: a remake is told what failed
- PASS: the fallback shows her own words
- PASS: two designs and no paid look per scene at the shipped budget
- PASS: only the placed scenes are Visuals, and the draft shows them
- PASS: the daily count is the two scenes she started, not their five renders
- PASS: admin job-debug has each look and follow-up

Every render, in order:

| Stage | State | Failure | Look | Codes or reason |
| --- | --- | --- | --- | --- |
| first | failed | scene_frames_failed | fail | text_low_contrast |
| first | failed | scene_frames_failed | fail | text_low_contrast |
| remake | ready |  | unchecked | budget_off |
| remake | failed | scene_frames_failed | fail | text_low_contrast |
| fallback | ready |  | pass | pixels_only |

`montage.png` shows the three frames the check read of each render, in the same order. The first
two rows and the fourth are the late panel: white text that the light panel swallows on the settled
frame. No model was called: the frame-check budget is 0 (the shipped default), so passing renders
are `unchecked` (`budget_off`) and the fallback is read by the pixels only.

## Fallback scenes through the real renderer

A false fail of the fallback would refuse her scene outright, so the fallback of her own words was
rendered with `render_scene` and read by the pixels for three more passages (`fallbacks.png`, the
three check frames of each):

| Passage | Frames | Pages | Pixels |
| --- | --- | --- | --- |
| English, 8 s, 31 words | 240 | 4 | pass |
| Turkish, 4 s (İ, ı, ğ, ş, ü, ö, ç) | 120 | 2 | pass |
| English, the shortest scene | 60 | 1 | pass |

A one-off script ran `fallback_scene`, `render_scene`, `frames_from_video` and `read_frames` (not
committed). The scene variety report's `pixel_check`
(`python -m app.cli.scene_variety_report`) also read all 20 corpus scenes, English and Turkish,
with no finding.

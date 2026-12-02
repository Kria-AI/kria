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

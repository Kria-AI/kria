# KRI-1732 scene frame check replay

`make kria-replay FIXTURE=kri1732_scene_frames` runs `scripts/kria/score_kri1732_scene_frames.py`.
`tests/routes/test_scene_frames_make.py::test_the_chain` runs the same chain in CI. Both drive
`tests/kria/scene_frames_chain.py` on a real `*_test` Postgres database. Nothing calls a model or
the network: the designer is replayed from this fixture, and the frame check runs at the shipped
budget of 0, so its pixel half decides and nothing is reserved.

The chain starts from the KRI-1723 chain's set and picks two ideas. The designer's first answer
for each is the KRI-1718 `late_panel` scene: white text, and a light panel that fades in behind it
after the frame the renderer reads the text at. The checker and the renderer pass it; the frames
do not.

1. Each first render fails its look (`text_low_contrast`) and never becomes a Visual.
2. The first scene is designed once more, told what failed, and its remake is placed (`remade`).
3. The second scene's remake is the same broken layout: it falls back to her own words, read by
   the pixels only, and is placed (`fallback`).
4. Two designs and no paid look per scene; the daily count is the two scenes she started.
5. The draft shows the two placed scenes; the admin job trace has each look and follow-up.

| Fixture key | What it pins |
| --- | --- |
| `picks` | The ideas of `kri1723_scene_set` she picks. |
| `late_panel` | The panel's fill and the frames it fades in over. |
| `designs` | Per idea, which layout the designer answers first and when remaking. |
| `expect` | Each scene's `frames` outcome, the first look's codes and the fallback's words. |

The renderer is the FFmpeg ink stand-in (`tests/services/scene_harness.py`). With Deno and the
CanvasKit cache present, `--real-renderer` renders every scene with `render_scene` instead. The
scorecard writes `.dev/kri1732-scene-frames/report.json`. Exit 0 means every check passed.

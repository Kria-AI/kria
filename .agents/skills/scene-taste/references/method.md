# Method

**Tear down a reference.** Collect 2 to 3 stills or a clip; run `python -m app.cli.scene_intake draft` (free mode) for a draft teardown, rewrite its words and cites, review, approve. A teardown records `use_when` and `why_it_works` in plain words.

**Prototype a style.** Write a small Python generator that emits scene docs (helpers: left-grid text, hairline, dot, entrance keyframes, a `fit` that keeps boxes inside the safe frame). Check with `check_scene_doc`, render with the board tool, read the contact sheet.

**Add an engine move.** Schema in `app/pipeline/scene_doc.py`, Python compile/keyframes, drawing in the Deno runtime, checker rule, a line in the failure list of `docs/pipelines/generated-scenes.md`, a negative control, a variety axis. Alpha scenes: run `scripts/ios/verify-scene-alpha.py`.

**Blind compare.** `compare_scene_models` on fixed passages, old skill against new; Emir picks without labels. Paid; ask first.

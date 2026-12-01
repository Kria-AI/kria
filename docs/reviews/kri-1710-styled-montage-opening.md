# KRI-1710: Styled montage opening and later card

The opening must retain the whole approved hook in its selected look at the start of the first iPhone recipe. A separately approved later card may reuse one of the hook's words. Its position must not prevent the opening from passing verification, and it must still play only in its own time window. A missing, changed or reordered opening word must not pass.

The synthetic fixture starts with a landscape guided montage and a Bold + marker opening followed by a city card. It exercises actual guided text styling, intro fitting, native recipe compilation, and the device pin. Only the source sampler and external font selection are controlled. Both the painted runs and the editor rows are inspected. A copy of the compiled recipe with a changed opening word still fails the actual contract verifier with `field_path=opening_title`.

Run from `src/apps/api`:

```sh
python -m pytest -q --tb=short tests/tasks/test_intro_look_montage_worker.py tests/pipeline/test_intro_scene_pick.py tests/pipeline/test_phone_title_look.py tests/tasks/test_intro_scene_worker.py tests/services/test_intro_styles_contract.py tests/services/test_creator_render_contract.py tests/pipeline/test_phone_guided_plan.py
```

Baseline: the new worker replay failed at the device pin with “This edit is missing confirmed on-screen text.” After the fix: 414 tests passed. The separate dispatcher suite had 21 localhost database access failures, with the same failing test names before and after the change; the rest passed. The worker fixture did not use the production footage, model or device. No physical export, chat intent fix, or rollout is claimed here.

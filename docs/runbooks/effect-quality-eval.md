# Effect quality evaluation runbook (KRI-1833)

## Routine CI (zero paid calls)

```bash
cd src/apps/api
.venv/bin/python -m app.cli.evaluate_effects --out /tmp/effect-eval
.venv/bin/pytest tests/evals/test_effect_quality_evals.py -q
```

The CLI writes `report.json`. Exit 0 means the harness accepted the cached
regression set: 01 and 04 rejected, 03 and 08 kept, edge cases matched, paid
calls zero. The release decision in the report is still `hold`.

The harness shells out to `ffmpeg` and `ffprobe`. The Agent evals structural
job installs `ffmpeg` with the Skia runtime libraries before `pytest tests/evals/`.

Do not set `KRIA_EFFECT_EVAL_LIVE` in CI. The suite refuses fal hosts.
See `.env.example` for the three live-run flags.

## Live paid evaluation (separate approval)

A fresh paid run is not part of this ticket's CI path. It needs all of:

1. Explicit approval recorded as `KRIA_EFFECT_EVAL_APPROVED=1`
2. A positive budget in `KRIA_EFFECT_EVAL_BUDGET_USD`
3. `KRIA_EFFECT_EVAL_LIVE=1`

This revision still refuses to spend after those flags: it records the gate and
exits. A later approved job may call fal. Until then, missing approval or a
zero budget is a refusal, not a free run.

Never switch endpoints to make a live run cheaper. Never use a paid model as
the default judge. Never put creator media or signed URLs in the public report.

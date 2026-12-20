# Effect quality evaluation (KRI-1833)

Server-side harness that compares unchanged cut, native movement, animated still
and a generated alternative on the 11 fal prototype examples. Routine CI uses
cleared synthetic fixtures and makes zero paid calls.

Code: `app/evals/effect_quality.py`, `app/evals/effect_checks.py`,
`app/evals/effect_media.py`. Catalog:
`app/evals/data/effect_quality_catalog.json`. CLI:
`python -m app.cli.evaluate_effects`. Tests:
`tests/evals/test_effect_quality_evals.py`. Live-run gate:
[runbook](../runbooks/effect-quality-eval.md).

## What it compares

Each of examples 01–10 is rendered four ways from the same synthetic start and
end stills:

| Treatment | What it is |
| --- | --- |
| `unchanged_cut` | Hold the start still, hard-cut to the end still |
| `native_movement` | Native pan across a blend of the same stills |
| `animated_still` | Slow push-in on the start still |
| `generated` | Cached stand-in for the fal take, including the known defects |

Example 11 is a cached instrumental click track. Music has no picture treatments.

The catalog stores the Linear prompts, endpoints and payloads verbatim
(`fal-model-routing-and-11-tested-prompts-v1`). A request that names a different
endpoint is refused.

## Checks

A check is `passed`, `failed` or `unverified`. Unverified is never rewritten as
passed. Matching start and end frames is recorded and is not enough to accept a
take.

Captured per treatment: reference hashes, intermediate frames, timing, source
holds, motion jumps, legibility, speech masking. Human verdicts come from the
KRI-1836 pre-screen and stay `unverified` where the creator panel did not run.

Required negatives, even when endpoints match:

- **01 · Arch to marina** — hard cut at the tunnel exit
- **04 · Clock to sunset** — temporal jump and invented clock detail

Positive controls: **03 · Palace to Bosphorus** and **08 · Lisbon illustrated
intro**.

Edge fixtures cover English and Turkish, short handles, embedded captions,
faces, logos, portrait and landscape, mixed frame rates, and compromised
(truncated) input.

## Editing and spend invariants

- A generated take never replaces the approved edit. Unsafe, unusable, failed
  and unverified takes are rejected. A passed take is offered as a
  `separately_approved_variation`; the report keeps the original and names
  `original`, `prior_take` and `separately_approved_variation`.
- Native changes and restoration increment the paid-call counter by zero.
- The default judge is `deterministic_pixel`. A paid model is refused as the
  default test judge.
- Public reports contain fixture ids and hashes only. No creator media, signed
  URLs or provider keys.

## Accounting

Cached take rows report first-take acceptance, rejected charges, latency
p50/p90/p95, and spend divided by accepted takes. A cohort with zero kept takes
sets `zero_kept` and leaves `cost_per_accepted_take` null.

## Release

The published decision is **hold**. Offline negatives and positive controls can
pass while the creator-panel measurement and any live paid evaluation remain
unverified. Family release is a later approved step, not this harness.

## Failure modes

Written before the harness:

- F1 01 is rejected despite matching endpoints
- F2 04 is rejected despite matching endpoints
- F3 03 and 08 pass
- F4 start/end-only scoring would accept 01 and 04
- F5 unverified stays distinct from passed
- F6 a rejected take keeps the approved edit
- F7 native change and restore make zero paid calls
- F8 a silent endpoint switch is refused
- F9 a paid model is not the default judge
- F10 live paid evaluation needs approval and a budget
- F11 public reports contain no creator media
- F12 zero-kept cohorts are flagged
- F13 the listed edge cases are covered
- F14 a clean 01 take passes when the hard-cut defect is removed
- F15 invented clock fails on digit glyphs, not on the sunset disc
- F16 embedded source marks are read from decoded frames; a clean frame passes
- F17 truncated input fails decode; a valid clip passes
- F18 a late snap-hold or a hold that matches neither source fails; a blend passes
- F19 speech masking reports the measured face band

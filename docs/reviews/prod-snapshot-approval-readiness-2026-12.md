# Prod flag snapshot: approval readiness is on (2026-12-19)

Found during the KRI-1843 work (#2783, #2785): both bugs only happen under approval
readiness, which production runs for every account, yet the tests that claim to run "as
production does" (`tests/_prod_profile.py`) passed. The snapshot those tests read,
`src/apps/api/tests/prod_flags.snapshot.json`, recorded `kria_approval_readiness_enabled`
as `false` with `source: default` (the code default).

## Evidence that production has it on

No secret value was read. `fly secrets list -a nova-video --json` on 2026-12-19:

| Secret | Status | Set | Digest compared with |
| --- | --- | --- | --- |
| `KRIA_APPROVAL_READINESS_ENABLED` | Deployed | 2026-10-30 | equal to `PHONE_RENDERING_ENABLED` |
| `PHONE_RENDERING_ENABLED` | Deployed | 2026-09-11 | true per `live:phone-render-config` |
| `CLOUD_RENDER_EXECUTION_ENABLED` | Deployed | 2026-11-02 | different (false per DECISIONS.md 2026-11-02) |
| `KRIA_APPROVAL_READINESS_USER_IDS` | not set | | allowlist keeps the code default `[]` |

## Change

Written with the script's own path, not by hand:

```
cd src/apps/api
python scripts/prod_flag_snapshot.py set KRIA_APPROVAL_READINESS_ENABLED=true \
  --source "fly-digest:readiness-2026-12-19" --describe "<the evidence above>"
```

Only `kria_approval_readiness_enabled` and its new source description changed; a
key-by-key diff of the JSON before and after shows no other entry moved.
`python scripts/prod_flag_snapshot.py check` passes.

## Checks run (macOS, local Postgres, no model calls)

| Check | Result |
| --- | --- |
| Every test file that uses the prod profile or `tests/kria/talking_thread.py`, plus `tests/test_prod_flags_snapshot.py` (146 files) | 4269 passed, 39 skipped (paid German recordings not yet made; one phone-compile probe owned by the parity guard), 0 failed |
| `make verify-kria` test set | 15857 passed, 8 failed, 14 skipped, 54 xfailed |
| The same 8 tests on the old snapshot | the same 8 fail |
| Offline route scorecards (`scripts/kria/score_route.py`), 23 fixtures, old vs new snapshot | identical exit codes and grades |

The 8 `make verify-kria` failures are in `tests/kria/test_render_review_admission_postgres.py`
and `tests/kria/test_initial_render_review_admission_postgres.py`. They need Linux:
`render_review_evidence._resource_limits_supported()` is `sys.platform == "linux"`, so on
macOS every review ends `resource_limits_unavailable`. They do not read the snapshot.

No prod-profile test failed, because most readiness journeys already turn readiness on by
hand after `apply_prod_profile` (for example `test_story_order.py`,
`test_readiness_recheck_fixed_point_postgres.py`, `test_kri1294_choice_request_journey.py`).
Those overrides are now no-ops; they are left as they are.

## What changed in the scorecards

The scorecards' grades did not change, but five fixtures' approval cards did
(`voiceover_montage`, `lipsync_song`, `slide_post`, `narrated`, `speech_excerpt`). Under
readiness a length the route cannot meet is listed both under "Have a look at these in the
video:" and as "I can't make this video the length you asked for yet". That is a card bug
under the production setting, filed as KRI-1878; this change does not fix it.

## Still not recorded

The same digest comparison shows 109 more boolean settings that are on in production but
recorded as `false (default)`, all turned on after the last broad comparison (2026-10-08).
They are listed and tracked in KRI-1879. This change records readiness only.

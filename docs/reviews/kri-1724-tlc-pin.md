# KRI-1724: TLC jar pin and kria_turns resync

## Why the pinned checksum stopped matching

`formal/kria_turns/verify.py` and `formal/ios_edit_flow/verify.py` downloaded
`https://github.com/tlaplus/tlaplus/releases/download/v1.8.0/tla2tools.jar` and pinned two
different SHA-256 values for that one URL (`dae639a1…` and `fc6878c6…`). Neither was wrong
when it was written. v1.8.0 ("The Clarke release") is a GitHub **prerelease** that tlaplus
rebuilds and re-uploads from `master`: on 2026-12-05 the release API showed the release
published 2026-12-03T19:38:45Z, its `tla2tools.jar` asset created 2026-12-03T19:37:16Z with
digest `05d74114…`, the same bytes as the `rolling` release, and a jar that reports
`Version 2026.12.03.193208`. The issue (2026-12-01) saw `df7cef5d…`, a build in between. So
every pin of the v1.8.0 jar goes stale at the next rebuild.

## The new pin

`formal/kria_turns/verify.py` now downloads **v1.7.4** ("The Xenophanes release", not a
prerelease):

| Check | Result |
| --- | --- |
| Asset | `tla2tools.jar`, 2,274,532 bytes, uploaded 2024-08-08T13:30:39Z, never updated since |
| SHA-256 (computed from the asset; GitHub shows no digest for pre-2025 uploads) | `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88` |
| Same bytes via the browser URL and the API asset endpoint (id 184694200) | yes |
| SHA-1 published in the v1.7.4 release notes | `bee4a54f3ee3d4afc347c3240ec2d9e93b075104`, matches |
| Jar manifest | `X-Git-Tag: v1.7.4`, revision `5a47802b`; TLC reports `Version 2.19 of 08 August 2024` |
| Independent pin | nixpkgs `tlaplus` 1.7.4 pins the same SHA-256 (`sha256-k2omIGHJ…`) |

v1.7.4 is the release that fixes tlaplus#971 (multi-worker liveness unsoundness). The
kria_turns rules are all invariants, and `-deadlock` and `-workers` read the same in both
versions' `-help`.

`formal/ios_edit_flow/verify.py` has the same stale v1.8.0 pin (`fc6878c6…`). It is left as
is here: moving it means rerunning its liveness suites under v1.7.4, which was not done on
this change.

## coverage.json resync (drift review)

`verify.py` reported ten covered functions changed since the last sync (the issue counted
nine on 2026-12-01; `_complete_read_turn` and `_reconcile_kria_turns_body` moved again in
KRI-1744 #2674). Each diff was read against `KriaTurns.tla` before `coverage.json` was
rewritten to `origin/main` `1d0d58abc`. None changes a modelled action:

| Function | What changed | Against the model |
| --- | --- | --- |
| `_complete_response_turn`, `_complete_draft_turn`, `_complete_read_turn` | A commit that finds its lease gone calls `_lease_lost` (logs; asks `run_kria_turn` to republish a lapsed lease of the same epoch); new payload fields | `_lease_lost` writes no turn state. The republish is another `Claim`, which the model already allows at any time. Lease check, revision fence, requeue and commit order are unchanged. |
| `_claim` | Logs an abandoned lease; an intent-repair turn (`KRIA_INTENT_REVIEW_REPAIR_ENABLED`, off) is cancelled and its queued successor set pending in the claim's transaction; snapshot fields | The claimed turn is the one active turn (pending, or planning with a lapsed lease), so cancelling it and starting one successor keeps `OneAtATime`; a successor committed after this transaction is left to `ReleaseStranded`. Not modelled; flag off. |
| `cancel_turn` | Steer now (`steer`, `only_if_queued`, removed-while-waiting mark), extra events, staged-tap rollback-and-retry | Still `Cancel` (turn to `cancelled`, events bump the revision) then a separate promotion (`CancelPromote`). `only_if_queued` only narrows `Cancel`. The retry rolls back before it writes. |
| `submit_turn` | Clip-order drag turns, free-text clip skip, pinned suggestions, payload fields | The drag turn is created `completed` in the request (two events, no worker): it never becomes active or queued. Its events only make a running turn's fence fail, which requeues it. Queue/pending decision unchanged. |
| `_load_thread_events` | Drops user messages removed while waiting | The planner reads a subset of `UpTo(...)`, so `AnswersOnlyUpToItsMessage` still holds. |
| `conversation_revision_matches_sync` | Also forgives `thread_renamed`, `overlay_set`, `scene_set` events | The model's revision only moves on user messages and cancels, so its fence is unchanged. |
| `_reconcile_kria_turns_body` | Logs an abandoned lease; dispatched-execution query moved to a helper | `Reconcile` unchanged. |
| `run_kria_turn` | Pinned-suggestion and refusal plans; after the commit, run records, suggestion refresh and a scene-set enqueue | Every reply still commits through the `_complete_*` functions above; a lease lost there is republished through the existing `requeue_turn_id` path. Scene-set events are forgiven by the fence. |

The `T:`/`R:` line numbers in `KriaTurns.tla` comments are from #1785 and are now stale; the
model itself is unchanged.

## Runs (2026-12-05, Temurin JRE 21.0.8, 2 TLC workers, `--no-replay`)

`python3 formal/kria_turns/verify.py --no-replay` from a clean `.dev/formal-kria-turns`
downloaded the v1.7.4 jar, matched the pin, and printed: model at 2 and 3 messages, all four
rules hold; `KriaTurnsBefore.tla` breaks exactly `AnswersOnlyUpToItsMessage` and
`NoStuckFollowUp`; all four teeth mutations caught; exit 3 (pass with the drift above).

The same steps run with the current v1.8.0 jar (`05d74114…`, pin bypassed in a scratch
wrapper only) wrote an identical `report.json`. Every exhaustive run explored the same
space in both versions:

| Run | v1.7.4 | v1.8.0 (2026-12-03 build) |
| --- | --- | --- |
| `KriaTurns.tla`, 2 messages | 59,624 distinct states, no error | same |
| `KriaTurns.tla`, 3 messages (each rule) | 3,934,438 distinct, 18,807,065 generated, no error | same |
| `KriaTurnsBefore.tla`, 2 messages, `OneAtATime` / `NoStaleCommit` | 59,641 distinct, no error | same |

Runs that stop at a violation report the same violated rule in both; only the number of
states seen before the first violation differs, as it does between any two multi-worker runs.

A stale jar is still refused: with `TLA2TOOLS` pointing at the v1.8.0 jar the script exits 1
with `sha256 05d74114… is not TLC v1.7.4 (936a2620…); point TLA2TOOLS at the jar from …`.
A stale jar in the default `.dev/formal-kria-turns` cache gets `delete it to download …`
instead; a `TLA2TOOLS` jar is never suggested for deletion, since the `ios_edit_flow`
scripts may still pin it.

# KRI-1863: "the confirmed edit is ready" before the render was queued

Montage remake on TestFlight build 2240, prod, 2026-12-18. Thread `d4b205f9`.

## Production receipt (read-only, `scripts/admin.py --prod GET`, 2026-12-19)

`creation-threads/d4b205f9-…/events` and `/turns`, events 39 to 44 (UTC):

| Seq | Time | Kind | `turn_id` in payload |
|---|---|---|---|
| 39 | 15:43:32.617 | `approval_approved`, `render_dispatched: false` | yes |
| 40 | 15:43:33.778 | `agent_assistant_review`: "Onayladığın video hazır…" | no (payload is `message` only) |
| 41 | 15:43:33.959 | `render_queued`, job `184a2c34` | yes |
| 43 | 15:43:41.559 | `render_cancelled` (creator Stop) | yes |
| 44 | 15:43:41.832 | `agent_assistant_render_failed`: "Bu video tamamlanamadı…" | no (payload is `message` only) |

- An `agent_` prefix is the thread's projection of a creator-session event
  (`routes/creation_threads.py`, `event_type=f"agent_{event.event_type}"`). Event 40 is the session
  `assistant_review` that `reconcile_render_state` appends with `_render_ready_message`, i.e. a
  thread poll, not the runtime-v2 observer (its `assistant_review`, event 61, carries the turn id,
  job and receipts).
- It landed 1.16 s after approval and 0.18 s before `render_queued`: inside the window where the
  `render.request` execution is `accepted` and the session is `executing` but still targets the
  previous, finished job. The turn's `render.request` execution only points at `184a2c34` after
  dispatch.
- The second remake (events 52 to 61) shows the same sentence at 15:49:46.017, 0.36 s before
  `generation_ready`: there the new job really was ready.

## Cause

`reconcile_render_state` held back the failed branch while an accepted, undispatched execution
still pinned the target job (`_pending_dispatch_pins_job`, KRI-765), but not the ready branch, so a
poll in that window announced the previous video as the one just approved and moved the session to
`awaiting_feedback`.

Event 44 followed from the same early move: with the session already in `awaiting_feedback`, the
poll after the Stop reached the failed branch for the cancelled job and posted the generic line.

## Fix

- The pending-dispatch check now runs once, before both the failed and the ready branch, for any
  terminal target job. Same bound as before (`OBSERVER_FAILURE_WINDOW`).
- A job the creator stopped (`failure_reason == "cancelled_by_user"`) no longer gets the generic
  "didn't finish" line from the poll; the thread already carries `render_cancelled`.

Tests: `src/apps/api/tests/kria/test_failure_line_postgres.py` (KRI-1863 section), real Postgres.

## Not here

- The "You stopped this video" wording on the job (`JOB_FAILURE_COPY["cancelled_by_user"]`,
  EN/TR/DE) is in PR #2783 (KRI-1843 part A); adding it here too would conflict with that PR.
- Two writers can still announce a finished video (this poll line and the runtime-v2 review line).
  Whether to retire the older one for runtime-v2 chats is an open owner decision (U1).

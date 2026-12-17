# KRI-1843: after Stop, the creator can keep editing the video she has

Filed 2026-12-17 from the KRI-1802 phone check (TestFlight build 2236, Talk to Camera,
Turkish). After the creator tapped Stop on a render:

- A. the stop was shown as a failure ("Videon oluşturulamadı") with an English line;
- B. her next two chat edits were refused with "Şu anki düzenlemeni açıp yerinde
  değiştiremedim…";
- C. "Yeniden yap" rebuilt the video without the "Kamp feneri" title she had added in chat;
- D. a request Kria had already refused (3D logo) came back in the remake's review list.

The four have four separate causes. **This PR fixes B.** A, C and D are written up below
with their causes so the follow-up work starts from evidence, not from the ticket text.

## B. Edits refused after a stop (fixed here)

### Production evidence (read-only, 2026-12-17)

- `admin creation-threads/2ca58f36…/turns`: the two refused turns (`08b9405c…`,
  `0fe850ce…`) carry `diagnostics.outcome.code = "editor_target_no_ready_variant"`.
- `admin jobs/c01f0724…/debug`: `status = cancelled`,
  `failure_reason = cancelled_by_user`, `error_detail = "Cancelled by the creator"`,
  `assembly_plan.variants = []`.
- The session's `last_good` still named the earlier ready video on the same item.

### Root cause

`cancel_render` leaves the plan item and the editor session pointing at the stopped job.
A re-plan that *fails* leaves the same shape, and KRI-1365 already handles it: when the
current job never rendered, `_last_ready_render` falls back to the session's `last_good`
and the edit lands on that video. The test for "never rendered", `job_never_rendered`
(`app/kria/planner.py`), only accepted the four failed statuses. A job the creator stopped
has status `cancelled`, so the fallback was skipped, `_load_editor_target` found no ready
variant on the stopped job and recorded the guarded miss `no_ready_variant`, and the turn
answered with the generic "couldn't open your current edit" reply. Every later edit hit
the same wall until she remade the video.

A second, narrower hole sat behind the first: a stop that lands mid-render leaves the
variant row `rendering`. `_load_editor_target` read that as a render still in flight
(`render_in_flight`, also guarded), which on a cancelled job never ends.

### Ways this could fail (written before the code)

1. Stopped job with no variant rows (the production shape) → edit must land on `last_good`.
2. Stopped job whose row was left `rendering`/`pending` → same; never "still rendering".
3. Stopped job that still has a `ready` row (an in-place re-render whose last good was
   restored by `lock_and_cancel_job`) → unchanged: that row is the target.
4. Stopped *first* render, no `last_good` → nothing exists to edit; the follow-up must
   re-plan (unguarded `no_render`), not dead-end.
5. A failed job with a row genuinely in flight → unchanged (`render_in_flight`).
6. The executor must agree with the planner: `_return_to_last_ready`
   (`app/tasks/kria_runtime.py`) checks `job_never_rendered` again under the commit
   locks before moving the item and session back. One shared function, so one change.
7. An edit that rewrites approved words on the fallback video is still refused and
   changes nothing (existing KRI-1365 case).

### Change

- `job_never_rendered`: a `cancelled` job counts as never rendered unless it has a `ready`
  row. Rows it left in flight do not count, because nothing will finish them.
- `_load_editor_target`: the two "render in flight" branches ignore the target row of a
  `cancelled` job.

No flag, no client change, no prompt change.

### Checks

`src/apps/api/tests/kria/test_kri1365_last_ready_edit_postgres.py` (real Postgres: submit →
worker → planner → draft commit). `test_follow_up_stages_a_shorter_edit_on_the_ready_video`
gained two rows: stopped with no variant rows (failure_reason `cancelled_by_user`, as in
production job `c01f0724`), and stopped with the row left `rendering`.

| Run | Result |
| --- | --- |
| Before the fix, `-k shorter` | 1 failed (stopped case, log `reason=no_ready_variant variants_seen=[]`), 2 passed |
| Fix applied, whole file | 6 passed |
| Fix applied, `in_flight_row` guard reverted, `-k rendering` | 1 failed (`reason=render_in_flight`) |
| Fix applied, stop / retry / device-render / failed-draft neighbours (7 files) | 191 passed |
| Fix applied, `tests/kria` (`-n 4`) | 15,041 passed; 8 failed, all in `test_render_review_admission_postgres.py` / `test_initial_render_review_admission_postgres.py`, which need real storage and fail the same way on clean `main` on this Mac |

The stopped rows assert what the KRI-1365 rows assert: the creator agent is not called, the
draft head is based on the ready job, the item's `current_job_id` and the session target
move back to it, the shortened timeline keeps the approved words, and no new job is made.

Not covered: cases 3 and 4 above have no test of their own (4 is the existing unguarded
`no_render` re-plan). A cancelled job that keeps a ready row other than the session's
target, with the target row left rendering, is still refused as before. An admin cancel
leaves the same status and gets the same fallback. No phone has run this. The check on TestFlight (stop a render, then ask for a
change in chat, expect the change on the video she had) is owed after merge and deploy.

## A. The stop is shown as a failure, with an English line (not in this PR)

Read from code, not reproduced.

- iOS maps job status `cancelled` to the failed stage
  (`src/apps/ios/Kria/Core/Services.swift`, `status == "failed" || status == "cancelled"`),
  so `FailedStage` shows its default title "Your video wasn't made".
- The body is `job.failureMessage`, which the server builds from `JOB_FAILURE_COPY`
  (`app/services/job_failure_reasons.py`). It has `cancelled_by_admin` and no
  `cancelled_by_user`, so the stop gets the default "Something went wrong…" line, and the
  projection is English only.
- Proposed: a neutral "You stopped this video" state on the phone for
  `cancelled` + `cancelled_by_user` (EN/DE/TR), plus a `cancelled_by_user` entry on the
  server as the fallback.

## C. The remake drops a title added later in chat (not in this PR)

Read from code and the thread's events, not reproduced.

- Early in the thread she said "Başlıktan vazgeçtim"; the thread stored
  `creative_copy_resolution {target: opening_title, status: "cancelled"}`.
- Later she asked for the "Kamp feneri" title. That was applied by in-place editor ops
  (requirement `r5`, receipt `met`), which write no copy resolution, so the folded title
  decision still reads "cancelled".
- A full re-plan folds that decision into `omitted_copy_targets = ["opening_title"]`
  (`_gate_unresolved_choices`), and `answered_brief` (`app/services/choice_questions.py`)
  then supersedes **every** live title text requirement, `r5` included. The remake's
  receipts list `r1`, `r2`, `r6` only.
- It is a property of the remake, not of the stop: the remake before the stop already
  lacked the title. A remake also rebuilds from the brief and strategy, never from the
  edited draft, so editor-only styling is lost by design.
- Proposed: an older "no title" decision supersedes only title requirements stated up to
  that decision (the ordering `_with_approved_copy` already uses for approvals), and the
  remake names what it leaves out.

## D. A refused request comes back in the remake's review list (not in this PR)

Read from code and the thread's events, not reproduced.

- The 3D-logo ask became requirement `r6`. Its receipt on the edit turn was `not_possible`,
  but the brief kept `r6` with `status = "open"`.
- A remake lists every live requirement and re-checks them with
  `build_receipts(include_unchecked=True)`. `r6` has no checker, so it comes back as
  `partial` under "take a look at these".
- Proposed: remember the `not_possible` verdict on the requirement (or read its last
  checked receipt) so the remake reports it as "couldn't", not as something to look at.
  Whether a refused ask stays in the brief at all is a product decision.

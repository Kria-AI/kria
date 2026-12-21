# Row-lock order (deadlock prevention)

## Why this exists

On 2026-09-07 production returned 500s on `POST /creation-threads/{id}/media`:

```
asyncpg.exceptions.DeadlockDetectedError: deadlock detected
DETAIL:  Process 18773 waits for ShareLock on transaction 44786; blocked by process 18871.
Process 18871 waits for ShareLock on transaction 44785; blocked by process 18773.
```

Two request paths took the same two row locks in opposite order:

| Path | Order |
| --- | --- |
| `_reject_input_mutation_while_rendering` (media attach guard) | `PlanItem` → `Job` |
| `_prepare_partial_variant_retry` (retry-partial) | `Job` → `PlanItem` |

Concurrent requests each held one row and waited for the other. PostgreSQL
detected the cycle and aborted one transaction. Both sites date to `1f102edd`
(v0.59.4.0, #956) — pre-existing, not from the speech-cleanup work.

The deeper cause was that the codebase carried **two contradictory documented
orders**: `app/tasks/kria_runtime.py` declared "Global mutation order: Plan ->
PlanItem -> Job -> Session -> ...", while `app/routes/creator_agent.py`
declared "the route-wide lock order: CreatorAgentSession -> Job".

## The canonical order

One order now governs every `SELECT ... FOR UPDATE` on the creation graph. It
lives in `app/db_locks.py` as `CANONICAL_LOCK_ORDER`:

```
account lock → User → media lock
     → Persona → ContentPlan → PlanItem → PlanItemAsset → Job
     → GeneratedMediaOperation
     → CreatorAgentSession → CreatorAgentTurn → CreatorEditDraft
     → CreatorAgentApproval → CreatorAgentExecution → CreationThread
```

It follows ownership: parents before children, with the `CreationThread`
projection last because it is derived state that trails the rows it points at.
This is the Kria runtime's order, extended at the front with the ownership rows
and with `PlanItemAsset` between `PlanItem` and `Job`.

The two advisory locks (KRI-1865):

- **account lock**: `account_lifecycle_lock_key(user_id)` (`acquire_auth_locks`),
  taken by account deletion and identity linking.
- **media lock**: `project_media_reference_lock_key(user_id)`
  (`lock_project_media_owner`, `lock_library_owner`). The database takes it too:
  the migration-0103 trigger takes it on every INSERT, UPDATE or DELETE of
  `jobs`, `job_clips`, `plan_items`, `plan_item_assets`, `content_plans`,
  `personas` and `tiktok_publications`. So every path that writes a post row
  takes the media lock, at the write.

## Lock the creator first

A path that writes a creator's post rows **and** locks or writes her `users`
row (edit learning, `onboarding_status`, account deletion) calls
`lock_creator(db, user_id)` (`lock_creator_sync` in Celery tasks) as its first
statement:

```python
from app.db_locks import lock_creator

await lock_creator(db, user.id)  # before any post row and before the media lock
```

It takes `SELECT users.id ... FOR NO KEY UPDATE` (`CREATOR_LOCK`). That mode
serializes every writer of the creator and still lets foreign-key checks
through: 57 tables name `users.id`, and an INSERT into any of them takes
`FOR KEY SHARE` on the creator, which a plain `FOR UPDATE` would block. A later
`FOR UPDATE` of the same row in the transaction (the learning services) is an
upgrade of a lock the transaction already holds.

Why first: the trigger means "media lock, then post rows, then the creator"
(the old account deletion, the photo-story routes) and "the creator, then post
rows, then the media lock" (a chat message, and every route below) form a
cycle. Postgres ends one side after a second and the creator sees a 409.
After a `commit()` or `rollback()` the order starts again, so a route that
opens a second transaction takes the creator lock again
(`_complete_device_export`).

Never hold a row lock across a bucket upload. Generated picture and narration
storage (`retry_generated_storage`) uploads with no lock, commits, then records
the bytes in one short transaction (her row, media lock, post, operation) and
re-checks the operation; bytes nothing names are deleted.

Routes that lock the creator first (KRI-1865): `DELETE /plan-items/{id}`,
editor Save (`_editor_commit_item`), `DELETE /creation-threads/{id}`,
`POST /personas/reset`, `PATCH /personas/{id}`, phone export completion
(`_complete_device_export`, both transactions), account deletion (the user
before the media lock), and the photo-story generate, delete and restore
routes, and every transaction of the plan tasks in
`tasks/content_plan_build.py` (`_lock_owned_plan_persona` takes her row and
her media lock before the plan). `message_thread` and `CreatorDirectionService` already took the
creator first, with `FOR UPDATE`.

Tests: `tests/routes/test_creator_lock_order_postgres.py` runs each pair of
these requests at the same time on real Postgres, in both orders.

Rules:

- Acquire strictly in this order **within one transaction**.
- Re-locking a row the transaction already holds is a no-op — always allowed.
- Locking a subset is fine; skipping ranks never inverts the order.
- `commit()` / `rollback()` releases everything, so ordering restarts after one.

## How to take several locks

Use the helper rather than hand-ordering `db.get(...)` calls — it sorts
internally, so the call site cannot be typed wrong:

```python
from app.db_locks import acquire_locked_rows

locked = await acquire_locked_rows(
    db, {PlanItem: item_id, Job: job_id}   # any argument order is fine
)
item, job = locked[PlanItem], locked[Job]
```

`acquire_locked_rows_sync` is the Celery/synchronous-session equivalent.

## The guard

`tests/routes/test_lock_order.py` walks the AST of every module under `app/`
and reconstructs each function's lock sequence, following calls into
module-local helpers (the production inversion spanned two functions) and
splitting at `commit()`/`rollback()` boundaries. It understands
`acquire_locked_rows` calls, so wrapping a site in the helper does not hide it.

Two tests:

- `test_row_locks_follow_the_canonical_order` — fails on any inversion.
- `test_known_inversions_are_all_real` — fails when a `KNOWN_INVERSIONS` entry
  no longer inverts, so the debt list cannot outlive the debt.

`KNOWN_INVERSIONS` is a closed debt list of pre-existing sites, each with a
rationale. Adding to it should be a deliberate, reviewed decision.

The static guard also counts the creator locks (KRI-1865): `lock_creator(_sync)`,
`db.get(type(user), ...)`, `CreatorDirectionService._user(lock=True)` and the
services that lock her row (taste `lock_owner`, the learning services). It does
not follow calls across modules or see implicit writes, so a second guard runs
at test time.

## The runtime recorder (KRI-1865)

`tests/_lock_order_recorder.py`, loaded from `tests/conftest.py`, watches every
statement a Postgres-backed test runs. App code that locks or writes `users`
after a post-level row (`plan_items`, `content_plans`, `jobs`,
`creation_threads`, `generated_media_operations`, `personas`) in the same
transaction, without having locked her row first, fails the test and names the
app entry point. It sees what the static guard cannot: an implicit
`UPDATE users` at commit, locks taken in other modules, async routes.
`KNOWN_LATE_CREATOR` is its debt list, each entry with a reason.
`LOCK_ORDER_RECORDER=report` prints findings instead of failing. A survey of
~3,000 Postgres tests and the full CI suite found two entries, both outside
production request paths. A test's own setup rows never open the window: only
a post lock taken by app code does.

## Remaining known inversions

Each needs its own restructuring; none is on the media-attach path.

| Site | Inversion | Why it wasn't fixed here |
| --- | --- | --- |
| `routes/creation_threads.py::delete_thread` | `CreationThread` first | The delete cascade is discovered *through* the thread row (`content_plan_id`, `active_plan_item_id`). Fixing it means re-reading the thread unlocked, locking children canonically, then re-verifying under the thread lock — a restructure of a destructive path. |
| `routes/creator_agent.py::_resolve_creator_overlay_asset` | `PlanItemAsset` after `Job` | Asset identities are only known after the agent's commands are parsed, which happens under the `Job` lock. |
| `tasks/generative_build.py::_lock_owned_entry_job` | `Job` before `ContentPlan`/`PlanItem` | The render orchestrator's ownership fence; 7 entrypoints depend on it. |
| `tasks/edit_proposal_build.py::_bind_creator_job_after_auto_design` | `CreationThread` before the plan/item/job graph | — |
| `routes/me.py::_provision_editor_plan` | `ContentPlan` before `Persona` | The `Persona` lock is on a conditional provisioning branch; hoisting it adds a lock to the early-return path. |
| `services/speech_cleanup_preflight.py::prepare_snapshot_mismatch_reanalysis` | `ContentPlan` before `Persona` | — |
| `routes/creator_workspace.py::decide_relevance_proposal` | `Job` before `PlanItem` | — |

## Paths that still lock the creator late (KRI-1865 follow-ups)

The static guard cannot see these (implicit `users` writes, cross-module calls,
advisory locks). Each is planned separately:

| Path | Order today | Plan |
| --- | --- | --- |
| `routes/creator_agent.py::_execute_creator_craft` | job edit → `stage_prepared_style_edit` (`users FOR UPDATE`) | Not yet planned; learning accounts only |
| `tasks/kria_runtime.py` (`stage_prepared_style_edit_sync`) | not traced | Not yet planned |

`PlanItemAsset`'s placement relative to `Job` is genuinely split in the
codebase — measuring both placements app-wide gave 18 violating windows either
way. It sits before `Job` to match the ownership hierarchy.

## When a deadlock still happens

`app/main.py::transient_db_conflict_handler` maps SQLSTATE `40P01`
(deadlock_detected) and `40001` (serialization_failure) to a **409** with
`Retry-After: 1` and `"code": "concurrent_update"`, instead of a 500. The
driver's message is not echoed to the client. Every such response logs
`transient_db_conflict` with the SQLSTATE at warning level — a sustained rate
means an inversion slipped past the static guard.

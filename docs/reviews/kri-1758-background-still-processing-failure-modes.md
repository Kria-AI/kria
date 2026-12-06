# KRI-1758 background still processing at render start: failure modes

Written before the code. The bug: the phone Talking worker (`_run_phone_subtitled_job`) resolves the
approved strategy's `background_media` against the item's `ready` pool rows only
(`_resolve_strategy_background` → `phone_overlay_grounding._load_ready_pool_assets`). A photo or video
the creator picked that is still uploading or being analysed when the render starts is not in that
list, so it becomes a `not_in_ready_pool` lane drop and the video renders without it. A camera pick
that no chat ask names has no receipt, so the creator is told nothing.

The plan manifest lists `uploaded`, `queued`, `analyzing` and `ready` rows
(`creator_sessions.CREATOR_VISIBLE_ASSET_STATES`), so a strategy can name a row that is not ready yet.
The iPhone already holds Create for its own take-length file (KRI-1752, about ten minutes); every other
pick and every other client path reaches the worker unguarded.

Required behaviour: the render waits for the background, and when it cannot wait any longer it says so
plainly. It never renders without the background and says nothing.

## Waiting

| # | How it fails | Required behaviour |
|---|---|---|
| 1 | The fill is `queued` / `analyzing` at render start and is dropped. | The delivery is re-queued (`_PlanningRetry`, a Celery `retry` with a countdown) before any transcription or AI spend. Nothing is persisted as failed in between; the chat keeps saying the video is coming. |
| 2 | Same for a sequence entry (KRI-1162 windows). | Every media id the background names (fill and sequence) is checked; any one still processing holds the render. |
| 3 | The wait holds the worker slot. The worker runs `--concurrency=1` and the background's own analysis queues on that same slot, so an in-process wait would never see it finish. | The wait is a Celery retry with a countdown, never a sleep: the slot is free while the render waits. |
| 4 | A countdown longer than the heartbeat stale window (150 s) makes the status route report `retrying: true`. | Countdowns stay at or under 120 s (the existing planning-retry cap). |
| 5 | The wait never ends (an analysis stuck `queued`). | A fixed schedule (30, 60, 90, 120, 120 s: 7 minutes), counted on the delivery's retry number. |
| 6 | The wait eats the delivery's retry count, so a later storage blip, AI timeout or database error in the same delivery has less automatic-retry budget. | Accepted and bounded: five waits at most, leaving two of the task's seven database autoretries. A storage blip after three waits, or an AI timeout after one, fails visibly with Retry instead of retrying on its own. Documented in the pipeline doc. |
| 7 | A row whose analysis deadline has already passed (`pool_analysis_deadline.is_expired`) is waited for, though it can only become `failed`. | Not waited for. It is treated like a failed row (today's behaviour: dropped with `not_in_ready_pool`); see Out of scope. |
| 8 | The wait re-runs paid work on every retry. | The check runs at the top of `_run_phone_subtitled_job`, before ingest, transcription, speech cleanup and any AI call. A held delivery costs one indexed query. |
| 9 | The wait fires for a background the render would throw away anyway: the phone gate is closed, a hand-written lane request's background wins, the media lanes switch is off, or the fill is a plain colour. | No wait in any of these. The gate check is `speaker_background_supported()`; the lane-request check reads the snapshot's `_phone_subtitled_lanes_v1.background`. |
| 10 | The query matches another item's rows, or the speaker's own clips. | Scoped to the job's `content_plan_item_id` pool, and only ids the background names (same `_names_pool_media` spelling rules as the resolver). |
| 11 | The pool query itself fails. | A database `OperationalError` is re-raised (Celery autoretry, as everywhere in this worker). Any other error logs and goes on exactly as today (no wait); the resolver still records its lane drop. |
| 12 | `_PlanningRetry` raised inside the phone dispatch is caught by its catch-all and classified as a `bug` failure. | The dispatch re-raises `_PlanningRetry` untouched. |

## When it cannot wait any longer

| # | How it fails | Required behaviour |
|---|---|---|
| 13 | After the last wait the video renders without the background and says nothing. | The job fails with its own code, `speaker_background_not_ready`: "Your background photo or video is still being prepared, so your video wasn't made yet. ...". Retryable (a Retry re-runs the same waits). |
| 14 | A direct call (maintenance, `_TASK_RETRIES` is None) cannot retry, and renders without the background. | Same plain failure as 13. |
| 15 | The new sentence shows in English to a Turkish or German creator. | EN/TR in `JOB_FAILURE_COPY` (and the no-retry twin in `JOB_FAILURE_COPY_NO_RETRY`), DE in `kria/copy/de.json`, `tr.json` regenerated. |
| 16 | A card with no Retry button tells the creator to try again. | The no-retry twin leaves out the invitation, like every other code. |

## Unchanged

| # | How it fails | Required behaviour |
|---|---|---|
| 17 | A background that is ready, missing, foreign, or failed changes behaviour. | Untouched: ready renders as before; a missing / foreign / failed / expired row is still a `not_in_ready_pool` drop. |
| 18 | A strategy with no background, or the kill switch off, changes at all. | No query, no event, identical render. |

## Out of scope (follow-ups)

- A background whose processing failed (or timed out) is still left out without a word to a creator
  who picked it in the camera. Its bytes are often fine (`media_status == "ready"`), so the better fix
  is probably to use them; that is a product decision of its own.
- Other pool lanes that read only `ready` rows (ending clip, reaction-beat photos, closing shot, cards)
  have the same gap; each reports its miss on its own receipt for a chat ask.
- Several speaking clips: the render drops the strategy background anyway (`multi_clip_talking`),
  but who speaks is only known after ingest, so the hold cannot tell before it waits. In the rare
  case that background is still processing after all five waits, the job fails plainly instead of
  rendering without it. Accepted: moving the check after ingest would redo transcription on every
  wait.
- A row stuck in `uploaded`, `preparing` or `promoting` has no analysis deadline, so it is waited
  for until the maintenance sweep redispatches or clears it; a render in that gap ends in the plain
  failure. With worker concurrency 1, a re-queued delivery can also sit behind the background's own
  analysis past the 150 s heartbeat window (the same exposure as every planning retry).

# Phone stage events (KRI-1810)

When a creator taps Send and nothing reaches the server, the server has no record of it. The
same holds when a reply arrives but the chat shows nothing, when she retries or reconnects, and
when saving to Photos fails. Phone stage events close that gap: the iPhone app keeps a small
on-disk queue of codes and flushes it to `POST /me/client-stage-events`.

Codes only. There is no free-text field: no prompt text, file names, media, screenshots or URLs.
The schema is the promise (`app/schemas/client_stage_events.py`), and
`tests/schemas/test_client_stage_event_schema.py` fails on any field that could hold free text.

## Switch and rollout

| Setting | Default | Effect |
|---|---|---|
| `CLIENT_STAGE_EVENTS_ENABLED` | `false` | On: the route accepts batches and `GET /creation-threads/capabilities` offers `client_stage_events: true` to the iPhone app. Off: the route answers 404 and the capability is false, so the app sends nothing. |
| `CLIENT_STAGE_EVENT_RETENTION_DAYS` | `30` | Rows received longer ago are deleted daily (`tasks.prune_client_stage_events`, 04:40 UTC, `light`). |

Server first (switch off), then an iPhone build that reads the capability. Old builds send
nothing; their creators read as `client_evidence = unknown`, never as "fine". Rollback is the
switch: no new build. No protocol bump.

## The route

`POST /me/client-stage-events`, iPhone app only (a web-proxy call gets 403).

* Body: `{"events": [...]}`, 1 to 20 events, at most 16 KB (20 events with every field set are about 9 KB). More is 422 / 413.
* One event outside the vocabulary (unknown field, unknown code, a code from another stage, a
  phone time without a zone) refuses the whole batch with 422. The phone drops that batch and
  does not retry it.
* 204 on success, also when events were dropped: an event naming a chat or video the caller
  does not own, or one deleted (even while the batch was being stored), is dropped silently, so
  ids stay unguessable.
* A batch sent twice stores each event once: unique `(owner_id, event_id)`.
* 60 requests a minute per account (keyed by account, not by IP: creators behind one carrier
  address share an IP).

### Fields

| Field | Shape |
|---|---|
| `event_id` | UUID, minted per event on the phone; the dedupe key |
| `attempt_id` | UUID text in the phone's spelling: the chat's `client_event_id` for chat stages (joins `creator_agent_turns` on `(thread_id, attempt_id)`), a new id per save tap or Reconnect |
| `stage`, `code` | closed lists below |
| `thread_id`, `job_id` | optional UUIDs; must belong to the caller |
| `client_build`, `client_version` | `CFBundleVersion`, `CFBundleShortVersionString` (digits and dots) |
| `occurred_at` | the phone's clock, with a zone. Stored as sent; the server stores `received_at` beside it. Never subtract one from the other. |
| `elapsed_ms` | since the attempt's first event, on the phone's monotonic clock: use this for durations |
| `seq` | order within an attempt |
| `http_status` | optional, 100 to 599 |

## Vocabulary

`submit`: `tapped`, `ignored_busy`, `ignored_receipt_pending`, `held_for_footage`,
`blocked_footage_failed`, `not_sent_local`, `refused_conflict`, `refused_4xx`,
`refused_session`, `refused_update_required`, `unconfirmed_transport`, `accepted`

`progress`: `displayed`, `accepted_refresh_failed`, `refresh_failed_connection`,
`refresh_failed_server`, `refresh_failed_other`, `transcript_blank` (reserved: the
transcript-blank detector ships second, with its own design note)

`recovery`: `retry_tapped`, `retry_resolved`, `reconnect_tapped`, `reconnect_ok`,
`reconnect_failed`, `relaunch_restored_unconfirmed`, `relaunch_returned_to_draft`,
`user_edited_blocked`

`save`: `tapped`, `saved`, `permission_denied`, `photos_error`, `export_failed`,
`download_failed`, `expired_background`, `user_cancelled`, `stale_version`

The submit codes share KRI-1841's send-block terms (`ChatSendBlockTerms`): `thinking`,
`sending` and `acting` are `ignored_busy`; a stored outgoing message (`receiptPhase`) is
`ignored_receipt_pending`; footage still on the way is `held_for_footage`.

A new code needs a server change first (this list, the schema, this page), then the build that
sends it. A code the server does not know refuses the batch.

## The four cases

| Case | Evidence |
|---|---|
| Failed send | submit `tapped`, then `not_sent_local` / `refused_*` / `unconfirmed_transport`, and no turn on the server for that `attempt_id` |
| Accepted, display problem | a turn exists for the `attempt_id`, and progress `accepted_refresh_failed` / `refresh_failed_*` / `transcript_blank`, no `displayed` |
| Creator cancelled | save `user_cancelled`, or recovery `user_edited_blocked` |
| Save failure | save `tapped`, then `permission_denied` / `photos_error` / `export_failed` / `download_failed` / `expired_background` |
| Older build | no events at all: `client_evidence = unknown` |

## Retention and erasure

* Daily sweep: rows whose `received_at` is older than the retention window. The phone's clock
  plays no part.
* Account erasure, chat deletion and video deletion take the rows with them (foreign keys
  cascade).

## Failure list

Written before the code; each line names its guard.

| # | Failure | Handling | Guard |
|---|---|---|---|
| FM1 | A batch delivered twice, or one event twice in a batch | unique `(owner_id, event_id)`, `ON CONFLICT DO NOTHING` | `test_a_batch_sent_twice_stores_each_event_once` |
| FM2 | Events for a chat deleted before the batch arrives | not returned by the ownership read, dropped | `test_events_for_a_deleted_or_unknown_chat_are_dropped` |
| FM2b | The chat is deleted while the batch is being stored | the ownership read takes `FOR KEY SHARE` (User, Job, CreationThread order), waits for the deletion and then drops the event; never a foreign-key 500 | `test_a_chat_deleted_while_its_batch_is_stored_does_not_come_back` |
| FM3 | Phone offline for days | phone queue capped at 200 events / 64 KB, oldest dropped (iPhone lane) | `ClientStageEventQueueTests` (iPhone PR) |
| FM4 | Server refuses a batch (an unknown code after an app update) | 422 for the whole batch; the phone drops it | `test_one_event_outside_the_vocabulary_refuses_the_whole_batch` |
| FM5 | Sign-out with a full queue | queue cleared (iPhone lane) | `ClientStageEventQueueTests` (iPhone PR) |
| FM6 | Switch off | route 404, capability false, phone sends nothing | `test_the_switch_off_hides_the_route_and_the_capability` |
| FM7 | App killed before the event is written | not covered; crash and hang reports are KRI-1849 (MetricKit) | none: reads as `unknown` |
| FM8 | Wrong phone clock | `received_at` stored beside `occurred_at`; the sweep uses `received_at` | `test_the_daily_sweep_removes_rows_received_more_than_thirty_days_ago` |
| FM9 | Another creator's chat or video named in an event | dropped, 204 | `test_events_for_another_creators_chat_or_video_are_dropped` |
| FM10 | Another creator reuses an event id | dedupe is per owner: both kept | `test_another_creators_same_event_id_is_kept_as_their_own` |
| FM11 | Free text added to the schema later | schema test fails | `test_the_event_schema_has_no_free_text` |
| FM12 | The web app writes phone events | 403 | `test_the_web_app_cannot_write_phone_events` |
| FM13 | One account floods the route | 60 a minute per account, others unaffected | `test_the_rate_limit_counts_each_creator_on_their_own` |
| FM14 | Rows kept forever, or kept after erasure | daily sweep; cascades | `test_events_leave_with_their_chat_their_video_and_their_account` |
| FM15 | The sweep lands on the stopped render worker, or never ends | `MAINTENANCE_TASK_NAMES`; soft 240 s, hard 300 s | `tests/tasks/test_client_stage_event_sweep.py` |
| FM16 | A valid batch is refused as too large | 20 worst-case events, pretty-printed, fit 16 KB | `test_the_largest_valid_batch_fits_the_body_cap` |

## Reading the rows

Production is read-only for agents. The rows are in `client_stage_events`; join a chat attempt
to its turn with `creator_agent_turns.thread_id = client_stage_events.thread_id AND
creator_agent_turns.client_event_id = client_stage_events.attempt_id`. Incident grouping is
KRI-1809; the signup list is KRI-1807.

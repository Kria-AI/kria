# Stalled scheduler (Celery Beat) and waiting phone exports: recover without a deploy

Use this when `GET /health/beat` is stale, or when uploaded iPhone exports and
other background recoveries stop finishing. Twice in November 2026 (KRI-1650)
Beat went silent while the `light` machine stayed `started`, and it only came back
because an unrelated deploy restarted the machine. This page is the manual
recovery for that case. Rehearsed locally for KRI-1801; evidence is in
[`kri-1801-recovery-proof.md`](../reviews/kri-1801-recovery-proof.md).

## What waits while Beat is silent

`light` runs the worker with Beat embedded (`fly.toml`: `celery ... -Q
maintenance,agent-control -B`). The heartbeat behind `/health/beat` is written
whenever a Beat-scheduled task succeeds there (`app/services/beat_heartbeat.py`,
`_record_beat_heartbeat` in `app/worker.py`). When Beat stops, these recoveries
stop too (schedule in `app/worker.py`):

| Beat task | What a creator sees while it is stopped |
| --- | --- |
| `tasks.finalize_uploaded_device_exports` (2 min, KRI-1693) | A phone that uploaded its export and was then locked or left Kria stays on "Syncing…" until the creator reopens Kria. |
| `tasks.reconcile_kria_turns` (1 min) | A chat turn or an approved edit whose first publish was lost, or whose lease lapsed, is not republished. |
| `tasks.reconcile_creator_preparations` (1 min) | A planning attempt that lost its publish is not restarted. |
| `tasks.sweep_stale_jobs` (5 min) | Orphaned jobs and stuck variants are not reaped (`RECONCILE_STUCK_VARIANTS_ENABLED`). |
| `tasks.reap_stale_device_renders` (10 min) | A device render with no phone contact for 24 h is not moved to "needs attention". |
| `tasks.manage_render_worker_lifecycle` (2 min) | Only with `RENDER_AUTOSTOP_ENABLED`: a stopped render worker is not started when its wake call was missed. |

The first dispatch of a render or chat turn does not need Beat: routes publish
straight to the broker. Beat is the backstop for every lost publish and every
phone that went quiet.

## 1. Confirm the lane is stale

```bash
curl -s -w ' HTTP %{http_code}\n' https://nova-video.fly.dev/health/beat
```

`503 {"status":"stale","age_seconds":N}` means no Beat task has succeeded for
`BEAT_HEARTBEAT_STALE_AFTER_MIN` (10) minutes. `age_seconds: null` means the
heartbeat key is missing or Redis is unreachable. `.github/workflows/beat-health.yml`
and the hourly routine (agents/DECISIONS.md, 2026-11-20) report the same signal.

## 2. Find out which case it is

```bash
fly machine list -a nova-video
```

Read the `light` row.

- **`stopped`:** start that one machine:
  `fly machine start <light-machine-id> -a nova-video`. The hourly routine does
  this once by itself. If it stops again, it is crash-looping: read
  agents/DECISIONS.md (2026-08-04) before starting it again.
- **`started` (the KRI-1650 case):** the machine is up but Beat is silent inside
  it. Nothing restarts it automatically: the routine may only start a stopped
  machine. Go to step 3.

## 3. Capture the cause, then restart `light` once

These reads change nothing. They are the evidence KRI-1650 still needs, so save
their output (no tokens, URLs or user data) on that issue before restarting:

```bash
fly logs -a nova-video --machine <light-machine-id> --no-tail
fly ssh console -a nova-video --machine <light-machine-id> -C 'ps -eo pid,ppid,stat,etime,rss,args'
fly ssh console -a nova-video -g light -C 'celery -A app.worker inspect active --timeout=10'
```

In `ps`, the worker parent and two pool children are always there. The Beat child
is the remaining `celery` process. Check whether it is missing, stopped (`T`) or
alive but idle.

Then restart the machine once:

```bash
fly machine restart <light-machine-id> -a nova-video
```

This does what every deploy already does to `light`. Chat turns running on it at
that moment are cut off; their leases lapse and `tasks.reconcile_kria_turns`
republishes them once Beat runs again. Do not scale `light` above one machine:
two Beat schedulers would run every task twice (`fly.toml`).

## 4. Check that it recovered

1. `/health/beat` returns `200` within about a minute of the restart.
2. Uploaded phone exports finish within about two finalizer ticks (2–4 min). For
   a specific job, read its device record:
   `python scripts/admin.py --prod GET jobs/<job-id>/export-verification`. Each
   variant's `phase` should be `published` and `published_attempt` should be set.
   (`jobs/<job-id>/debug` hides the device record.) The creator should get one
   "video ready" message, never two.
3. A job whose phone never uploaded stays `syncing`. The phone resumes it the next
   time the creator opens the project. Only if the creator cannot, re-pin the
   **same** approved recipe:
   `python scripts/admin.py --prod POST 'jobs/<job-id>/device-render/retry?variant_id=<variant>'`
   (it asks y/N). Never make a new job for a stalled one: that is how a creator
   gets two videos.

## 5. If it comes back

Add the saved logs and UTC times to KRI-1650 and keep it open. The cause is still
unknown, and so is the owner's decision on whether the routine may restart a
`started` machine. Do not change the routine's permissions from here.

## Rehearse it

`bash scripts/dev/rehearse-beat-stall.sh` runs the whole sequence on this machine
only. It uses a private `_test` database, Redis database 9 and local file storage,
and never contacts Fly. It:

- starts the API, a render worker and a `light` worker with the `fly.toml` command;
- proves a quiet-phone export is finished by the server;
- freezes the Beat child while the worker stays up, until `/health/beat` turns
  stale and a second export waits;
- restarts `light` and checks that the waiting export publishes exactly once.

It prints a timeline and writes `report.json` under `.dev/beat-stall-rehearsal/`.

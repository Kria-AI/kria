# Stalled scheduler (Celery Beat) and waiting phone exports: recover without a deploy

Use this when `GET /health/beat` is stale, or when uploaded iPhone exports and
other background recoveries stop finishing. Twice in November 2026 (KRI-1650)
Beat went silent while the `light` machine stayed `started`, and it only came back
because an unrelated deploy restarted the machine. Since KRI-1650 a watchdog in
the `light` worker restarts the machine by itself when Beat dies or goes silent
(see [The watchdog](#the-watchdog)). This page is for when it did not, or could
not: the watchdog is switched off, or Beat still sends but the workers stopped
finishing. Rehearsed locally for KRI-1801 and KRI-1650; evidence is in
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
and the hourly routine (agents/DECISIONS.md, 2026-11-20) report the same signal;
both read only the status code and `age_seconds`.

The body also says which side stopped (KRI-1650):

| Field | Meaning |
| --- | --- |
| `success_age_seconds` | Same as `age_seconds`: since a Beat task last **finished** on `light`. |
| `publish_age_seconds` | Since Beat itself last **sent** a Beat task (`beat:last_publish_at`, written at most every 15 s). `null`: never written, or Redis unreachable. |
| `stalled_side` | `"beat"`: Beat stopped sending (dead or hung child). The watchdog restarts `light` for this one. `"workers"`: Beat still sends, nothing finishes (both pool slots stuck, or every Beat task failing). The watchdog does **not** act on this one. `"unknown"`: no publish reading. `null` when healthy. |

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
  it, or the workers are stuck. The routine may only start a stopped machine.
  - `stalled_side: "beat"` with the watchdog on: it should already have restarted
    the machine (about 5 minutes after the last send, plus the shutdown). Look for
    its line: `fly logs -a nova-video --machine <light-machine-id> --no-tail | grep
    beat_watchdog`. No `beat_watchdog_started` line after the last start means it
    is off (`BEAT_WATCHDOG_ENABLED=false`) or did not start: go to step 3.
  - `stalled_side: "workers"`, or the watchdog is off: go to step 3.

## 3. Capture the cause, then restart `light` once

These reads change nothing. They are the evidence for the cause, so save their
output (no tokens, URLs or user data) on the issue before restarting. When the
watchdog fired, its `beat_watchdog_tripped` line already holds the same evidence:
the reason, both ages, free memory and every process under the worker (pid,
state, RSS, elapsed). Save that line too.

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

Add the saved logs, the `beat_watchdog_tripped` lines and UTC times to a new issue
linked to KRI-1650. The November cause is unknown (Fly kept no logs or metrics
that far back). Whether the hourly routine may restart a `started` machine is still
the owner's decision; do not change its permissions from here.

## The watchdog

`app/services/beat_watchdog.py`, started from `worker_ready` only in a worker that
consumes `maintenance` with Beat embedded (`-B`): `light`, never the render worker.
Every 30 s it checks two things:

- the Beat child process is alive (the worker parent holds it as
  `WorkController.beat`);
- `beat:last_publish_at` moved in the last 5 minutes. Beat's shortest schedule is
  30 s, so that is ten missed sends. A frozen (SIGSTOP) or socket-hung Beat child
  is alive but stops moving it.

When either fails it logs one `beat_watchdog_tripped` line, sets the worker's exit
code to **70** and sends SIGQUIT to its own process. That is the deploy-stop path
(soft shutdown: tasks in flight get up to 240 s, late-acked messages are
restored), and Fly's `on-failure` restart policy (live machine config, max 10
retries) restarts the machine because the exit code is not 0. Celery's own
SIGQUIT path exits 0, which Fly would not restart. If the clean shutdown has not
finished 300 s later, a backstop exits 70 immediately.

It never exits:

- in the first 3 minutes after start (logs `beat_watchdog_grace` instead), so a
  machine that cannot start Beat does not loop faster than that;
- while Redis is unreadable and the Beat child is alive (`beat_watchdog_unknown`);
- on a stuck pool with Beat still sending (`stalled_side: "workers"`), because
  killing a busy worker cuts running chat turns;
- once the worker is already shutting down (a deploy stop stops Beat first): a
  second SIGQUIT would turn the soft shutdown into a cold one and cancel the
  tasks it is waiting for.

A stamp left by the previous machine counts from the new start, so a restart is
judged on its own Beat.

**Kill switch:** `fly secrets set BEAT_WATCHDOG_ENABLED=false -a nova-video`, then
restart `light`. Off, no watchdog thread starts and steps 1–4 above are the only
recovery.

**If Fly stopped retrying:** after 10 failed restarts in a row Fly leaves the
machine `stopped`. The hourly routine starts a stopped `light` once; step 2 covers
the rest.

## Rehearse it

`bash scripts/dev/rehearse-beat-stall.sh` runs the whole sequence on this machine
only. It uses a private `_test` database, Redis database 9 and local file storage,
and never contacts Fly. It:

- starts the API, a render worker and a `light` worker with the `fly.toml` command;
- proves a quiet-phone export is finished by the server;
- freezes the Beat child while a second export waits, and checks that the `light`
  worker exits by itself with code 70 and logs `beat_watchdog_tripped`;
- starts `light` again (what Fly does) and checks that the waiting export
  publishes exactly once;
- kills the new Beat child with `kill -9` and checks the same exit once the
  3-minute grace is over.

With `BEAT_WATCHDOG_ENABLED=false` it rehearses the manual path instead: the
worker stays up until `/health/beat` turns stale with `stalled_side: "beat"`, then
it restarts `light` by hand.

It prints a timeline and writes `report.json` under `.dev/beat-stall-rehearsal/`.

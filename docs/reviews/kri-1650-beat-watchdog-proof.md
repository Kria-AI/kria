# KRI-1650: the light worker restarts itself when Beat stops (local proof)

Command: `bash scripts/dev/rehearse-beat-stall.sh` (watchdog on, the production default).
Run on 2026-12-19, 10:54–11:08 UTC, macOS, Celery 5.6.3, at commit `b8d5df5d7`
plus the rehearsal script as committed. Local Postgres `_test` database and local
Redis only; never contacts Fly. Result: **12 of 12 checks passed**, exit 0.

The `light` worker is started with the fly.toml command
(`celery -A app.worker worker --loglevel=info --concurrency=2 -Q maintenance,agent-control -B`),
next to the API and a render worker. "Restart" below is the script starting the same
command again after the process exits, which is what Fly's `on-failure` policy does.

## Timeline (UTC)

| Time | What happened | Check |
|---|---|---|
| 10:54:59 | `/health/beat` 200, `publish_age_seconds` 2.1, `stalled_side` null | beat_healthy_at_start PASS |
| 10:56:43 | An uploaded-but-unconfirmed phone export is published by the server sweep after 87 s | clean_export_published_by_server PASS |
| 10:56:43 | **SIGSTOP** of the Beat child (pid 17208); worker parent 16935 keeps running | |
| 10:56:49 | A second such export is seeded | |
| 11:01:28 | Watchdog trips: `reason "beat_publish_stale"`, `publish_age_s` 301.0, `success_age_s` 300.8, Beat child in state `T` (stopped) | watchdog_logged_evidence_for_SIGSTOP PASS |
| 11:01:37 | The worker parent exits **by itself, code 70** | light_worker_exited_by_itself_after_SIGSTOP PASS |
| 11:01:41 | The second export is still `syncing` (nothing published while Beat was frozen) | export_waits_while_beat_is_stalled PASS |
| 11:02:20 | After the restart, the new Beat has sent a task (`publish_age_seconds` 1.1, younger than the restart) after 38 s | beat_sending_again_after_restart PASS |
| 11:04:00 | The waiting export is published 93 s after the restart | waiting_export_published_after_restart PASS |
| 11:04:01 | **kill -9** of the new Beat child (pid 37068), 2 min 19 s after the restart | |
| 11:04:49 | Watchdog trips on the first check after its 3-minute start grace: `reason "beat_process_dead"`, `beat_exitcode -9`, `uptime_s 180` | watchdog_logged_evidence_for_kill_-9 PASS |
| 11:04:56 | The worker parent exits by itself, code 70 | light_worker_exited_by_itself_after_kill_-9 PASS |
| 11:05:34 | After the second restart, Beat sends again after 38 s | beat_sending_again_after_second_restart PASS |
| 11:07:59 | After one more finalizer tick, each export has exactly one published attempt (the upload), one "video ready" message, one attached upload and one server finalize | clean_published_exactly_once PASS, stalled_published_exactly_once PASS |

## The evidence line

Each trip writes one line before exiting. The SIGSTOP one, shortened:

```
[beat-watchdog] {"event": "beat_watchdog_tripped", "reason": "beat_publish_stale",
 "exit_code": 70, "uptime_s": 420, "publish_age_s": 301.0, "success_age_s": 300.8,
 "beat_pid": 17208, "beat_exitcode": null,
 "processes": [{"pid": 16935, "ppid": 14806, "state": "S", ...},
               {"pid": 17208, "ppid": 16935, "state": "T", ...}, ...],
 "mem_available_kb": null, "mem_total_kb": null}
```

On macOS the process list comes from `ps` (it includes the `ps` call itself) and the
memory fields are null; on Fly (Linux) both come from `/proc`.

## What this does not prove

- That Fly restarts the machine on exit code 70. The live `light` machine config has
  `restart.policy = "on-failure"`, `max_retries = 10`; proving it on production is T8,
  which needs the owner's OK.
- Why production Beat stopped on 2026-11-23 and 2026-11-26: the logs and metrics for
  those dates are gone (T1). The next trip's evidence line is what will name it.

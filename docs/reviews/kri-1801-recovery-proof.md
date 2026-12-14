# KRI-1801: a failed generation can finish without losing the project

Issue: [KRI-1801](https://linear.app/kria/issue/KRI-1801). Related: KRI-1693 (first
iPhone exports stop before upload confirmation, fixed by #2704), KRI-1650 (Beat
stopped ticking on a `started` `light` machine), KRI-1800 (list of waiting
creators' failed attempts). This record holds the evidence. Hold anything still
`pending` until its row passes.

## Acceptance (from the issue)

For **Montage** and **Talk to Camera** separately, on a physical iPhone with the
external TestFlight build:

1. Check the original failure first.
2. Run once clean.
3. Run once with interruptions: upload interrupted, phone locked during the export,
   Kria reopened, retry, then Save to Photos.
4. The saved file plays with the intended picture and audio.
5. The project is preserved, there is exactly one usable result, and nothing is
   submitted twice.

Separately, check the scheduler outage (KRI-1650) together with the export
recovery path (KRI-1693). Stalled jobs must be detected, and someone must be able
to recover them without waiting for a deploy. Outages are exercised in a test
environment only.

What would still be wrong:

- a second video or "video ready" message for one approval;
- a new approval asked for the same edit;
- a saved file with no sound or the wrong picture;
- an export that only finishes because a deploy happened.

## Part A — server and automated checks (2026-12-14, tested at `302a9fd5a` + this branch)

### Automated recovery tests

| Suite | Result | Command |
| --- | --- | --- |
| Device lifecycle, reaper, server finalizer, render retry, device routes, Beat heartbeat and health route (8 files) | 231 passed | `bash scripts/check-api.sh test tests/tasks/test_device_render_reaper.py tests/integration/test_device_export_server_finalize_postgres.py tests/kria/test_device_render_lifecycle_postgres.py tests/kria/test_render_retry_postgres.py tests/routes/test_device_render.py tests/test_health_beat_route.py tests/test_beat_heartbeat_signal.py tests/services/test_beat_heartbeat.py -q` (scratch DB from `scripts/dev/test-db.sh`) |
| `DeviceRenderCoordinatorTests` (KriaMediaEngine: park, resume, retry sync without re-encode, relaunch) | 40 passed | `swift test --arch arm64 --filter DeviceRenderCoordinatorTests` in `src/apps/ios/Packages/KriaMediaEngine` |
| `DeviceRenderSessionTests` + `DeviceRenderExecutionTests` (app: relaunch after kill mid-export and mid-sync, parked render resumes on foreground, one authorized retry) | 54 passed, simulator iPhone Air, iOS 26.5, `-testLanguage en` | `xcodebuild … -only-testing:KriaTests/DeviceRenderSessionTests -only-testing:KriaTests/DeviceRenderExecutionTests test` |

The simulator was set to Turkish on the first app run. Five wording tests then
failed with 12 assertions, because they compare English copy (for example
"Senkronlanıyor…" vs "Syncing…"). In English all 54 passed. No behaviour test
failed.

The nightly CI unit leg (run 49232178282, `fa3dc96d8` = TestFlight build 2227) ran
470 iPhone tests green. Those did not include the two app suites above, which is
why they were run locally.

### Scheduler outage rehearsal (test environment only)

Two runs on this Mac used local Postgres (`_test` database), Redis database 9 and
local file storage, with no Fly and no production data:

- a hand-driven first run;
- `scripts/dev/rehearse-beat-stall.sh`, the repeatable version (runbook:
  [`stalled-scheduler-recovery.md`](../runbooks/stalled-scheduler-recovery.md)).

The `light` worker used the `fly.toml` command (`-Q maintenance,agent-control -B`).
The seeded case is the KRI-1693 tests' own: the phone uploaded its export, then
went quiet before `complete`.

Times are UTC, 2026-12-14. The stale threshold was the production value, 10 min.

| Step | Hand-driven run | Script run (`61d4a57c3`, `report.json` 9/9 checks passed) |
| --- | --- | --- |
| Clean: quiet-phone export finished by the server sweep | 20:01:57 seeded → `published` 20:02:30, once | seeded 20:21:00 → `published` after 92 s, once |
| Beat child frozen (SIGSTOP); `light` worker parent still running | 20:03:02 | 20:22:37 |
| Second quiet-phone export seeded during the stall | 20:03:06; stayed `syncing` at every poll | 20:22:41; stayed `syncing` at every poll |
| `/health/beat` first reported 503 `stale` | 20:14:00 (heartbeat age 654 s) | 20:32:55 (age 628 s) |
| `light` worker killed and started again (= `fly machine restart`) | 20:15:18 | 20:33:35 |
| `/health/beat` 200 again | after 36 s | after 37 s |
| Waiting export `published` | after 133 s (first finalizer tick after Beat restarts) | after 96 s |
| One more finalizer tick (2 min later) | both exports: 1 "video ready" activity, 1 attached upload, 1 server claim, `published_attempt` = the uploaded attempt | same, for both exports |

The script was run again after the self-review fixes, at `61c5464af` (the final
script): all 9 checks passed. Clean export published after 84 s; Beat frozen at
20:41:13; `/health/beat` 503 at 20:51:23 (age 613 s) with the export still
`syncing`; after the 20:52:03 restart, health was 200 in 36 s and the export
published in 91 s, exactly once.

The script's output stays local (`.dev/` is ignored): run
`bash scripts/dev/rehearse-beat-stall.sh` to reproduce it. It exits non-zero if
any check fails.

### What Part A shows and does not show

- **Detected:** yes. `/health/beat` turned 503 `stale` while the `light` worker
  process kept running. That is the KRI-1650 shape: Fly would still say `started`.
- **Stalled work waits:** an uploaded-but-unconfirmed export stayed `syncing` for
  the whole stall. The server sweep that finishes it runs only on Beat.
- **Recovered without a deploy:** restarting `light` alone brought Beat back. The
  waiting export then published once, with one "video ready" activity and one
  attached upload.
- **Not automatic in production:** nothing restarts a `started` `light` machine
  whose Beat is silent. The hourly routine only starts a `stopped` one. Recovery
  is the manual restart in the runbook, so detection-to-recovery depends on
  someone acting. Whether the routine may restart a `started` machine is the
  owner's decision, left open on KRI-1650.
- **Cause of the KRI-1650 stall:** still unknown. The rehearsal freezes Beat on
  purpose (SIGSTOP); it does not reproduce why production's Beat stopped. The
  runbook says which logs to capture before restarting next time.
- **macOS-only setup:** forked Celery children on macOS need
  `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` and `PGGSSENCMODE=disable`. Without
  them the first rehearsal crashed its pool children (libpq Kerberos probe after
  fork). Production runs Linux; the script sets both.

## Part B — physical iPhone (pending)

Build: TestFlight 0.1.0 (2227) or newer. It contains #2704 (`bdcffd1ca`): the
background export upload, the server finalizer and keeping the screen awake while
rendering. Account: the tester's own TestFlight account; production server.
Footage: test footage only. The KRI-1800 cases are not listed yet (that issue is
in backlog), so add them as rows when it lands.

| # | Format | Run | Steps | Pass when | Result |
| --- | --- | --- | --- | --- | --- |
| B1 | Montage | clean | Make a montage, approve it, keep Kria open until "Ready", Save to Photos, play it in Photos with sound. | One video in the chat, plays with its music/sound and the approved clips. | pending |
| B2 | Montage | interrupted | Approve. During "Rendering on iPhone…" lock the phone for 1 min, unlock, reopen Kria. During "Syncing…" turn on Airplane Mode for 30 s, then off. Lock again during "Syncing…" and leave it locked 5 min. Unlock; if a "Try again" / "Retry sync" button shows, tap it once. Save to Photos, play with sound. | Same project, no second approval asked, one video in the chat, one "ready" message, the saved file plays with sound. | pending |
| B3 | Talk to Camera | clean | As B1 with one talking take. | One video, voice in sync, captions as approved. | pending |
| B4 | Talk to Camera | interrupted | As B2. | As B2, voice in sync. | pending |

For each run, record the following without tokens, links, storage paths or user
IDs (fields from `ios-device-only-runtime.md`):

- UTC start and end;
- build, device and iOS version;
- the job, variant and attempt IDs from a read-only
  `scripts/admin.py --prod GET jobs/<id>/export-verification`;
- the device record's phase transitions;
- the number of attempts, `published_attempt`, and the count of "video ready"
  activities (must be 1);
- PASS or FAIL.

Known limit, expected and not a failure: a lock **before** the upload is reserved
still waits for the creator to reopen Kria. The sign-in token is unreadable while
the phone is locked (KRI-1693 failure-modes doc).

## Part C — outcome (pending)

Every failed row gets its own issue, and its path is held until that issue is
fixed and re-run here.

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

## Part B — physical iPhone (2026-12-16, 4 of 4 passed)

Build: the current TestFlight build (client protocol 75; it contains #2704,
`bdcffd1ca`: the background export upload, the server finalizer and keeping the
screen awake while rendering). Account: the tester's own TestFlight account;
production server. The build number, phone model and iOS version were not
recorded. Footage: test footage from a DJI Osmo Pocket 3 card, not the KRI-1800
creator cases.

How each row was checked:

- live, from the chat's events (`GET /admin/creation-threads/<id>/events`) and
  the device record (`scripts/admin.py --prod GET jobs/<id>/export-verification`),
  both read-only;
- the published file was downloaded and compared with the server record (size and
  SHA-256 equal), decoded end to end (0 errors), and its audio level and frames
  were looked at;
- the tester confirmed Save to Photos and playback on the phone for every run.

Times are UTC.

| # | Format | Run | What was done | Job / attempt | Server record | Output | Result |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B1 | Montage | clean | 6 clips, title asked for, approved 09:41:13, Kria left open. | `594d8cec-58bb-4e78-b1b8-69e86f78e1b9` / `e2d8b764-0089-4427-880a-5a5fa034e176` | `awaiting_device` → `syncing` 09:41:28 → `published` 09:41:54 (41 s after approval). 1 attempt = `published_attempt`. | 16.6 s (15.0 s + end card), 1080x1920, sound (mean −18.1 dB), title on screen, 6 clips in order. | PASS |
| B2 | Montage | interrupted | 7 clips, approved 09:57:39. Phone locked during "Rendering on iPhone…", reopened, then Airplane Mode for about 5 min (longer than planned, and before the upload was reserved). | `ecbf0d25-a31e-4a53-b85d-3cd60008d7cf` / `1f1af6db-11bc-475b-b5d6-1bc78a96c299` | `awaiting_device` with 0 attempts 09:57:56 → 10:03:36, `syncing` 10:03:40, `published` 10:04:04. The app resumed by itself when the network returned; no retry button was tapped. 1 attempt = `published_attempt`. | 21.6 s (20.0 s + end card), sound (mean −23.4 dB), title on screen, 7 clips in order. | PASS |
| B3 | Talk to Camera | clean | One 78 s take (H.264 1080x1920, about 95 MB), approved 11:28:37, Kria left open. The 390 MB original of this recording would not attach: KRI-1840. | `535b60b0-17e4-4e17-b806-8578192c0329` / `df8de291-e5c2-4537-a35f-17be98b6c91d` | `awaiting_device` 11:29:41 → `syncing` 11:30:02 → `published` 11:30:50 (2 min 13 s after approval). 1 attempt = `published_attempt`. | 72.3 s (Clean up speech cut 15 pauses, 7.3 s), sound (mean −17.0 dB), Turkish captions throughout. | PASS |
| B4 | Talk to Camera | interrupted | Same take, approved 11:43:27. Phone locked right after approval, reopened, then locked again as soon as "Syncing…" showed and left locked. | `30a9c561-689e-4d0e-9f4a-e14fa48b6e26` / `b618e4ba-d04d-4368-9a16-764abde931a3` | `syncing` 11:46:07 with the upload reserved. **Finished by the server:** worker log 11:49:25 `device_export_server_finalized … status=published` from `tasks.finalize_device_export` (4.6 s). 1 attempt = `published_attempt`. | 72.3 s, sound (mean −17.0 dB), captions. | PASS |

In all four runs the chat has exactly one `approval_requested`, one
`approval_approved`, one `render_queued` and one `generation_ready`, and
`repair_history` is empty: one usable result, no second approval, nothing
submitted twice.

B4 is the KRI-1693 server finalizer working in production with a real phone: an
export the phone uploaded but never confirmed was published about 3 min 20 s
after the upload was reserved, once.

Known limit, expected and not a failure: a lock **before** the upload is reserved
still waits for the creator to reopen Kria. The sign-in token is unreadable while
the phone is locked (KRI-1693 failure-modes doc). B2 shows that shape: the job
waited until the phone was back online, then finished without a retry.

### Not covered by these runs

- **Acceptance step 1, the original failures, was not replayed.** The runs used
  test footage, not the KRI-1800 creator cases.
- **A network cut during the upload itself.** In B2 Airplane Mode came before the
  upload was reserved. A lock during the upload is covered by B4.
- **The manual retry.** No run needed the "Try again" / "Retry sync" button, so
  that path has automated coverage only (Part A).
- **A scheduler outage in production** was not induced, by design. It is covered
  by the local rehearsal in Part A.

## Part C — outcome

No row failed, so no path is held by these runs.

Found on the way and filed:

- **KRI-1840** (High): in Talk to Camera a 390 MB, 56 s HEVC Main 10 1728x3072
  50 fps take failed twice to attach with "1 file couldn't be read and won't be
  sent", with no reason and no retry. A 95 MB H.264 version of the same recording
  attached at once, and 8 s clips in the same HEVC format attached in Montage.
  The cause is not confirmed (size is suspected). It blocks Talk to Camera before
  any generation starts, so treat large camera originals in that format as a hold
  candidate until it is understood. The same issue notes a chat layout shift seen
  after the second failed pick.

Still open from Part A: the cause of the KRI-1650 stall, and whether the hourly
routine may restart a `started` `light` machine (owner's decision).

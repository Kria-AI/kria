# KRI-1693 first iPhone exports stop halfway: evidence and failure modes

Written 2026-12-05, before the code.

## Incidents (prod, read-only admin GETs)

| job | date | what the server saw | after |
| --- | --- | --- | --- |
| 081bdb9d (Talking, 59.95 s, 1 clip) | Nov 28 | approved 12:43:43Z, recipe pinned 12:44:22Z, one 61 MB upload reserved, no `complete`, last phone contact ≤ 12:49:08Z | reaped 24 h later (`timed_out`), project never reopened |
| 5a792887 (guided story montage, 9.9 s) | Nov 20 | approved 13:56:47Z, pinned 13:57:08Z, no upload reservation, phone kept polling for 8–18 min | reaped 24 h later, never reopened |

## Device reproduction (main 3e300e838, iPhone 14, dev build)

Test 1, screen locks during the first export. Job 4567e756 (Talking, 60 s 1080p clip,
55 MB export). Phone receipt + prod export record:

- 15:08:32 render starts, 15:08:44 MP4 ready (11 s encode), 15:08:45 upload reserved.
- 15:09:19 the background window expires; the coordinator suspends and parks the upload
  (`timing.lastSuspension.suspendedAt`).
- 15:09:19–15:15:25 nothing. The server stays `syncing` with no `complete`.
- 15:15:25 the creator reopens Kria and the upload resumes. The `.uploaded` marker appears
  at 15:16:04 (about 39 s of upload), and the export is published at 15:16:07.
- One attempt only. No new approval, no duplicate.

This is incident A's signature: upload reserved, never completed. The export needs about
40 s to upload, but Kria gets about 30 s once it leaves the screen. The upload runs in a
foreground `URLSession(.ephemeral)` that dies with the app's suspension, so only reopening
Kria finishes it. The incident A creator never reopened the project.

Test 2, airplane mode. Job d5b17638: the phone was offline before the render began. It
rendered and uploaded within a minute of the network returning (15:27:17 → 15:28:18),
with one attempt and no new approval. Network loss with Kria in front is not the cause.

Incident B (no reservation, phone polling 8–18 min) is **not reproduced**. Its MP4 never
reached the upload step. Candidates are an encode interrupted while Kria was off-screen,
or a phone wait (heat/storage) whose receipt we cannot read. This fix does not claim it.

## The fix

1. **API: finish an uploaded export without the phone.** A maintenance sweep finds
   `syncing` records whose reserved MP4 is already in storage but whose phone never sent
   `complete` (suspended, locked, killed). It runs the same `_complete_device_export` on
   the render queue that the phone's call runs: same identity fence, byte checks, policy
   verification and "video ready" activity.
2. **iOS: upload the export in a background `URLSession`.** iOS keeps sending the file
   after Kria leaves the screen (lock button, app switch, auto-lock), and the bytes reach
   storage where (1) publishes them.
3. **iOS: keep the screen awake while an export renders or uploads** with Kria in front.
   Auto-lock is the most likely interrupt when a creator sets the phone down to wait. The
   encode itself cannot run in the background on iOS 18 (continued processing is off and
   iOS 26-only), so this removes the common trigger.

## Ways it could fail

### API sweep (1)

- **A1 Publishes bytes that are not the reserved upload.** Wrong size, hash, type or
  duration. Guard: the sweep calls the very same `_complete_device_export`, never a
  lighter check. A wrong-bytes object must stay unpublished (negative control).
- **A2 Publishes a superseded edit.** An older recipe's attempt lands after a newer
  approval. Guard: skip records the variant moved past (the reaper's `_superseded`), and
  `_record` fences identity again inside completion.
- **A3 Ignores a creator's Stop.** Guard: skip paused records (`device_paused`).
- **A4 Races the phone's own `complete`.** Both may run for one attempt. Guards: wait
  until the object is ≥ 60 s old (the phone completes within a second of its PUT
  finishing), and the publish fence makes a second run return "already published" for the
  same attempt. No duplicate video, no second activity row.
- **A5 Downloads a full MP4 on the 1 GB maintenance machine** (the 2026-08-02 OOM class).
  Guard: the beat sweep only reads the DB and does one storage HEAD per candidate. The
  completion itself is dispatched to the `celery` queue, like export verification.
- **A6 Loops forever on a refused or broken upload** (422 integrity, 409 reservation
  expired), downloading it every tick. Guard: stamp `server_finalize.runs/last_at` on the
  attempt under the job lock before dispatch; at most 3 runs, 10 min apart.
- **A7 Policy records stall in "checking".** `actual_export_policy` makes the first
  completion return `checking`. Guard: enqueue verification exactly as the route does;
  the existing verification reconciler redelivers it if the broker drops it.
- **A8 The 426 client-protocol gate fires** because no phone request is in context.
  Guard: a server-initiated completion skips the phone-build gate (it exists to tell an
  old phone to update, and no phone is waiting here).
- **A9 Missing object or storage outage** (`FileNotFoundError`, 5xx). Guard: skip
  silently and look again next tick. It never marks anything failed; the 24 h reaper
  still owns abandonment.
- **A10 Unbounded scan.** Guard: the same bounded page as the reaper (`awaiting_device`
  jobs, oldest first, 200). Superseded by A11/A12: a single page could hide an upload.

Added 2026-12-06 after Tadic's review, before the code:

- **A11 A completed upload sits behind other waiting projects.** One page of
  `awaiting_device` jobs, in either order, can fill with projects that never upload: the
  oldest-first page with long-idle projects (fixed in 2cff9097b), the newest-first page with
  newer phones that are still rendering or still uploading. The upload beyond the page waits
  for a reopen or the 24 h reaper. Guard: only jobs with a `syncing` record and an
  unpublished, unchecked reserved attempt are read (a bound jsonpath, so long-idle and
  rendering projects never fill a page), and the sweep pages through all of them each tick
  (keyset on `updated_at`, `id`), newest first.
- **A12 The full scan outruns the task's 90 s soft limit** (slow storage HEADs). Guard: stop
  HEADing at a 60 s budget and log how many candidates were left; the next tick starts again
  from the newest.
- **A13 A lock during the upload publishes twice.** Paths that can complete one attempt:
  the sweep's dispatch, a broker redelivery of that dispatch (`acks_late`), a second sweep
  tick, the phone woken by its background-upload event, and the phone reopened later. Guard:
  the per-owner advisory lock serializes completions and the second sees `published`; the
  claim stamp stops a second tick; the activity insert is keyed by its semantic key. Proven
  by one walk through every path and a real concurrent race of the server and the phone
  against PostgreSQL: one published attempt, one `video_ready` activity, one attached upload.

### iOS background upload (2)

- **I1 Upload still dies with the app.** Guard: `URLSessionConfiguration.background`
  with its own identifier, `sessionSendsLaunchEvents`, and the app delegate routes its
  `handleEventsForBackgroundURLSession` and calls the completion handler when events end.
- **I2 Two PUTs for one attempt** when the coordinator resumes while the background task
  still runs. Guard: attach to the running task for that attempt instead of starting a
  new one. Even a second PUT is safe (`x-goog-if-generation-match: 0` → 412 → reconciled).
- **I3 Signed URL expires (15 min) while the task waits for a network.** Guard: resource
  timeout under the URL lifetime, so the task fails as `timedOut` (transient). The
  coordinator then reserves again with a fresh URL.
- **I4 Upload finishes while Kria is suspended**, with no caller waiting. Guard: the
  delegate writes the attempt's `.uploaded` marker, so the next publish only sends
  `complete` (no re-upload). The server sweep publishes it meanwhile.
- **I5 Swift cancellation kills the transfer.** The coordinator cancels its task on
  suspension. Guard: cancelling the waiter never cancels the `URLSessionTask`.
- **I6 Bearer token sent to storage.** Guard: the request carries only the reservation's
  headers, as today.
- **I7 Local QA/test storage over http.** Guard: non-HTTPS DEBUG storage keeps the
  foreground session.
- **I8 Marker path stale after a container move.** Guard: the marker write fails
  silently and the next publish re-uploads, which is safe (412 path).

### Screen awake (3)

- **S1 Screen kept awake after the export ends** (finished, failed, parked, left
  screen). Guard: derived from live render state (preparing/rendering/syncing with no
  wait), re-evaluated on every change, released on background.
- **S2 Fights another feature's own idle-timer hold.** Guard: only release what this
  hold set.
- **S3 Battery drain on a long wait.** Guard: waits (connection, server, heat, storage)
  do not hold the screen.

## Device retests on this branch (iPhone 14 dev build, 2026-12-05 UTC)

Same 60 s Talking clip as test 1. The times are from the phone receipt and the prod export record.

| job | what the creator did | phone | server |
| --- | --- | --- | --- |
| e35435fb | left the phone untouched | render 15:54:07, MP4 after 11 s, reserved 15:54:19, `.uploaded` 15:54:53, no `lastSuspension` | published 15:54:57 |
| be554914 | pressed lock right after approval | the render had not started at the lock. It started on reopen (16:00:33): MP4 16:00:45, reserved 16:00:46 | published 16:01:33 |
| 8e9ebcf3 | pressed lock about 30 s after tapping approve | render 16:26:52, MP4 finished **while locked** at 16:27:12 (19 s). Nothing reached the server until the creator reopened Kria: reserved 16:31:16 | published 16:31:58 |

Every run had one attempt, no new approval and no duplicate.

Finding from 8e9ebcf3: the short background window outlived the encode, but the next step
(`isCurrent` → reserve) did not happen while the phone was locked. `KeychainTokenStore`
stores the sign-in without `kSecAttrAccessible`, so iOS uses `WhenUnlocked`. A locked phone
cannot read the token, so no API call can be made. This is inferred from the code and the
timing; the device log was not captured. The background PUT (2) does not need the token,
because it uses the signed URL. So it covers a lock or app switch **after** the reservation.
A lock **before** the reservation still waits for the creator to reopen Kria.

Not yet run on the device: lock during the upload itself (expected: `.uploaded` lands while
locked; `complete` is sent on reopen, or by (1) once deployed). The integration test covers
the server half.

## Remaining gaps (not fixed here)

- An encode interrupted by the lock button (not auto-lock) still waits until Kria is
  reopened. That needs continued processing (iOS 26, currently disabled).
- A lock that lands before the upload reservation waits for reopen, because the sign-in
  token is `WhenUnlocked`. Changing it to `AfterFirstUnlock` is an auth/security decision,
  so it is left for a follow-up.
- Incident B's cause stays unproven.

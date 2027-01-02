# fal.ai transport and generated-media notice (KRI-1837)

Code: `app/services/fal_transport.py`, `app/services/generated_media_consent.py`,
`app/routes/generated_media_consent.py`. Probe: `scripts/dev/fal_privacy_probe.py`.

## Gate

`GET/POST /me/generated-media-consent` records which notice version the creator accepted
(`users.generated_media_consent_version/_at`). An older stored version counts as not accepted.
`require_generated_media_consent(user)` is the only way to get a `ConsentedCreator`, and every
transport function takes one. The iPhone app asks once, on the onboarding page (`AIConsentView`), and
records that yes here; older builds still show a separate sheet. The version names what may be sent and
to whom: bump it, with the app's two versions, when that grows, and every creator is asked again.

## What the transport fixes in code

- Every submit and upload-initiate sends `X-Fal-Store-IO: 0` (no stored request data) and
  `X-Fal-Object-Lifecycle-Preference` with `initial_acl.default = forbid` and an expiry from
  `FAL_OUTPUT_EXPIRY_SECONDS` (default 3600). Output files are private and short-lived.
- Private output is read with a storage token (`read_private_output`), never by its bare URL.
- An uploaded input is private too. The model is given a signed link to it, which opens without our
  key and ends when the file does.
- `FAL_KEY` is only sent to `*.fal.run`, `*.fal.ai` and (for reads) `*.fal.media` over https.
- A paid submit is never retried here. `FalTransportError.request_may_have_been_accepted` is true
  when the outcome is unknown, so the caller must look the request up before submitting again.
- Every call has one limit for all of it, from the DNS lookup to the last byte: 10 s for an answer,
  45 s for a file, 60 s for a submit, 300 s for an upload (20 s for a clip's frame). Then its
  connection is closed.

## Video jobs (KRI-1818)

Service: `app/services/fal_video_jobs.py`. Tasks: `app/tasks/fal_video_jobs.py`. Media checks and the
phone copy: `app/pipeline/generated_clip.py`. Admin view: `GET /admin/generated-media/{id}` (no
media links). Creator routes: `app/routes/cutaways.py` ("Generated cutaways" in
`docs/pipelines/generated-scenes.md`).

**One take, one charge.** The caller passes a `take_key`, unique per creator, and the
`approved_digest` the creator saw in the quote. The same `take_key` always returns the same row and
never submits twice. A `failed` or `unknown` take is final: trying again is a new approval with a
new `take_key`. A caller must never mint a key twice, because deleting the post deletes the row that
remembers it. Nothing retries a paid submit, and fal is told not to re-run it
(`X-Fal-No-Retry: 1`).

**States.** `pending` → `submitting` (ledger reserved, about to call fal) → `queued` (fal's request
id stored) → `provider_complete` (fal's bytes and the charge are ours) → `ready`. Ends: `failed`,
`cancelled`, `unknown`. `TRANSITIONS` lists every legal move and `transition()` makes it; the one
exception is `cleanup_expired_generated_media`, which fails takes whose kept bytes are a day old. A
charge is written in the transaction that moves the row, so the ledger and the row never disagree.

**Workers.** Polls run on `light`, 4 s apart for 12 minutes, and the last one downloads fal's file:
it expires after `FAL_OUTPUT_EXPIRY_SECONDS` whether or not a render worker is free. A file that
takes longer than 45 s is left to `reconcile_video_jobs`, which tries again every 5 minutes for as
long as fal keeps it, because each try holds one of the slots that also answer chat. Checking,
encoding and storing the kept bytes is the render worker's job, at most three times before it waits
for the creator's retry. `reconcile_video_jobs` picks up every row a dead worker or lost message left
behind, and deletes the files of takes that failed.

**What is stored.** fal's file unchanged (`original_path`) and a 1080x1920, 30 fps, silent H.264 copy
for the phone (`output_path`). Deleting their Visual, or the account, deletes both. Deleting the post
or resetting the taste profile deletes the take's whole folder 15 minutes later (KRI-1866, below),
except a file another edit still uses: a kept finished video's clip, or a card or pinned visual
any kept edit shows. That file goes within a day of the last such edit being deleted or no longer
showing it. The post's uploads stay, as before.

**Image-to-video.** `alibaba/happy-wan/image-to-video` starts and ends on two stored frames
(`app/services/frame_inputs.py`). It takes 720p, 9:16 or 16:9, 2 or 3 seconds, no sound, and both
frames; anything else is refused. Nothing creator-facing calls it yet. The approved digest holds each
frame's pixel hash and size. At submit both files are read by path and storage generation, checked
against those hashes, and uploaded with the private lifecycle headers after the budget is reserved.
The submit then names the two links, which are never stored or logged. A 16:9 clip gets a 1920x1080
phone copy. Its Visuals row carries `cutaway: true` like any generated clip, so chat and autoplace
leave it alone, but `request_metadata.cutaway` is absent, so the clip list does not show it.
The links are signed (row 49), because the partner cannot open a private upload by its plain link.

**Price.** `USD_PER_SECOND` holds $0.14 per second at 720p for
`alibaba/happy-wan/prime/text-to-video`, read from fal's public model page on 2026-12-18
(`fal-list-2026-12-18.v1`). A request the table cannot price is refused. The charge is the approved
estimate: the seconds asked for times the price. fal bills those seconds, not the length it reports (3 s
for a clip it called 3.041667 s). Until 2027-01-14 fal charges half of the list price; we book all of
it. Image-to-video is $0.10 per second at 720p, read on 2026-12-25 (`fal-list-2026-12-25.v1`): $0.20
for 2 s, $0.30 for 3 s. That page has the same half-price offer and does not say whether $0.10 is
before or after it. We book $0.10, so read the page again on 2027-01-14. A row settles at its own estimate, so a new price only needs a new version name. When fal never
returned a result, the row and the admin view say that the charge is an estimate
(`actual_is_estimate`).

**Budgets.** `AI_FAL_MONTHLY_BUDGET_USD` and `AI_FAL_VIDEO_BUDGET_USD` (both 100) and
`AI_FAL_MAX_REQUEST_USD` (3). A per-account daily count, off by default, is
`AI_FAL_DAILY_TAKES_PER_USER` ("Per-effect access and reasons" below). The environment-wide
`AI_PRODUCTION_MONTHLY_BUDGET_USD` still applies to fal spend on top of these.

**Erasure.** A database trigger (migration 0145) copies the fal request id of every deleted video
operation to `fal_request_deletions`, whether a post, a persona or the account was deleted. A second
trigger (migration 0148, KRI-1866) queues the take's storage folder in `job_storage_deletions` for
video, scene, image and image-edit takes, and a third (migration 0152) a music take's
`generated/{owner}/{post}/{take}/` (below), with a first try 15 minutes later, longer than a storing
task may run. `tasks.sweep_job_storage_deletions` (every 5 minutes) deletes it under the same
reference guard as a deleted chat, so a file a kept finished video lists in its clip paths, a file
any kept edit's plan shows (an overlay card's `src_gcs_path`, a pinned phone visual's `gcs_path`;
not a pending suggestion), or a library source, stays. While such a file is in the folder, the
take's deletion stays queued without an error and checks again once a day (`_TAKE_FOLDER_RECHECK`),
so the file goes within a day of the last edit being deleted or no longer showing it. Only take
folders wait like this: a deleted chat or video still leaves its protected files for good. The guard
reads only the plans that name a file being deleted. Operation rows are deleted only by
those cascades: `tests/test_generated_media_row_deletion.py` fails when code deletes them alone,
which would also delete the files of a Visual that is kept.
`tasks.reconcile_generated_media` (every 5 minutes) calls `delete_fal_request_payloads` until fal
answers deleted or not found. That removes payloads and output files, not uploaded input files, which
expire only by the lifecycle header set at upload time. Deleting the Visual deletes both stored files.

Partner API models (Happy Wan, ElevenLabs Music) are hosted by the partner. fal's controls cover
fal's copy only, so the notice must say the partner receives the prompt and any input media.

Effect, model and prompt choice from the creator's footage is
`app/services/effect_routing.py` (KRI-1820, `docs/pipelines/effect-routing.md`). Suggestions
never quote or submit. Live exposure stays behind `GENERATED_CUTAWAYS_ENABLED`.

Quality evaluation of the 11 prototype examples against native edits is
[`effect-quality-eval`](effect-quality-eval.md) (KRI-1833). Routine CI uses cached
synthetic fixtures and makes zero paid calls.

## Music jobs (KRI-1825)

Service: `app/services/fal_music_jobs.py`. Mix: `app/pipeline/instrumental_audio.py`. Creator
routes: `app/routes/instrumentals.py`. Dark until `GENERATED_INSTRUMENTALS_ENABLED`.

Generation starts only after picture timing is known. The London Away request is
`elevenlabs/music/v2.5` with `music_length_ms`, `force_instrumental: true` and
`output_format: mp3_44100_192`. fal's list price is $0.60 per output minute, rounded up
(`fal-list-2026-12-20.v1`). A request with no known price is refused and is never shown as free.
The owned MP3 is measured for duration, tempo and beat times before cues are aligned. The mix
keeps the original voice and crowd, applies volume, mute, trim, slip, fades and speech ducking,
and never returns instrument stems. Locked cuts stay where they were. Mute, trim, replace and
undo reuse the retained file and recipe and do not call the model. A composition change needs a
new approval. A failed take leaves the original audio in the mix.

**Budgets.** `AI_FAL_MUSIC_BUDGET_USD` (100) sits inside `AI_FAL_MONTHLY_BUDGET_USD`. Migration
0147 lets a `music` take use the same fal columns and erasure trigger as a video take.

**Stored files after deletion (KRI-1866).** A take's MP3 is stored at
`generated/{owner}/{post}/{take}/instrumental-{sha256}.mp3`, outside the `users/{owner}/` root.
Deleting the post or resetting the taste profile deletes the take's row by cascade, and migration
0152's trigger queues that folder in `job_storage_deletions` like 0148 does for a video take: first
try 15 minutes later (the storing task's `time_limit` is 270 s), deleted through the same reference
guard, which reads the owner from a `generated/` key. A file a kept edit names stays, and the
folder's deletion waits and checks again once a day (`_TAKE_FOLDER_RECHECK`) until the last edit
lets go. Account erasure sweeps `generated/{owner}/` at once (`purge_user_storage`) and again after
the late-upload wait (the account's `job_storage_deletions` row). The switch is not involved:
cleanup runs whether `GENERATED_INSTRUMENTALS_ENABLED` is on or off. Tests:
`tests/services/test_fal_music_jobs_postgres.py` (real Postgres, real routes, a bucket in memory).

Today no kept edit or render names a music file (`mix_current` has no caller yet). When music is
wired into an edit, the field that names the file must be one the guard reads (`gcs_path`,
`src_gcs_path`, `source_gcs_path`, a clip path), or the guard must learn the new field; otherwise
deleting the post deletes a file that edit still plays.

What can go wrong, written before the code:

| # | Failure | Guard |
|---|---|---|
| M1 | A deleted post leaves the music file (0148 fires only for video, scene, image, image_edit) | 0152's trigger for `music` |
| M2 | The trigger queues a folder the file is not in, so the sweep completes and deletes nothing | The queued folder is the one `admit_music_job` stores in; the test stores through it and checks the bucket is empty |
| M3 | A take that stored its file and died before the row named it keeps the file | The folder comes from the row's ids, not its paths |
| M4 | The guard skips `generated/` keys (no owner lock, no references), so a file a kept edit names is deleted | `_storage_owner` reads `generated/{owner}/` |
| M5 | The folder's cleanup ends while an edit names the file, so the file stays after the edit lets go | `_take_folder_waits` matches `generated/{owner}/{post}/{take}/` under the row's own id |
| M6 | The wait matches too much: the account sweep or another deletion rechecks daily instead of ending | Only the five-part folder whose `{take}` is the row's own id waits |
| M7 | A file an admission stores after the row went lands after the sweep | First try 15 minutes out, longer than `time_limit=270` |
| M8 | A repeated id fails the post's delete | `ON CONFLICT (job_id) DO NOTHING`, as 0148 |
| M9 | Video, scene, image or narration cleanup changes | 0148 is untouched; its suites still pass |
| M10 | Account erasure leaves music, including a file whose row went earlier | `purge_user_storage` and the delayed account sweep both name `generated/{owner}/` |
| M11 | Erasing one account deletes another's music | The prefix is `generated/{owner uuid}/` with its slash |
| M12 | The migration holds a long lock, or its downgrade breaks 0148 | `lock_timeout = 5s`; its own function and trigger; downgrade drops only those |
| M13 | Two Alembic heads | `test_single_alembic_head` |
| M14 | Cleanup depends on the music switch | The trigger reads no setting; the switch stays off by default |

## Per-effect access and reasons (KRI-1834)

Code: `app/services/effect_routing.py` (`UnavailableReason`, `family_unavailable`, `listed`,
`budget_reason`), `app/services/cutaways.py` and `app/services/instrumentals.py`
(`closed_reason`, `unavailable_reason`), the daily count in `app/services/ai_cost_control.py` (`_fal_takes_today`).

**One switch per effect.** `GENERATED_EFFECTS_ENABLED_IDS` is a JSON list of registry ids
(`"01"` to `"11"`). An empty list, the default, allows every effect its family flag allows, so the
switch changes nothing until it is set. `["*"]` means the same. Otherwise only the listed ids may be
suggested or made. The family flags stay the kill switches: `GENERATED_CUTAWAYS_ENABLED` and its
account list for 01 to 10, `GENERATED_INSTRUMENTALS_ENABLED` and its list for 11. A list that names
no real id (a typo such as `"9"`) switches every effect off.

**The list stops new spend, not saved work.** A family flag closes every route of its family. The
effect list closes only the routes that ask fal for a price or a take: a clip's quote, Make clip and
another take; an instrumental's quote, make and new composition. Clips and instrumentals already
bought keep their routes (list, poll, choose, Undo; read, mix, replace, Undo), a take bought before the
list closed is still made and placed, and saved edits still save, reopen and export. With only the list
closed, the capabilities answer keeps `cutaways: true`, so the app keeps the creator's clips and their
controls, and a new quote is refused with `effect_off`.

**09 and 10 are one shared purchase switch.** A clip request names no effect: the clip routes make one
kind of text-to-video clip, from the chat writer's prompt or the template, never from the registry's
09 or 10 prompt. Listing either opens new clips; only leaving both out closes them. They cannot be
staged apart until a request carries an effect id. The instrumental routes need 11.

**Reasons.** A refusal keeps its code and HTTP status (`unavailable` 404, `budget_unavailable` 409)
and adds `reason`, one of `feature_off`, `not_invited`, `needs_scenes`, `effect_off`, `update_app`,
`budget_out`, `daily_limit`. The message names the same reason in the creator's language. A take that
the ledger refused carries it as `reason` (clips) or `failure_reason` (instrumentals). The
capabilities answer adds `cutaways_unavailable`, the reason when `cutaways` is false (null when true).
Server gates are named before `update_app`, so the app is told to update only when an update would
open clips. The chat offers clips through the same gate (`cutaways.available`).

**Daily count.** `AI_FAL_DAILY_TAKES_PER_USER` caps the paid fal takes (video and music together)
one account may start per UTC day. Unset, the default, means no per-account count, as before. 0
refuses every take. The count is the ledger's reservations that are reserved, started, settled or
unknown, so a take fal refused or that was released does not count. It is checked in the
reservation's transaction, before fal is called. It needs no lock of its own: every reservation
holds the environment's advisory lock, and every fal reservation `credit-provider:fal`, until it
commits. A refused take is `failed` (`budget_unavailable`) with the ledger scope `fal:user_day`.

### Failure modes (written before the code)

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| 1 | The new setting at its default changes who may use an effect | Unset, every effect, route and capability answers as before for invited and other accounts | `test_fm1_*` in `test_effect_routing.py`, `test_cutaways_postgres.py` |
| 2 | An effect switched off is still suggested | `suggest_effect` refuses it: `unavailable`, reason `effect_off`. A native edit is still offered | `test_fm2_*` |
| 3 | An effect switched off makes a provider call | Its routes refuse before any quote, reservation or fal submit | `test_fm3_*` |
| 4 | The reason is wrong (not invited said for an old app, one reason for every gate) | One reason per gate; `update_app` only when every server gate is open | `test_fm4_*` |
| 5 | An older app cannot read the new refusal | Code, status and message stay where they were; `reason` is one more key | `test_fm4_*`, `test_fm5_*` |
| 6 | The daily count counts a take that cost nothing | Released reservations (fal refused, unsent) are not counted | `test_fm6_*` |
| 7 | Two taps at once both pass the daily count | The count runs while the reservation holds the shared ledger locks: one passes | `test_fm7_*` |
| 8 | A switched-off family breaks media already made | A ready instrumental still mixes from the kept file with its saved recipe, with no model call | `test_fm8_*` |
| 9 | The daily count leaks across accounts or stops other providers | Per account; only `provider = fal` reservations count | `test_fm9_*` |
| 10 | An account starts more paid takes in a day than the count allows | The next take is refused before fal: `failed` (`budget_unavailable`), scope `fal:user_day`, reason `daily_limit`. Unset, nothing is counted | `test_fm10_*` |
| 11 | Closing the effect list locks the creator out of clips or music she already bought | Listing, polling, choosing and Undo (clips), and reading, mixing, replacing and Undo (instrumentals) still answer; the capability stays true; the saved edit still plays the clip | `test_fm11_*` |
| 12 | A closed effect list still prices or buys | Every quote, make, another-take and new-composition route refuses `unavailable`, reason `effect_off`, before any quote, reservation or fal submit; chat offers no clip | `test_fm12_*`, `test_fm3_*` |
| 13 | A take bought before the list closed is lost | It is still made, polled and placed; nothing new is bought | `test_fm11_fm13_*` |

### Verify

```bash
cd src/apps/api
DATABASE_URL=postgresql://localhost/<name>_test \
  .venv/bin/python -m app.cli.verify_cutaways --out /tmp/cutaways --scenario all
```

The database must be a migrated scratch one whose name ends in `_test`, and one run holds it at a
time. fal and OpenAI are faked and a connection that leaves the machine raises. Each scenario writes
`<slug>.json` and `<slug>.png`, and `report.json` sums them up. `--scenario boot-ready --live-fal` is
the only paid run: it needs a real `FAL_KEY` in the environment and a database named like
`nova_live_test`, and is never part of `all`. Keep that database: it is what remembers the take was
paid.

`python -m app.cli.verify_image_video --out /tmp/image-video` does the same for image-to-video, from
a saved join to the copy whose first and last picture are the chosen frames. It has no paid mode.

## Video jobs: failure modes (KRI-1818)

Written before the code. Each mode names what must happen. The suite is split so CI can run the
files on different workers: `tests/services/test_fal_video_jobs_submit_postgres.py` (rows 1-5, 8-9, 13),
`tests/services/test_fal_video_jobs_cancel_postgres.py` (row 6),
`tests/services/test_fal_video_jobs_poll_postgres.py` (rows 7, 10, 14, 16, 18, 24) and
`tests/services/test_fal_video_jobs_admit_postgres.py` (rows 11-12, 15, 17, 19, 21-23). Shared
fixtures live in `tests/services/_fal_video_jobs_harness.py`. Together they cover rows 1 to 19 and
21 to 24 against real Postgres and a fake fal server, and every case asserts at most one provider
submit per `take_key`. Row 20 is the guard in `tests/conftest.py`. The upload links of
row 23, and the limits on an answer that never ends, are in `tests/services/test_fal_transport.py`.

| # | Failure | Required outcome |
| --- | --- | --- |
| 1 | Double tap: two submits with one `take_key`, one after the other or at the same time | One row and one fal submit. The second call returns the first row. The same `take_key` with a different approved request is refused (`take_conflict`) and submits nothing. The row is what remembers the key, so after its post is deleted the key could pay again: a caller must never reuse one. |
| 2 | Worker crash after submit, before the first poll | The row is `queued` with its request id. Reconcile dispatches a poll for that request id and the row reaches `ready`. No second submit. |
| 3 | Crash between reserve and submit | A stale `pending` row never reached fal. Neither did a stale `submitting` row whose reservation still says `reserved`. Both: `failed` (`submit_abandoned`), reservation released, and a submitter that wakes up later is refused before fal. A stale `submitting` row whose reservation had started may have reached fal: `unknown`, reservation `unknown`, never resubmitted. |
| 4 | Lost submit response: timeout after send, no whole answer within 60 s, 5xx, a redirect, a 4xx not listed in row 5 (408, 499), or a 2xx with an unreadable body or a foreign URL | `unknown`, reservation `unknown` (the estimate stays counted). No resend. Another tap with the same `take_key` returns the `unknown` row. |
| 5 | fal refuses the submit (400, 401, 403, 404, 422, 429, or the connection failed before sending) | `failed` (`provider_rejected`), reservation released, also when the answer comes after reconcile called the row `unknown`. |
| 6 | Cancellation | Allowed while fal may still have the job: `queued`, or `unknown` with a request id. In any other state it is refused with no fal call. The row first records the ask and a 30 s lease. Then fal is asked, for 10 s at most, with no lock or connection held. During the lease a second cancel is refused (`cancel_pending`) and leaves nothing on the row, and a poll keeps a result it finds but does not close the job without one: it asks again later. fal answers `removed`: `cancelled`, reservation released. fal answers `stop_requested`, `already_completed` or `not_found`: the job goes on waiting, the poll finishes it, and a result is kept as this take and charged once. Each ask keeps its own answer. A job that fal then reports as failed, or no longer knows, is `cancelled` if any ask was answered `stop_requested` or never got its answer. The take then settles at the estimate, marked as one, because fal does not say a stopped job is free. An answer that arrives after the job was closed changes nothing, not even `removed`: if the asking process stalls past its lease, one estimate can stay counted for a job that was free. If the database refuses all four tries to write an answer, that answer is lost. |
| 7 | Stale success | A duplicate or late poll or admission for a row that is already `ready`, `failed` or `cancelled` changes nothing: no second download, Visuals row or settlement. A result is written only to the row that holds its request id, so a late take never replaces another take. |
| 8 | Budget exhaustion | Refused before provider contact. The row is `failed` (`budget_unavailable`) and the ledger names a `provider:fal` scope. |
| 9 | Unpriced request | A model and resolution missing from the price table, a missing or non-integer duration, audio not `false`, a shape other than `9:16` (row 25 for image-to-video), an empty prompt, or an unknown parameter: refused (`unpriced`) before any row, reservation or provider contact. An estimate above `AI_FAL_MAX_REQUEST_USD` is refused (`over_request_ceiling`). The ledger refuses a fal estimate of zero or less. |
| 10 | Provider link or result that cannot be used | The result or its file answers 403, 404 or 410, or the file does not arrive in 45 s. One such answer can be wrong, however late the job finishes, so fal is asked again. After `FAL_OUTPUT_EXPIRY_SECONDS` of them, counted from the first, fal's copy has expired: `failed` (`result_expired`). A refusal is asked about every few seconds at first, a slow file only every 5 minutes, so about a dozen times. The result is a 400 or 422 instead of a clip: the job ended in an error, and fal gives the same answer every time, so the take is `failed` (`provider_failed`) as in row 14. The result is not an object, its link is not one we may open, or the file redirects: `failed` (`malformed_output`). Nothing stored, the reservation settles at the charge, marked as an estimate when fal never returned a result. Any other error (a bad key, a rate limit, an outage) says nothing about the job and is asked again, for a day from the tap. Then the take is `failed` (`provider_outcome_unknown`) and settles the same way. |
| 11 | Cross-account read | Another creator's operation id answers 404 with no media link. The admin view returns no media links. |
| 12 | Malformed or oversized media | Truncated, no video in it, smaller than fal's `file_size` (larger is fine: fal does not count the C2PA data it adds, seen 2027-01-01), larger than the cap (checked before and after download), not decodable from start to end without an error, fewer frames than its index promises, more than 0.25 s shorter than the seconds asked for (a fragmented file cut between fragments has no index to compare with), or HDR (our copy does no tone mapping): `failed` (`malformed_output`), nothing stored, the reservation settles at the charge. The phone plays only our copy, so the original may be fragmented, 10-bit or VP9. The copy has to pass the phone's own check. |
| 13 | Consent missing, or its version bumped between submit and fetch | At submit: refused before any row, reservation or fal call. After submit: `failed` (`consent_required`). No further fal call with the creator's identity. The fal payload deletion is queued. The charge settles at the estimate. |
| 14 | fal reports the job failed | `failed` (`provider_failed`). fal does not charge for server errors, so those error types release the reservation. Any other error may have used GPU time and may be billed, so it settles at the estimate: an unknown charge is never zero. |
| 15 | Storage fails after the download, or Visuals are full | `provider_complete` keeps fal's bytes. A retry stores from those bytes without a fal call, three times by itself and then when the creator asks. She is offered a retry only when no try is running. A full Visuals pool is `visuals_full` and waits for the creator. The bytes are kept for 24 hours from their arrival or the last retry; then the take is `failed` (`result_expired`). A try that ends without a Visual deletes the take's folder, unless the take is `ready` or another try has taken over. A worker that dies, or storage that refuses the deletion, can leave files there. They go when the next try ends, or with the sweep once the take has `failed`. If the row is deleted first (`POST /personas/reset`, `DELETE /plan-items/{id}`), the trigger of row 17 queues the folder, and a file uploaded up to 15 minutes after the delete goes with it. An account deletion erases all of the creator's storage. |
| 16 | A crash or database error between the charge and the row | Neither is written, and the next poll writes both. Two polls at once book one charge and keep one result. A database error after fal answered the submit is retried, because only that process knows the answer. If it keeps failing, row and reservation stay as they were and reconcile moves both to `unknown`. |
| 17 | Account, persona or post deletion | Every take's folder (`users/{owner}/plan/{post}/pool/{operation}/`) is queued in `job_storage_deletions` as its row is deleted, for video, scene and picture takes in any state, and emptied 15 minutes later through the reference guard: a file a kept finished video, any kept edit's card or pinned visual, or a library source names stays, and goes within a day once nothing names it. Narration is stored outside the post and is not queued. Every stored fal request id is queued for payload deletion as its row is deleted. The sweep retries (fal answers 400 while a job runs) until fal answers deleted or not found, and one id that always fails does not stop the others. If the row is deleted while a submit is in flight, the returned request id goes straight to the same queue. An answer that arrives after the deletion still closes the reservation: free when fal refused, removed or failed the job, else the charge. With no answer to come (fal no longer knows the job), the reservation stays open and the estimate stays counted. Neither deletion waits for a running cancel. The database locks go in one order: the user before the post in a submit and in an account deletion, and the take before its cost when an answer is written. Storing a clip needs the user, the post and the creator's media lock, which other requests take in different orders, so it takes all three without waiting or tries again for up to 10 s. An account deletion locks the takes itself, because the cascade from the user would reach the cost first and one of the two would fail. The sweeps of expired results, lost images and lost scenes lock the takes by id too, and leave a locked one for their next run. Some requests still lock the post and then the user, so a submit at the same moment can deadlock with them. Postgres ends one of the two: the submit fails with nothing paid, or the other request fails. They are `POST /personas/reset`; deleting a post (`delete_idea`) or a chat (`delete_thread`) when the creator has edit learning on (`users.creator_edit_learning_enabled`); and saving an edit (`_editor_commit_item`) when she is on the edit-learning list (`finished_style_learning.learning_available`). |
| 18 | Poll attempts run out while fal still works | `unknown` with the request id kept. Reconcile keeps polling until the take is a day old; then row 10 ends it. She can still cancel it (row 6). fal no longer knows the request id, and has said so for `FAL_OUTPUT_EXPIRY_SECONDS` without once working on the job: `failed` (`provider_request_missing`), settled at the estimate. |
| 19 | `FAL_FAKE_TRANSPORT` with a key that is not the fake sentinel | Settings refuse to load, so the process does not start. |
| 20 | A test reaches fal | The suite's `conftest.py` sets a fake key over the shell's and refuses any connection to a fal host, in every test file. |
| 21 | fal re-runs the job by itself | By default fal re-queues a job up to 10 times after a runner error. Every submit sends `X-Fal-No-Retry: 1`, so one approval runs at most once. |
| 22 | Deleting the Visual fails halfway | The route answers 503 and keeps the row. The next try, or the pool sweep, deletes every file the row and its take still name, then the row. |
| 23 | A link reaches a log | fal's file links and pre-signed upload links open private media. httpx logs every URL at INFO, so its line is dropped for calls the fal transport makes. |
| 24 | fal finishes and nobody looks | Polls stay 4 s apart for the first 12 minutes, so a finished clip is `ready` within 15 s of fal finishing, when a render worker is awake. After an error the next ask is 8 s away. A job slower than 12 minutes waits for reconcile (row 18). Only a job's newest poll sends the next one. Reconcile sends a new one when a message seems lost, so a message that was only late asks fal once more, keeps a result if there is one, and stops. |

## Two-frame video jobs: failure modes (KRI-1818)

Written before the code. `alibaba/happy-wan/image-to-video` runs through the same job path as the
table above, so rows 1 to 24 hold for it too. These rows are what the two frames and the saved join
add. Tests: `tests/services/test_fal_image_video_postgres.py`,
`tests/services/test_saved_joins_postgres.py`.

| # | Failure | Required outcome |
| --- | --- | --- |
| 25 | A request outside what is priced: another resolution, shape or length, a missing frame, a frame for text-to-video, a link in the payload | Refused (`unpriced`) before any row, reservation, read or upload. A frame whose shape is not the shape asked for is `frame_aspect`: fal would crop it and the join would jump. |
| 26 | A frame that is another creator's or another post's | `frame_not_owned`, from its path alone. Nothing is read, reserved or uploaded. |
| 27 | A frame that is gone, replaced, not a PNG or not the approved pixels | `frame_missing`, `frame_changed` or `frame_unusable`. Nothing is reserved or uploaded. The approval holds each frame's pixel hash and size, never a link, so another picture is another approval (`digest_mismatch`). |
| 28 | An upload fails, or answers with a link that is not fal's | `failed` (`upload_failed`), reservation released, no submit. |
| 29 | A crash after the uploads and before the submit | The row is still `pending`, so reconcile ends it as row 3 does: `submit_abandoned`, reservation released. The uploaded frames expire at fal after `FAL_OUTPUT_EXPIRY_SECONDS`. |
| 30 | The take is ended, or its post deleted, while frames upload | The submitter looks again before `submitting` and stops: no submit, reservation released. No lock or transaction is held during an upload. |
| 31 | A second tap after a frame was deleted | The same `take_key` returns its row without reading a frame. |
| 32 | A fal link reaches a row or a log | Links stay in memory. The row keeps each frame's path, generation, hash and size. A failed upload writes a code only. |
| 33 | A finished two-frame clip shows up as footage, a chat visual or a cutaway | Its Visuals row carries the marks a generated clip's row has, so every reader skips it, and it has no `request_metadata.cutaway`, so the clip list does not show it. |
| 34 | A 16:9 clip is cropped to portrait | The copy is 1920x1080, and its Visuals row says so. |
| 35 | A frame changes while a take is being made | The saved join has another dependency digest, so the late result is refused as stale, the clean cut, independent footage and a new quote are offered, and nothing is bought or replaced. Undo brings the earlier pair back, and with it the take is accepted. |
| 36 | The creator decides otherwise, or picks another take, while a take is being made | The late result does not replace her choice. It is used only when she picks it. |
| 37 | Two saves of one join at once | One wins. The other is `join_changed` and writes nothing. |
| 38 | The same frames and prompt are wanted again (a loop, another language) | `find_admitted_take` returns the finished take of that creator and post. No quote, reservation or submit. A failed take, one whose Visual was deleted, and another creator's or post's take are never returned. |
| 39 | A post, persona or account with a saved join is deleted | The join's folder of frames is queued for deletion as a take's is (row 17). |

## Clip-edit jobs: failure modes

Written before the code. `alibaba/happy-wan/edit-video` changes a few seconds of the creator's own
footage from one instruction. It runs through the same job path, so rows 1 to 24 hold for it too.
The piece of footage is cut, muted and stored first (`clip_inputs.cut_clip`), and the approval names
its bytes. Tests: `tests/services/test_fal_clip_edit_postgres.py`.

| # | Failure | Required outcome |
| --- | --- | --- |
| 40 | The price leaves out what fal bills | fal bills the source and the output, so the estimate is twice the seconds. Only 2 to 5 whole seconds at 720p are priced; anything else, a missing clip, a clip for another model or a link in the payload is refused (`unpriced`) before any row, read or upload. |
| 41 | The stored piece is longer than the seconds she approved, so fal bills more | `cut_clip` makes exactly `seconds * 24` frames and refuses footage that is too short. A payload whose seconds are not the clip's is `unpriced`. |
| 42 | Her voice or other sound leaves Kria | The piece is cut without a sound track and the request says `audio: false`. |
| 43 | More of the footage leaves Kria than the shot | Only the cut piece, cropped as the video shows it, is uploaded. Never the source file or a link to our storage. |
| 44 | The piece is another creator's or post's, is gone or was replaced | `clip_not_owned`, `clip_missing`, `clip_changed`. Nothing reserved or uploaded. |
| 45 | She agreed only to the older notice, which says fal gets a prompt and two still frames | Refused (`generated_media_consent_required`) before any row, reservation or upload. The older notice still covers prompts, frames and music. An app that shows the older notice keeps working, and accepting it there never takes back the newer yes. |
| 46 | `duration` or `aspect_ratio` reaches fal, which has no such field for this model | They stay in the approved request and are left out of what is sent. |
| 47 | HDR footage comes back washed out | The piece is converted to SDR bt709 before it is sent. |
| 48 | An upload fails, or the take is ended while it uploads | As rows 28 to 31. |
| 49 | The model's own servers cannot open a private upload (seen live on 2026-12-29: `422 file_download_error`) | Every upload is named by a signed link (`POST /v1/storage/files/sign`), valid as long as the file exists. Without one the take ends as `upload_failed` and nothing is reserved. The fake refuses an unsigned link. |
| 50 | A clip fal refused and did not bill uses up the budget | A 400 or 422 result with `x-fal-billable-units: 0` releases the reservation. Without that header the estimate stays booked. |
| 51 | A changed clip comes back a little shorter than its piece (seen live on 2026-12-29: 69 of 72 frames), so it cannot cover the shot and the draft is refused | The phone copy of a changed clip is stretched to exactly the seconds bought, about 4% slower. The fake answers 3 frames short. |

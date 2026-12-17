# Low-value test deletion (2026-12-16, second pass 2026-12-17)

The suite is too large to pair every remaining test with a bug, so the remaining
tests are grouped by the behavior they protect. A test stayed when a specific
bug could be named. A test was deleted only when its assertions were a version
literal, a copy or label pin, a "does not throw", a duplicate of a stronger
test of the same path, or a mock so complete that the test could not fail.
Mixed tests were kept whole. Nothing was rewritten. Items marked "Second pass"
were added on 2026-12-17 after a read of the call-only, heavily mocked,
duplicate-body, crash-only, and copy leads. The counts below are cumulative.

KRI-198 already removed the earlier class-name, constant, and prompt-substring
pins. This pass did not delete tests that catch a named incident, a kill-switch
rollback, an auth or ownership leak, an eval fixture, a parity fixture, or a
guard named from a non-test file.

## Deleted

### Trivial

- `src/apps/api/tests/agents/test_editor_ops_v2.py::test_prompt_version_pinned`
  pinned `EDIT_COPILOT_PROMPT_VERSION` to a date string. The sibling tests check
  the op cap and the parser.
- `src/apps/api/tests/agents/test_overlay_placement_cross_language.py::test_prompt_version_is_bumped`
  pinned `OverlayPlacementAgent.spec.prompt_version` to `"1.5.0"`.
  `test_an_upload_only_prompt_is_byte_identical_to_1_3_0` still checks the prompt bytes.
- `src/apps/api/tests/kria/test_brief_receipts_route_labels.py::test_the_landmark_prompt_version_moved_with_its_text`
  pinned `LandmarkGuessAgent.spec.prompt_version` to a date. The previous test
  checks that the language rule is actually injected.

### Renders without crashing

- `src/apps/web/src/__tests__/StableVideo.test.tsx` "does not throw on null src"
- same file, "does not throw on undefined src"
- same file, "does not throw on a malformed URL when no identity is supplied"

The tests that still check signature churn, identity, and the caller `onError`
stay. Those catch a signed URL refresh restarting playback, and a parent that
never hears the error.

### Copy / class-name

- `src/apps/web/src/__tests__/ux-copy-contract.test.ts` "uses the approved creator-facing progress vocabulary"
  pinned exact progress strings. `job-phases.test.ts` still checks that every
  phase has a label and that the bar fraction is right.
- `src/apps/ios/Tests/KriaTests/WhatsNewTests.swift::testCopyStaysShort`
  capped sentence counts and step counts. The catalog tests that catch a leaked
  internal id, a missing symbol, or a card shown when its feature is off stay.
- `src/apps/ios/Tests/KriaTests/SlidePostCopyTests.swift::testVideoWordingIsUnchanged`
  pinned the video editor titles "Overlays" and "Visuals". The slideshow tests
  that catch those words leaking into a slide post stay.

### Duplicate

- `src/apps/web/src/__tests__/ux-copy-contract.test.ts` "provides an outcome label for every shared job recovery"
  repeated the action-label shape check already in
  `job-failure-copy.test.ts`, which also checks the recovery action and that the
  raw failure code does not reach the creator.
- Second pass. `src/apps/api/tests/evals/test_asset_user_context_payloads.py`
  was the same two tests as `tests/agents/test_asset_user_context_payloads.py`
  (`test_overlay_placement_prompt_labels_user_context`,
  `test_visual_treatment_prompt_labels_user_context`). The agents file still
  checks that creator-authored `user_context` reaches both prompts. This was a
  copied unit test, not an eval replay fixture.
- Second pass. `src/apps/api/tests/kria/test_pinned_text_ranges.py::test_the_apply_strategy_tool_schema_still_does_not_grow`
  repeated `test_pinned_texts.py::test_the_apply_strategy_tool_schema_does_not_grow`
  (the same `pinned_texts` absence on `CreativeStrategy`).
- Second pass. `src/apps/api/tests/pipeline/test_slide_post_sizes.py::test_cache_digests_are_pinned`
  repeated the two digest pins in
  `test_slide_post_framing.py::test_unframed_slide_cache_digest_is_unchanged`.
  The sizes file still checks that an unset Fit is not serialized and that a
  Fit change moves the digest.
- Second pass. `src/apps/api/tests/routes/test_generative_jobs.py::test_dispatch_edit_carousel_absent_alone_is_not_a_valid_edit_field`
  called `dispatch_edit_variant` with the same empty payload as
  `test_dispatch_edit_rejects_empty_payload`. The sibling that passes an
  explicit carousel `null` still checks that a clear is a real edit.
- Second pass. `src/apps/api/tests/tasks/test_conformance_build.py::test_gemini_upload_failure_does_not_raise`
  patched `_run` to raise, the same wrapper path as
  `test_agent_failure_does_not_raise`. The gemini upload itself was never
  invoked. The remaining test still checks that an agent failure does not fail
  the task.

### Over-mocked

- Second pass. `src/apps/api/tests/tasks/test_conformance_build.py::test_inner_run_persists_verdict`
  swallowed every exception from `_run` and asserted nothing, so a missed
  write still passed. `test_conformance_persisted_on_success` still checks
  that the wrapper enters `_run` with the ownership epoch.

### Empty groups

No test was deleted as a snapshot or a was-it-called assertion. Call-count
tests that stayed are ones where the call is the bug: the wrong renderer ran,
Gemini ran on a cache hit, a kill switch still took the new path, a render
worker was woken for the wrong queue, or a credential tier was skipped. A
second pass read the call-only, heavily mocked, crash-only, and copy leads and
left those groups in place when a bug could be named. `XCTAssertNoThrow` on
`validate()` stays: the bug is a legal recipe being rejected. Mixed class-name
and copy tests were not rewritten.

## Remaining tests, grouped

### API (`src/apps/api/tests`, pytest collection)

- Request following and chat planning (`tests/kria/`, `tests/e2e_suggestions/`):
  the creator's words are dropped, applied to the wrong clip, or a refusal is skipped.
- Phone recipe compile (`tests/pipeline/test_phone_*` and the render compilers):
  the recipe sent to the iPhone drops a clip, a caption, a trim, or the audio bed.
- Auth and ownership: another account reads or writes this creator's job.
- Kill switches and flag-off paths: a documented rollback still runs the new path.
- Renderer parity and encoder policy: one renderer drops an overlay field, or a
  final encode uses `ultrafast` and macroblocks the picture.
- Speech and captions: a spoken word is cut, reordered, or the caption does not
  match the voice.
- Storage, retention, and Postgres constraints: a sweep deletes the wrong object
  or a stuck job is never reaped.
- Eval fixtures (`tests/evals/`): a prompt change no longer matches the recorded
  decision. Kept as the replay contract.
- Incident files (KRI-named tests and `tests/incidents/`): the named production
  failure comes back.

### iOS (`src/apps/ios/Tests`)

Not executed on this Linux machine. Grouped from source.

- Editor session and compile tests: a saved document does not round-trip, or a
  chat edit does not land on the recipe the phone renders.
- UI tests: a creator-visible flow (sign-in, creation, export, slides) breaks.
- Error copy that names an incident, including `RequestFailureTests`: an HTTP 500
  is shown as "Connection interrupted" (the 2026-09-16 failure).
- Font catalog: a picker font falls back to a system face, so the row does not
  draw in its own typeface (KRI-171).
- Slideshow copy: the words "overlay" or "visual" reach someone adding media to
  a slide post.

### Web (`src/apps/web/src/__tests__`)

Web Jest is not a current CI suite. The shared-motion job is the only web test
CI still runs, and this change does not touch it.

- Banned-copy scan (`ux-copy-contract.test.ts`): "Nova", "Something went wrong",
  or a legal-review marker ships in production UI.
- Failure copy (`job-failure-copy.test.ts`): a failure reason maps to the wrong
  recovery, or a raw code is shown to the creator.
- Stable video identity: a refreshed signed URL restarts playback.
- Landing and motion math: a scroll stage or glyph opacity jumps.
- Timeline and eligibility math: a duration, order, or edit gate is wrong.

## Measurement

Recorded on this Linux machine (6.12.115+, 4 cores) before and after the
deletion, same setup both times. Python 3.11.18, pytest 9.2.0, PostgreSQL 16,
Redis, FFmpeg 6.1.1. The API venv is the uv 0.13.9 frozen sync CI uses.
`NO_GCE_CHECK=true` because this VM's metadata probe hangs; GitHub-hosted
runners are not GCE, so credentials fail fast there. `LD_LIBRARY_PATH` was
unset because the session injects a library that makes ffmpeg shift colors.
Otherwise the env matches `.github/workflows/ci.yml`: `python3 scripts/ci/api-tests.py`
for shards 0–5, `NOVA_REQUIRE_POSTGRES_TESTS=1`, `NOVA_TEST_HANDOUT=file`,
database `nova_test`. Shards ran one after another on this one machine. CI runs
the six shards in parallel, so the local total is not the CI critical path.

API before, two runs, identical counts: 57,270 collected; 57,090 passed; 12
failed; 104 skipped; 64 xfailed; 24 subtests passed. Wall clock 1911s and 1927s,
median 1919s. Per-shard wall medians: 280.0s, 315.5s, 333.5s, 317.5s, 366.0s, 306.5s.

API after, two runs, identical counts: 57,267 collected; 57,086 passed; 13
failed; 104 skipped; 64 xfailed; 24 subtests passed. Wall clock 1864s and 1912s,
median 1888s. Per-shard wall medians: 280.0s, 310.5s, 332.5s, 304.0s, 358.0s, 303.0s.

The three edited API files passed on their own: 61 tests in 10.34s.

CI timings, one successful `main` sample (run 49727731602), not a median. API
shard test-step seconds: 446, 375, 484, 447, 523, 384. Parallel critical path
523s. A second full green `main` run was not available.

iOS cannot run here (no Xcode). Source `func test` count: 5,356 before, 5,354
after. CI timings from the one native Mac job on run 49718240080: build and
unit tests 3477s, smoke UI tests 246s, job wall 3982s. Run 49727731423 succeeded
and skipped the Mac job, so there is no second native sample and no after-change
iOS runtime.

Web Jest is not a current CI suite. Source `it`/`test` count: 828 before, 823
after. Jest was not executed here. The shared-motion job on run 49727731602
took 49s and was not re-run; this change does not touch those tests.

The 12 failures present on both before runs are this machine, not the deletion:
FFmpeg 6.1.1 does not print the `pts_time` line the frame-evidence test reads;
back-to-back writes keep the same `st_mtime_ns` (20 of 20 probes); a sticker
fixture's mean color is about 8 channels off a tolerance of 3; nine slide-post
worker tests refuse `nova_test` unless `CI`, `GITHUB_ACTIONS`, and
`GITHUB_REPOSITORY` are set; generated-media tests skip because
`nova_generated_test` does not exist. One more test,
`test_all_users_scope_still_requires_recorded_eligibility`, passed both before
runs and hit the 30s timeout on both after runs. Alone, with the timeout raised,
it passed in 56.85s. The diff does not touch it. It pages the whole
request-following table, which this database filled up across the earlier full runs.

## Second pass (2026-12-17)

Same machine and the same runner script. Before is still the `main` baseline
above (collected 57,270, median wall 1919s), recorded before any deletion on
this PR. After is this branch once the second-pass deletions are in.

API after, two runs, identical counts: 57,260 collected; 57,078 passed; 14
failed; 104 skipped; 64 xfailed; 24 subtests passed. Wall clock 2196s and 2252s,
median 2224s. Per-shard wall medians: 322.5s, 302.0s, 317.0s, 354.5s, 612.5s,
315.5s.

The seven deleted API tests account for the drop from 57,267 collected (after
the first pass) to 57,260. The median wall is higher than the `main` baseline.
The added minutes are in shard 4's process wall (589s and 636s) while that
shard's pytest phase stayed about 5 minutes (305s and 321s). This database has
been filled by the earlier full runs. Deleting seven fast tests does not add
that time.

Thirteen of the fourteen failures are the same on both second-pass runs: the
twelve environment failures from the baseline, plus the request-following 30s
timeout. The fourteenth failure was a different undo test each run
(`test_undo_puts_back_exactly_what_the_creator_had[orientation]`, then
`test_u1_undo_gives_the_card_back_once[transition-editor]`). Both logged
`kria_turn_lease_lost` with the lease already expired by about 270–300 seconds.
Run alone, those cases passed: 19 tests in 10.88s. The diff does not touch them.

The five edited API files passed on their own: 289 tests in 30.51s. No web or
iOS test changed in this pass, so those source counts stay 823 and 5,354.
Native iOS still cannot run here.

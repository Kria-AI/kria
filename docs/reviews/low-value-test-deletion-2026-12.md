# Low-value test deletion (2026-12-16)

The suite is too large to pair every remaining test with a bug, so the remaining
tests are grouped by the behavior they protect. A test stayed when a specific
bug could be named. A test was deleted only when its assertions were a version
literal, a copy or label pin, a "does not throw", or a duplicate of a stronger
test of the same path. Mixed tests were kept whole. Nothing was rewritten.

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

### Empty groups

No test was deleted as a snapshot, a was-it-called assertion, an over-mocked
test, or a "no nameable bug" leftover. Call-count tests that stayed are ones
where the call is the bug: the wrong renderer ran, Gemini ran on a cache hit,
or a kill switch still took the new path.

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

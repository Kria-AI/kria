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

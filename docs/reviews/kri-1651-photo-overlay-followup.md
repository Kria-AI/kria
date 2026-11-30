# KRI-1651: montage photo overlay follow-up (synthetic replay)

## Request and observable acceptance

The reported request was that uploaded photos appear on top of the video footage, never as cuts between videos. The approved plan repeated that request but the reported output contained 18 videos and nine photos as 27 serial cuts and no overlay track. A scoped editor request then could not correct placement. This is a paraphrase of the delegated incident, not a customer transcript. No original media, project, or transcript was accessed.

Expected:
- A confirmed overlay requirement is represented independently of the prose in the brief and approval. The selected photos occupy an editable timed picture layer with underlying video visible; they are not added to the primary timeline.
- An intentional sequence of photos and unspecified placement keep their original montage behavior.
- With a closed capability or insufficient eligible base footage, do not promise overlays or silently insert fullscreen cuts. Do not silently generate a new edit in response to a scoped correction.
- A scoped repair uses the existing photo identities, preserves the base video source windows and music, and does not discard existing supported layers. New timed cards use their pinned generation. Moving/resizing the card, saving and reopening retain its source identity and placement.

## Boundaries and test results

The lost requirement was the untyped style note: the montage planner treated each photo as another primary item even when the approved prose said it was overlaid. The recipe compiler then saw only a serial timeline; the editor had no operation to repair the lane. Bind the choice into the brief, check capability at approval, allocate cards within video windows, check source and placement in the rendered variant, and expose a scoped native edit operation and separately persisted card lane. No new model calls or feature flags.

Offline fixture evidence, with scripted model transport and no paid calls:

| Case | Test path / outcome |
| --- | --- |
| 18 video / 9 photo incident shape; exact photo identities off the main track | `tests/pipeline/test_unified_montage.py` |
| Main Creator parse → brief → worker → native recipe, pinned non-fullscreen cards over the base | `tests/tasks/test_phone_timed_cards_dispatch.py::test_unified_photo_overlay_pins_every_requested_image_as_a_nonfullscreen_card` passed |
| Receipt rejects identical photo in wrong lane, wrong photo identity, wrong time, or fullscreen cover; accepts deliberate sequence only when sequence is requested | `tests/kria/test_photo_placement.py` |
| EN/TR, revised choice, unknown or named photo, closed lane, no fit, existing card intervals | `tests/kria/test_photo_placement.py` |
| Shared editor chat with a model-authored typed brief plus empty scripted copilot operations → scoped proposal → real native recipe commit → save geometry → reopen; direct model op also succeeds, but words alone authorize nothing; main video and audio unchanged; source URL signed for pinned generation | `tests/services/test_photo_timeline_duration.py::test_overlay_placement_shared_chat_saves_and_reopens_actual_native_recipe` (red control: words alone previously mutated the requested placement; structured authorization now required) |

Run from the repository worktree:
```sh
bash scripts/check-api.sh test tests/agents/test_main_creator_user_song.py tests/kria/test_plan_review.py tests/kria/test_photo_placement.py tests/pipeline/test_unified_montage.py tests/tasks/test_phone_timed_cards_dispatch.py tests/services/test_photo_timeline_duration.py tests/services/test_kria_editor_ops.py tests/services/test_kria_editor_guided_timeline.py tests/routes/test_phone_guided_photo_order_commit.py -q
```

Result: 245 passed on the initial base; 306 passed after rebasing and adding the prompt-hash and plan-review scope guards, 49 warnings (deprecation warnings), local scratch database. The window scheduler capacity tests also failed before the scheduler was implemented and then passed. The prompt hashes changed only for brief-on and the editor cross-lane operation is not allowed in a single-section plan review. The free prompt replay and vocabulary checks passed 408 tests (four deprecation warnings):

```sh
bash scripts/check-api.sh test tests/evals/test_main_creator_evals.py tests/evals/test_edit_copilot_evals.py tests/agents/test_brief_extractor.py tests/agents/test_prompt_vocab_drift.py -q
```

Native evidence: a local iPhone simulator XCTest executed with a generated blue AVFoundation video, red PNG and synthesized tone only. `RenderedOriginalClockTests/testTimedPhotoCardKeepsBaseVisibleInPreviewAndExport` passed: red card and blue base both present in active preview and exported frame, blue base outside card window, exported audio track present. The test attaches its generated MP4 in the local XCResult. The first timed editor roundtrip assertion compared stale in-memory raw fields rather than persisted values. The final rerun passed both native tests (2 executed, 0 failures). The second run exercised the session body-move, position and scale controls, isolated dirty section, and serialized reopen. The extracted MP4 was inspected at 0.1 s (blue base only) and 0.7 s (red card over blue base); ffprobe confirmed 1080x1920 H.264 video at 1.92 s and AAC audio at 1.919 s. Local XCResult: `.dev/photo-overlay-ios-final.xcresult`, with the synthetic MP4 attachment. No media is checked into git. The native checks are in journey `kri-1651-montage-photo-timeline` and can run with:

```sh
xcodebuild test -project src/apps/ios/Kria.xcodeproj -scheme Kria \
  -destination 'platform=iOS Simulator,name=iPhone 17 Pro' \
  -parallel-testing-enabled NO -skipPackagePluginValidation \
  -only-testing:KriaTests/NativeEditorFixtureTests/testTimedPhotoCardsStaySeparateFromGenericOverlaysAcrossSaveAndReopen \
  -only-testing:KriaTests/RenderedOriginalClockTests/testTimedPhotoCardKeepsBaseVisibleInPreviewAndExport
```

After rebasing onto main at `55b4e5fc5a`, the unmodified upstream creative-layout files called the nonexistent `NativeSfxFormat.clock`. The isolated rebuild was blocked by that compile error. A disposable local-only formatter shim (not committed, removed after verification) enabled a four-test run of both new tests plus upstream extended-photo-hold and mixed-montage ordering/export controls: 4 passed, 0 failures. Shim-run XCResult: `.dev/photo-overlay-ios-rebased-shim.xcresult`. At that tested revision, the clean rebased head still needed native CI when main compiled.

Use an available iPhone simulator destination rather than changing real devices or accounts. The test is not a reproduction against original footage, does not prove every visual layout or an actual live model response, and the backend commit plus native document/export fixture are separate synthetic tests rather than one authenticated device-to-server session.

## Failure modes for KRI-1651

- Explicit placement without typed model fact -> no mutation or invented requirement; model-authored fact retained | covered by test_photo_placement_is_only_authorized_by_the_model_fact
- Requested photo is a primary cut, wrong source or fullscreen cover -> receipt not met | covered by test_render_receipt_rejects_sequential_photo_with_matching_identity
- Intentional photo sequence -> keep serial photo moments | covered by test_explicit_photo_sequence_stays_on_the_primary_timeline_and_records_no_overlay_ids
- No room or closed lane -> no false approval, no implicit recreate | covered by test_photo_window_scheduler_refuses_when_no_safe_room and test_draft_does_not_promise_overlay_when_native_lane_is_closed
- Scoped editor request has a model-authored placement fact but receives no copilot operations -> corrective proposal with pinned image, unchanged video and music | covered by test_overlay_placement_shared_chat_saves_and_reopens_actual_native_recipe
- Overlay editor persistence or compositor flattens to a serial cut -> separate lane, dirty section and real preview/export pixels | covered by testTimedPhotoCardsStaySeparateFromGenericOverlaysAcrossSaveAndReopen and testTimedPhotoCardKeepsBaseVisibleInPreviewAndExport

## Scope and remaining gaps

KRI-1651 follow-up; separate from #2576 creative layout and KRI-1653 generated visual sets. Uses the existing verified phone timed-card lane and source binding; no rollout, cloud renderer change, live model, or production work. Room is finite: the planner refuses when selected photos will not fit over video rather than inventing new footage. Broader user-specific phrasing, voiceover/non-unified montage creation, physical iPhone Save against a running server, and production rollout remain unverified. Review must not treat a passing receipt or a single red/blue export as evidence about the original customer's footage.


## Hosted contract and rollout-closed repair

The first PR CI run on `b6fe70e031` exposed three local red controls: the insert-clips and speaker-opening flag-off prompt byte guards, and the generated runtime contract snapshot. The new placement paragraph had changed the shared base prompt irrespective of capability; it now appears only on a guided montage without recorded voiceover whose resolved manifest offers the existing timed-card lane. Both Main Creator and the narrow editor brief extractor use that same decision. The disabled shared prompt bytes, including all frozen hashes, are unchanged from main. Model-authored closed-lane requirements still receive an honest refusal; wording alone does not mint placement.

The generated contract now adds only the optional, maximum-100-row `phone_timed_cards` lane to the editor Save and inherited turn-state contracts. The checked runtime tools JSON, generated TypeScript type and native OpenAPI projections were generated together and independently diffed; the separate mobile fixture did not change. This is a generated shared contract update, not a web-editor feature. The schema test distinguishes omitted (no mutation) from empty (clear), validates row shape and the cap, while the earlier shared-chat compiler test proves the actual pinned-source Save and reopen.

Reproduced the exact three hosted failures before changing code; the new prompt gating test also failed with the instruction appearing when the lane was closed. The focused suite (both unchanged flag-off guards and adjacent tests) passed 181 tests. The final run including free Main Creator, editor, and prompt vocabulary replays passed 564 tests; `app.cli.kria_contracts --check` verified all generated projections.

```sh
bash scripts/check-api.sh test tests/kria/test_insert_clip_planner.py tests/kria/test_speaker_background_chat.py tests/kria/test_golden_replay.py tests/kria/test_photo_placement.py tests/agents/test_main_creator_user_song.py tests/agents/test_brief_extractor.py tests/tasks/test_phone_timed_cards_dispatch.py tests/evals/test_main_creator_evals.py tests/evals/test_edit_copilot_evals.py tests/agents/test_prompt_vocab_drift.py -q
cd src/apps/api
STORAGE_BUCKET=nova-test DATABASE_URL="$(cat ../../../.dev/test-db-url)" .venv/bin/python -m app.cli.kria_contracts --check
```

After generating the native OpenAPI projection, the local iPhone simulator run was repeated with the exact independently owned #2588 patch (`33d9cb0093ae0b650a11ca0bf54a0042daa7ae10`) applied temporarily to the worktree. All four overlay and sequential-photo tests passed (0 failures); the attached synthetic export was 1080x1920 H.264 with non-silent AAC. Result bundle: `.dev/photo-overlay-ios-exact-clock.xcresult`. The exact patch was reversed after the run and is not in this PR. At that tested revision, the clean branch still depended on that fix being on its build base.


## Second hosted guard repair

CI at `0c979f7346` reported the KRI-667 meaning-from-words guard, untranslated copy provenance and Turkish catalog drift, a locally defined frame-rate constant, and incomplete Save-lane coverage and acknowledgement fixtures. Removed the semantic regex path entirely; the model now owns the typed placement fact and rebuild/edit scope. A single current typed placement can produce the native editor conversion even if the copilot omitted its operation; a direct editor conversation must emit the structured conversion operation. A family-gated copilot fragment teaches that operation and reads the snapshot's offered counts. Gate-closed prompts do not include it.

Red controls: the same untyped creator wording previously minted a brief fact and moved the photos; both tests now reject the untyped path. The direct editor prompt test originally failed because the offer count was not presented to the model. The synthetic shared-chat test parses a model-authored brief fact, exercises both the direct model op and typed repair, and compiles, Saves, reopens and changes geometry only on that pinned layer. No guard baselines were changed to exempt semantic regexes. The editor prompt version intentionally bumps for the new gated fragment; scoped replay fixtures retain their recorded payloads and update only version metadata.

The scheduler and timing tolerances now use the shared editor clock (`MOTION_FPS`, `FRAME_S`). New copy uses literal `say()` catalog calls, recorded in the routed-pair provenance fixture and generated catalog. The named route-core Save test exercises capability, create, preserve-on-omission, update, reopen and explicit clear, while preserving the primary video, music and text. The two existing acknowledgement tests now include the new unmodified lane as false. This test is not an authenticated HTTP Save.

Local focused checks: 344 tests passed (KRI-667, shared frame-rate, copilot parser and scope, actual Save lane, typed brief/recipe replay), and 624 passed (previous flag-off/contract guards, free prompt replays, and unified montage planner). No paid or production calls.

Repeated all four native tests after the structured-intent repair, again with exact #2588 applied temporarily and reversed. Four passed, zero failed. The attached 1080x1920 synthetic MP4 still shows the red photo over the visible blue base with non-silent AAC; result bundle `.dev/photo-overlay-ios-structured-clock.xcresult`. No dependency files are part of the PR.

All three hosted copy guards passed locally, including the git-history creator-contract replay and Turkish generated-catalog and runtime `say()` checks. The 11 new English/Turkish literals are harvested and registered in the actual routed-pair list. The next hosted run on `d0b3eed32e` exposed the German completeness requirement: all 11 keys were missing, and runtime English fallback was not sufficient. Added concise German translations preserving scope and placeholders, without changing any existing catalog entries. Reproduced the exact completeness failure before the edit and checked that all 11 resolve through the real German `say()` path without fallback. The full completeness and copy-contract suite passed 19 tests with git-history checks required, and the generated Kria/mobile/OpenAPI contracts still match.

## Clean-head verification after the independent iOS repair merged

Refreshed the isolated branch onto main `4640e11601662697a12916e9a9dc8310ba993ee2`, which includes #2589 (`cd0c2a03f0832a54c4f2027130b15f4a8f794378`). Git range-diff matched all four original patches exactly; the independent formatter fix is not part of the PR diff. Tested runtime revision: `99e44eee5cd1d5cfbb83799c9644fe604a2ddc46`; no temporary dependency patch or local formatter shim was present. The following focused suite passed 987 tests (49 deprecation warnings), using the local scratch database and scripted provider transport only. All three generated runtime/mobile/OpenAPI contract projections matched.

```sh
NOVA_REQUIRE_GIT_HISTORY=1 bash scripts/check-api.sh test tests/kria/test_photo_placement.py tests/kria/test_kri667_no_new_intent_regexes.py tests/test_editor_limits_single_source.py tests/services/test_photo_timeline_duration.py tests/tasks/test_phone_timed_cards_dispatch.py tests/pipeline/test_unified_montage.py tests/agents/test_editor_ops_v2.py tests/test_edit_copilot.py tests/evals/test_plan_review_scope_eval.py tests/routes/test_editor_capability_save_matrix.py::test_every_editor_section_is_saved_by_a_row_or_a_named_suite tests/routes/test_editor_commit.py::test_happy_path_persists_all_sections_and_kicks_once tests/routes/test_editor_commit.py::test_narrated_caption_commit_persists_cues_and_reburns_caption_task tests/routes/test_editor_commit.py::test_phone_timed_cards_save_reopen_update_and_clear_native_recipe tests/kria/test_copy_completeness.py tests/kria/test_copy_catalog.py tests/kria/test_golden_replay.py tests/kria/test_insert_clip_planner.py tests/kria/test_speaker_background_chat.py tests/agents/test_main_creator_user_song.py tests/agents/test_brief_extractor.py tests/evals/test_main_creator_evals.py tests/evals/test_edit_copilot_evals.py tests/agents/test_prompt_vocab_drift.py -q
```

Clean native build and all four iPhone 17 Pro simulator tests passed, zero skipped or failed:

```sh
bash scripts/ios/generate-project.sh
xcodebuild test -project src/apps/ios/Kria.xcodeproj -scheme Kria \
  -destination 'platform=iOS Simulator,name=iPhone 17 Pro' \
  -parallel-testing-enabled NO -skipPackagePluginValidation \
  -only-testing:KriaTests/NativeEditorFixtureTests/testTimedPhotoCardsStaySeparateFromGenericOverlaysAcrossSaveAndReopen \
  -only-testing:KriaTests/RenderedOriginalClockTests/testTimedPhotoCardKeepsBaseVisibleInPreviewAndExport \
  -only-testing:KriaTests/RenderedOriginalClockTests/testExtendedPhotoHoldReopensAndExportsEveryFrameBeforeVideo \
  -only-testing:KriaTests/RenderedOriginalClockTests/testMixedMontagePhotoQuickCutReordersReopensAndExportsSixFrames
```

The result bundle is `.dev/photo-overlay-ios-clean-refreshed.xcresult`. Its attached MP4 uses disposable generated footage only. The native frame assertions verified the blue source remains visible beside the red card while active and without the card outside its window, in both the preview and export. The media probe measured 1080x1920 H.264 at 1.92 s, AAC at 1.918937 s, and audio mean/max levels of -17.1/-13.8 dB. The separate native Save/reopen fixture and both sequential-photo controls passed. This supersedes the earlier shim-based build caveat and verifies synthetic export fidelity, not original incident fulfillment or one authenticated physical-phone session. Production rollout remains unverified.

## Timed gesture baseline regression

Hosted iPhone validation at `571e4ffc91ed40e00c9e064abb33c27e58debe1c` (PR head `f16bd831a4dc03ce48d0173d20cc5983a0846d79`, [job](https://github.com/Kria-AI/kria/actions/runs/46324289181/job/141540501793)) built but failed the two existing `NativeEditorMediaViewTests` for repeated media-overlay drags and return to origin. This was not shared-main drift: both unmodified tests passed on its exact base `6d5c63cfa3559340bebda3466017444ccf12e53e` (local result `.dev/photo-overlay-exact-base-control.xcresult`). A rebase onto that base preserved all five existing patches by range-diff and matched the reconstructed hosted merge tree.

The new dual-lane lookup in `timedBounds(_:in:)` read the session's live document rather than the supplied gesture baseline. Each drag sample already copied the baseline for its write, so the mismatched read accumulated deltas. A final zero delta did not restore the baseline and left Undo and dirty state changed. The fix uses the same explicit document for lookup as for mutation, keeping the live accessor for inspectors and the existing lane-selection order.

Kept both generic-overlay tests unchanged. Strengthened the timed-photo fixture before the fix to cover repeated trim and body drag, return to origin, clean/Undo state, isolated lane persistence, and exact reopened bounds. On the rebased uncorrected source all three tests failed (15 assertions; `.dev/photo-overlay-timed-baseline-red.xcresult`). On clean runtime revision `992f4cd5194e10b996216754b509d73609b8363a`, all 34 selected tests passed, none skipped, including the full media-view and editor-fixture suites and the three native overlay/sequential-photo export controls. Local result: `.dev/photo-overlay-timed-baseline-fixed-full.xcresult`.

The first broader local run passed the relevant gesture and export tests but hit an unrelated existing XCTest observer registration exception in `testURLProtocolSupportCapturesAccountFreeAPIRequests`. The rerun adds an existing main-actor availability test before the full fixture suite, so its shared test observer initializes on the main thread. The URLProtocol test also passed in the rerun; no test was skipped or altered for the harness failure.

```sh
bash scripts/ios/generate-project.sh
xcodebuild test -project src/apps/ios/Kria.xcodeproj -scheme Kria \\
  -destination 'platform=iOS Simulator,name=iPhone 17 Pro' \\
  -parallel-testing-enabled NO -skipPackagePluginValidation \\
  -only-testing:KriaTests/NativeEditorAvailabilityTests/testUnavailablePlanIsNotReportedAsAnUnsavedEditConflict \\
  -only-testing:KriaTests/NativeEditorMediaViewTests \\
  -only-testing:KriaTests/NativeEditorFixtureTests \\
  -only-testing:KriaTests/RenderedOriginalClockTests/testTimedPhotoCardKeepsBaseVisibleInPreviewAndExport \\
  -only-testing:KriaTests/RenderedOriginalClockTests/testExtendedPhotoHoldReopensAndExportsEveryFrameBeforeVideo \\
  -only-testing:KriaTests/RenderedOriginalClockTests/testMixedMontagePhotoQuickCutReordersReopensAndExportsSixFrames
NOVA_REQUIRE_GIT_HISTORY=1 bash scripts/check-api.sh test tests/kria/test_editor_capability_parity.py tests/test_editor_limits_single_source.py tests/kria/test_kri667_no_new_intent_regexes.py tests/routes/test_editor_capability_save_matrix.py::test_every_editor_section_is_saved_by_a_row_or_a_named_suite -q
python3 -m unittest discover -s scripts/ios/tests -v
python3 scripts/ios/localization.py check
python3 scripts/ios/localization.py scan
```

The 109 focused API tests, 151 iOS orchestration tests, localization, and all three generated contract checks passed. Export fidelity remains verified on disposable local media only; no customer data or provider calls were used. The new hosted run is still required.

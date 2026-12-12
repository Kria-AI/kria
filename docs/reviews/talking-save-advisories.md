# Talking Save and render advisories

The affected iPhone Save returned `unsupported_phone_edit` because the render contract could not find the confirmed title. A retained draft had three title lines with a shared visible interval but slightly different timing. A local replay of that draft's title matched after the verifier change. The original rejected HTTP payload was not retained, so this does not prove every field in that request.

A regression through `prepare_editor_commit` reproduced the same 422 with synthetic title words and the retained timing pattern. The fixed path saved the title and saved it again after a caption change. The negative controls reject missing words, reversed lines, and lines with no shared visible interval.

A separate database-backed Save test injected a phone compiler failure after admission. The edit persisted, reopened, and started rendering on retry. It did not test the production account or physical iPhone.

The iPhone recipe and spoken-montage checks now record supported creative mismatches as advisories. The finished reply can disclose the uncertainty. Hidden-footage, source-identity, and revision checks remain enforced. Device responses omit the requested duration limit so the phone does not stop an export for that quality constraint. Other creation and preparation failures remain outside this change.

## Remaining audit

- Initial phone dispatch still refuses unresolved requirements, a required recording that is missing, or soundtrack combinations that the selected renderer cannot combine. These are separate from the recipe-quality checks changed here. A fallback and clear disclosure need to be designed and verified before claiming that all creative refusals are gone.
- The advisory wrapper handles the identified field paths, not every contract error. For example, a doubled soundtrack or missing required voice can still stop recipe verification. Sound-toggle candidate selection also uses the strict verifier to choose a compatible sound plan. It is not itself the final render gate.
- A newly returned phone request no longer carries a quality duration limit. An older request already cached on a phone can still have that limit, and the native coordinator can treat an over-limit cached output as needing attention. This change does not migrate those cached requests.
- A Save admitted to the version-2 editor keeps its draft when the compiler raises a handled preparation error. Validation, ownership, revision, capability, and failures outside that compiler boundary may still block earlier; this is not a guarantee that every failed operation has a recoverable draft.
- A phone export can still need attention if media is missing, the recipe is unsupported, or local rendering fails. Network and background interruptions have resumable paths. A file cannot be reported as saved until it exists and has been published; retaining the edit and making retry reliable are separate requirements.
- Advisory messages are included in the finished generation reply. This audit did not establish an equivalent visible notice for every editor Save flow.

The source and footage-visibility checks protect which media may appear, and revision checks prevent an old render from replacing a newer edit. They remain enforced. No end-to-end production or physical-device test has verified the remaining cases above.

Local checks:

- `bash scripts/check-api.sh test tests/integration/test_durable_editor_save.py tests/pipeline/test_editor_render_window_intent.py tests/pipeline/test_editor_frame_padding.py tests/routes/test_phone_editor_commit.py tests/routes/test_phone_subtitled_editor_commit.py tests/routes/test_phone_narrated_editor_commit.py tests/services/test_device_render_contract.py tests/services/test_phone_speech_montage_job.py tests/services/test_phone_voice_behind_footage_job.py tests/services/test_creator_composition_verifier.py tests/kria/test_m2_hidden_part_replay.py tests/integration/test_actual_export_completion.py tests/routes/test_device_render.py tests/services/test_intro_styles_contract.py tests/routes/test_intro_styles_e2e.py -q --tb=short`: 537 passed against an isolated PostgreSQL database, before the device-response duration change.
- `bash scripts/check-api.sh test tests/routes/test_device_render.py tests/services/test_strict_export_duration.py tests/integration/test_actual_export_completion.py tests/services/test_phone_voice_behind_footage_job.py -q --tb=short`: 211 passed and one skipped after the device-response change.
- `swift test --package-path src/apps/ios/Packages/KriaMediaEngine --filter PortableTextTests/testIndependentTextAppearsOnlyInsideItsWindowInPreviewAndExport`: one native export test passed. This is a generic macOS test, not the affected iPhone export.

No production deployment or affected-project Save succeeded with this change. The wider no-failure policy, device replay, and rollout remain open.

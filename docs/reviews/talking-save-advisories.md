# Talking Save and render advisories

The affected iPhone Save returned `unsupported_phone_edit` because the render contract could not find the confirmed title. A retained draft had three title lines with a shared visible interval but slightly different timing. A local replay of that draft's title matched after the verifier change. The original rejected HTTP payload was not retained, so this does not prove every field in that request.

A regression through `prepare_editor_commit` reproduced the same 422 with synthetic title words and the retained timing pattern. The fixed path saved the title and saved it again after a caption change. The negative controls reject missing words, reversed lines, and lines with no shared visible interval.

A separate database-backed Save test injected a phone compiler failure after admission. The edit persisted, reopened, and started rendering on retry. It did not test the production account or physical iPhone.

The iPhone recipe and spoken-montage checks now record supported creative mismatches as advisories. The finished reply can disclose the uncertainty. Hidden-footage, source-identity, and revision checks remain enforced. Device responses omit the requested duration limit so the phone does not stop an export for that quality constraint. Other creation and preparation failures remain outside this change.

Local checks:

- `bash scripts/check-api.sh test tests/integration/test_durable_editor_save.py tests/pipeline/test_editor_render_window_intent.py tests/pipeline/test_editor_frame_padding.py tests/routes/test_phone_editor_commit.py tests/routes/test_phone_subtitled_editor_commit.py tests/routes/test_phone_narrated_editor_commit.py tests/services/test_device_render_contract.py tests/services/test_phone_speech_montage_job.py tests/services/test_phone_voice_behind_footage_job.py tests/services/test_creator_composition_verifier.py tests/kria/test_m2_hidden_part_replay.py tests/integration/test_actual_export_completion.py tests/routes/test_device_render.py tests/services/test_intro_styles_contract.py tests/routes/test_intro_styles_e2e.py -q --tb=short`: 537 passed against an isolated PostgreSQL database, before the device-response duration change.
- `bash scripts/check-api.sh test tests/routes/test_device_render.py tests/services/test_strict_export_duration.py tests/integration/test_actual_export_completion.py tests/services/test_phone_voice_behind_footage_job.py -q --tb=short`: 211 passed and one skipped after the device-response change.
- `swift test --package-path src/apps/ios/Packages/KriaMediaEngine --filter PortableTextTests/testIndependentTextAppearsOnlyInsideItsWindowInPreviewAndExport`: one native export test passed. This is a generic macOS test, not the affected iPhone export.

No production deployment or affected-project Save succeeded with this change. The wider no-failure policy, device replay, and rollout remain open.

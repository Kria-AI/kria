# Native creative montage layouts

Related foundation: [KRI-1231, editable split-screen video](https://linear.app/kria/issue/KRI-1231/build-editable-split-screen-videos). This is a new feature, not a replay of a production incident.

## Acceptance

- A guided-story montage offers one short, footage-grounded idea: three stacked bands, white staggered postcards, or a dark contact sheet whose chosen cell goes full screen for the final third. The contact-sheet reveal is a cut, not a zoom animation.
- The card is advisory. The rule looks for three nearby occurrences with the same approved story topic plus stored visual or location evidence. No model chooses the layout. Preview uses the project's native composition and plays only the proposed interval, with bounded Play, Pause, and Replay. Dismiss does not create an edit or an Undo step. Apply creates one ordinary undoable edit.
- The first track remains the original anchor. Referenced side-panel footage is silent; unrelated clips and absolute-time audio and overlay lanes keep their clocks. The layout uses normal editor slots, not a baked insert.
- The panel controls expose selection and order, postcard position and reveal choice. The ordinary Split member tools remain available. Either boundary can return or reclaim a full-screen piece of the same anchor. A start cannot move into an unrelated preceding clip. The section controls refuse a change that would run outside a source, erase a panel edit, or move footage outside the section.
- Save preserves the presentation with the section and member slots. Older clients cannot read or overwrite the new wire presentations; a non-styled three-way split keeps the existing recipe shape.

## Reproduce locally

From the API directory, use the test environment and run:

```sh
pytest -q tests/services/test_montage_layout_suggestions.py tests/kria/test_creative_montage_layouts.py tests/kria/test_editor_capability_parity.py tests/kria/test_split_screen.py tests/kria/test_split_blank_panel.py
```

The negative cases are real route/contract refusals: an ungrounded or incompatible occurrence does not earn a suggestion, an unrevealable panel cannot be committed, and a protocol-65 client without the new feature token cannot read or overwrite a saved creative presentation. The file `tests/services/test_montage_layout_suggestions.py` is relative to the API directory.

From the repository root, export synthetic panels via the real native compositor:

```sh
mkdir -p /tmp/kria-montage-layouts
KRIA_SPLIT_SCREEN_ARTIFACTS=/tmp/kria-montage-layouts swift test --package-path src/apps/ios/Packages/KriaMediaEngine --filter SplitScreenMediaParityTests
```

Inspect `postcards.mp4`, `contact-sheet.mp4` and `marked-crops-audio.mp4` in their run subdirectories. The test compares actual frames, not only recipe metadata, and samples audio. These are disposable synthetic clips, not rendered consumer footage.

On an iPhone simulator, generate the Xcode project and run the `NativeMontageLayoutProposalTests` and `NativeMontageLayoutUITests` suites. The UI fixture keeps all work on-device; its Save receipt uses the fixture persistence adapter. The separate API tests exercise real commit preparation and timeline readback. It is not an end-to-end networked client test.

## Exposure

No production project, live model call, or deployment is needed for this evidence. The new presentations require the existing native parity allowlist, as well as a protocol-65 client explicitly advertising `montageLayouts`. No setting change is part of this patch. Physical hardware, live-traffic recommendation quality, and a direct simulator-to-server network round trip are outside the local evidence.

## Real Save replay and native export capture

The simulator checks both section boundaries, panel order and styling, Undo/Redo, and Save/reopen. The contact preview proof seeks to a nonzero interval and inspects the video surface before and after the reveal. The normal offline UI suite uses the fixture receipt.

For deeper local evidence, run the same UI suite with `TEST_RUNNER_KRIA_MONTAGE_EVIDENCE=1` on a disposable simulator. The app writes each synthetic Save request into its Documents folder. Copy those requests out of the simulator after testing.

On a migrated scratch PostgreSQL database, point `KRIA_MONTAGE_EVIDENCE` at that folder and run:

```sh
pytest -q tests/integration/test_durable_editor_save.py -k native_http
```

This submits the captured request through the real mobile-auth endpoint, reads the saved database draft and device recipe, and saves the reopened state again. The fixture names the original occurrences and maps the generation token and the still’s source index to the scratch catalog. The authored placements, timing, and section are unchanged. It never pre-registers generated layout fragments. New fragments use deterministic UUIDs scoped to their section, which the existing stale-slot guard admits without any server exemption. The Contact Sheet presentation uses the same canonical token in the editor timeline and device render recipe. The local replay is not a direct simulator-to-server network session. The package test exports those database-saved recipes with the native AVFoundation exporter, lab fixture media, and the bundled font:

```sh
KRIA_MONTAGE_EVIDENCE=/path/to/requests \
KRIA_MONTAGE_FONT_DIRECTORY="$PWD/src/apps/api/assets/fonts" \
swift test --package-path src/apps/ios/Packages/KriaMediaEngine \
  --filter SplitScreenMediaParityTests/testExportCapturedMontageSavedRecipes
```

The optional simulator Photos receipt test uses both `TEST_RUNNER_KRIA_MONTAGE_EVIDENCE=1` and `TEST_RUNNER_KRIA_MONTAGE_PHOTOS_EXPORT=1` to distinguish a fresh source export from preview-file reuse.

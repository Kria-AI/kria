# Scene editor verification

The project inspection was read-only. The saved edit held five photos and two
fullscreen video cards. Its generated scenes had one, two or three editable
fields. No fixed three-line requirement applied.

## Regression checks

Before the fix, the server returned an empty-word error for a cleared line and
refused to replace a scene displayed over the take. The iPhone replay reset
the selected overlay to fullscreen and lost its size. It did not reproduce
the total loss of five photos reported on the creator's phone.

After the fix, 244 API checks passed with a local test database. They covered
word deletion, sibling edits, one remaining list row, overlay placement, card
style, initial scene placement, chat and designer replays. The original scene
remained available. No paid design calls ran.

On an iPhone 17 Pro simulator, 74 editor and scene checks, two UI flows and
two playback checks passed. Two consecutive replacements kept all five photo
records, their exact timings and the overlay scale. The editor waited through
a three-second pause for an explicit Save. The Turkish flow corrected a
refused edit, cleared a line, saved, reopened and checked the remaining text.
The video overlay test checked movement, scale, zoom and rotation in the
reopened editor document. Localization check and scan passed.

The results do not establish that an app update has reached the creator or
that every concurrent timeline edit will merge. Version numbers reflect the
current library's creation order within a title.

## Native export

The 79th simulator check, SceneChangeExportUITests, exported both edits.
The frame check and visual review confirmed the new title in the first file
and the replacement design in the second, both between 3 and 7 seconds.
Frames just outside that window retained the underlying footage. The earlier
title and earlier design both failed to match the new frames as expected.
The prompt replacement used the deterministic big_number fixture.

Run `scripts/ios/generated-scene-render-e2e.py prepare --mode change --scene comparison --words 'nodes.0.text=Rent or buy in Porto?' --out "$TEST_RUNNER_KRIA_E2E_DIR"`
with the API Python environment. Run the Kria scheme with
`-only-testing:KriaUITests/SceneChangeExportUITests` on the simulator with
that same directory, then run `scripts/ios/generated-scene-render-e2e.py check --out "$TEST_RUNNER_KRIA_E2E_DIR"`.
Review the resulting check/report.json and check/montage.png.

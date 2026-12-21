# Editor

The editor is the screen where a creator plays the cut and opens tools along the bottom rail: Text, Captions, Visuals, and Sounds. Reorder, Background, Draw, and Split appear only when that edit allows them.

## Sub-features

- `editor-preview` shows the video preview.
- `editor-rail` shows the tool rail, including Captions and Visuals.
- `editor-captions` and `editor-visuals` are the panels those tools open. The same drive continues into [Captions and visuals](./ios-captions-visuals.md).

## How to get to it (user POV)

- From a ready chat, choose Open editor.
- Or open a finished video from the project list and switch to Editor.
- The tool rail sits on top of the timeline. Captions and Visuals are buttons on that rail.

Opening a real project needs a signed-in account and a job the API can load. The offline stand-in is the Debug editor host (`-ui-testing-editor`) with the caption and source-text fixtures.

## Driving it with verify-kria

Preconditions:

- `ios-doctor` reports `doctor_ok=1`.
- The drive uses the editor fixture. It does not open a server project, save, or export.

- **Preview and rail.** `ios-drive editor` launches with `-ui-testing-editor`, `-ui-testing-editor-caption-visuals`, and `-ui-testing-editor-source-text`. Wait for `native-editor-preview` and `native-editor-tool-captions`. Shot `01-editor.png` shows the preview and the rail.
- **Captions and visuals.** The same command continues with those tools. Shots `02-captions.png` and `03-visuals.png` are that proof. See [Captions and visuals](./ios-captions-visuals.md).
- **Proof.** `evidence/editor/result.txt` has `verdict=passed` and the note names the fixture. `journey.mp4` shows the preview before either tool is opened, then each panel.

## Gotchas

- The fixture composes `NativeEditorView` with bundled preview media. A passed drive did not download a render or write a file to Photos.
- `native-editor-tool-rail` sits on a marker because the glass surface corrupts ancestor accessibility frames. Tap the tool buttons (`native-editor-tool-captions`, `native-editor-tool-visuals`), not the rail container.
- Open editor from a real chat needs a ready video. The sign-in drive stops on workspace recovery and never reaches this button.
- Save (`native-editor-save`) and export (`native-editor-export`) talk to the session and, for a device render, to the media engine. This drive does not tap them.

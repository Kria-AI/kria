# Captions and visuals

Captions and Visuals are tools on the editor rail. Captions lists the lines and a Style tab. Visuals is where photos, cards, and looks are added on top of the cut.

## Sub-features

- `captions-open` opens Captions and shows the Style tab.
- `visuals-open` closes Captions and shows the visuals panel (`visuals-tools` or `visuals-add-sources`).

## How to get to it (user POV)

- In the editor, choose Captions on the tool rail.
- The panel shows an Edit side and a Style tab.
- Choose Done, then choose Visuals.
- The visuals panel shows the current layered media, or a control to add sources.

The offline stand-in uses the same editor fixture as [Editor](./ios-editor.md).

## Driving it with verify-kria

Preconditions:

- `ios-doctor` reports `doctor_ok=1`.
- `ios-drive editor` is this journey. There is not a second command. The captions and visuals shots are `02` and `03` in `evidence/editor/`.

- **Captions.** After the preview shot, tap `native-editor-tool-captions`. Wait for `native-editor-captions-tab-Style`. Shot `02-captions.png` shows that tab.
- **Visuals.** Tap `native-editor-captions-done`, then `native-editor-tool-visuals`. Wait until `visuals-tools` or `visuals-add-sources` exists. Shot `03-visuals.png`.
- **Proof.** Both shots and `journey.mp4` are in `evidence/editor/`. `result.txt` covers this journey and the editor preview together. The note still says the editor is a fixture.

## Gotchas

- Do not report captions as verified from the preview shot alone. The Style tab has to be on screen.
- The glass tool rail can report a bad hit frame. Tap the tool's own identifier.
- Caption line editing (one line open, keyboard up) is a deeper path. This drive stops at the Style tab. It does not change caption text or prove a save.
- Visuals on a phone-rendered edit can hide tools the cloud editor shows. The fixture's `visuals-add-sources` path is the one this launch uses when `visuals-tools` is not already visible.
- A real visuals edit needs the account's footage and, for generated looks, the API. This drive does not generate anything.

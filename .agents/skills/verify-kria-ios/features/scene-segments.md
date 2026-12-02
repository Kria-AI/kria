# Scenes as their own segment in the editor

## Sub-features

A phone Talking take paused for a scene (KRI-1715/KRI-1737): the scene plays full
screen and silent while the take holds, then the take resumes at the second it
stopped. The scene's row is locked (no drag, trim, remove, restyle) and Undo of
the chat draft that added it closes its gap. Source is
`Kria/Core/NativeEditorSources.swift` (`NativePhoneTalkingSource`),
`Kria/Core/NativeEditorRenderCompiler.swift` and
`Tests/KriaUITests/NativeSceneSegmentUITests.swift` under `src/apps/ios/`.

## How to get to it (user POV)

In a Talking video's chat, ask Kria for a scene as its own part (or pick a scene
idea that says it plays on its own). Open the editor: the scene sits on the
timeline, the video is longer by its length, and Undo takes it out again.

## Driving it with XCUITest

Run the helper's `drive scene-segments`. The test opens the editor fixture
(`-ui-testing-editor-scene-segments`), which stages two chat drafts: an opening
scene and one between her first two sentences. It must observe both rows, the
preview showing each scene and the take between them (screenshots plus colour
checks), no trim handle or remove action on a row, a drag that moves nothing,
and each Undo removing one row and shortening the video by its scene.

## Gotchas

The fixture stands in for the server's draft (its rows and rippled captions) and
plays two bundled clips as the scenes. The real engine export of a server-placed
pause, and the same edit's live preview exported, are
`scripts/ios/generated-scene-render-e2e.py --mode segment` with
`DeviceMontageRenderE2ETests` and `SceneSegmentPreviewE2ETests`.

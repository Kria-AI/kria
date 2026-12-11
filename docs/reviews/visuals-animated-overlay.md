# Animated scenes in Visuals

A creator reported that choosing **Animated scene** opened ordinary chat and left them
unable to add the result to their video. The old control prefixed the chat draft and
opened the conversation. It had no way to return an asset to the editor.

## Reproduce on iPhone

Run `OverlayChatUITests/testPreviewAnimatedOverlayBeforeAddingItInVisuals` with the
Kria scheme. The test opens a video, then chooses **Visuals → Create with Kria →
Animated scene**. The old build failed with
`XCTAssertTrue failed - Animated scene must keep its own prompt in Visuals`.

On the fixed build, the prompt opened over the editor. A fixture supplied the video
asset for “Draw a rising sun”. The preview opened before the timeline changed.
Closing it kept the asset in the library. Reopening and tapping **Add to video**
selected the placement. A single Undo returned it to the library.

## Check the result

- The scene route test in `test_scene_set_backend.py` replayed transparent and
  explicit-background designs. Repeated requests returned the same asset, changed
  input with the same event ID was rejected, and the draft stayed untouched.
- `SceneChangeExportUITests` opened a placed scene from chat. It showed the existing
  scene controls without a second Add button. Both edited versions saved and exported.
  The comparison used a synthetic take and known designs in a 3–7 second window.
  Frames at 2.93 and 7.07 seconds showed the take. Frames at 3.07, 5, and 6.93
  seconds showed the expected design. The second design left the take visible.
- Reproduce the export with `scripts/ios/generated-scene-render-e2e.py prepare --mode
  change --scene comparison --words 'nodes.0.text=Rent or buy in Porto?' --transparent
  --out DIR`. Set `TEST_RUNNER_KRIA_E2E_DIR` to that absolute directory for the UI
  test, then run the script with `check --out DIR`.

The simulator used recorded or synthetic inputs and the native video engine.
These checks do not assess a paid model's interpretation of a new prompt or a
production account's saved video.

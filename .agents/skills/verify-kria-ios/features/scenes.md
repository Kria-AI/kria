# Scene cards in chat

## Sub-features

Scene ideas offered after a video is ready, an edited idea prompt, an own
prompt, the four-scene cap, making, retry, a relaunch mid-making, Undo and
"Not now". A made scene's pencil menu (Edit prompt, Try again, Edit words), the
same menu in the editor's Visuals panel for a selected scene card, and Undo of a
change (KRI-1713). The picture notice on the ideas card, the pick's `pictures: true`
and a made scene's pictures and missing-picture note (KRI-1738). Source is `Kria/Features/SceneSetCards.swift`,
`Kria/Core/SceneSetCoordinator.swift` and
`Tests/KriaUITests/SceneChatUITests.swift` under `src/apps/ios/`.

## How to get to it (user POV)

Open Kria, start a chat, attach footage and create the video. When it is
ready, Kria offers scene ideas in the chat. Tick ideas, edit one with the
pencil, describe your own, then make them.

## Driving it with XCUITest

Run the helper's `drive scenes`. It runs every test in `SceneChatUITests`.
They must observe the ideas card, an edited idea and an own prompt made once
each, Undo taking out one scene, the cap, a retried failure and a relaunch
that finishes the scene still being made, then each change of a made scene:
one new version per change, Undo bringing the earlier scene back, a 409 while
another change is in flight, a refused Turkish word at its field, words an
older scene cannot edit, a relaunch that finishes the change in flight, and the
editor's menu. For pictures: the notice above the confirm with its price, a pick
that agrees (`[pictures yes]` in the title), a set offering none that shows no
notice and sends no yes (`[pictures no]`), and a missing picture's note on a row
that is still added. Read the result bundle and screenshots.

## Gotchas

The fixture server (`SceneSetUITestFixture`) stands in for the scene routes.
It renders no scene and places nothing in the editor's timeline, so this pass
proves the iPhone cards and their routes only, not a made scene in the video.
The editor test uses the editor fixture with `KRIA_EDITOR_SCENE_CARD`; the new
file playing in the preview is proven by `NativeEditorSessionTests`.

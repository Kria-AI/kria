# Scene cards in chat

## Sub-features

Scene ideas offered after a video is ready, an edited idea prompt, an own
prompt, the four-scene cap, making, retry, a relaunch mid-making, Undo and
"Not now". Source is `Kria/Features/SceneSetCards.swift`,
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
that finishes the scene still being made. Read the result bundle and
screenshots.

## Gotchas

The fixture server (`SceneSetUITestFixture`) stands in for the scene routes.
It renders no scene and places nothing in the editor's timeline. The real
backend is not wired yet (KRI-1723), so this pass proves the iPhone cards
only, not a made scene in the video.

# Creation

Creation is a new chat. The creator opens projects, starts a chat, picks a format, and types what the video should be. The formats on this app are Montage, Voiceover, Talk to camera, and Slider. Lip-sync appears only when the server advertises it.

## Sub-features

- `creation-projects` opens the project drawer.
- `creation-new` starts a chat from New chat.
- `creation-format` enables the format cards and selects Montage.
- `creation-compose` types a direction into Message Kria without sending it.

## How to get to it (user POV)

- Open projects from the menu at the top left.
- Choose New chat.
- On "What are we making?", choose Montage.
- Type in the composer.

A signed-in creator does this against the API. Without an account and a reachable API, the same screens are the Debug chat fixture (`-ui-testing-chat`, `KRIA_CHAT_CREATION_FLOW=v2`).

## Driving it with verify-kria

Preconditions:

- `ios-doctor` reports `doctor_ok=1`.
- This drive is the fixture path. It does not use the local-account session from sign-in, and it does not prove a live render.

- **Workspace.** `ios-drive creation` launches with `-ui-testing-chat`. Wait for the label Open projects. Shot `01-workspace.png`.
- **New chat.** Tap `workspace-menu-toggle`. Wait until `drawer-new-chat` is enabled. Shot `02-projects.png`. Tap `drawer-new-chat`.
- **Formats.** Wait for "What are we making?". Shot `03-formats.png` shows the carousel (`format-carousel`) including `format-montage`.
- **Choose Montage.** Wait until `format-montage` is enabled, then tap it. The transcript contains "make a montage". Shot `04-montage.png`.
- **Type.** Type `Beach day montage` into the field labeled Message Kria. Do not tap Send. Shot `05-typed.png` shows the typed words still in the composer.
- **Proof.** `evidence/creation/result.txt` has `verdict=passed` and `note=` names the fixture. The video shows the drawer, the format tap, and the typed composer.

## Gotchas

- Format cards ignore taps while they are still loading. Wait until `format-montage` is enabled. An early tap is dropped.
- The fixture intercepts HTTP. A passed creation drive did not upload footage, call a model, or render a video.
- Reaching this screen through Continue with local account stops at "Secure sign-in storage is unavailable." on the unsigned simulator build. See `ios-sign-in.md`. Do not substitute the fixture result for that signed-in path.
- There is no Template format. See [Template mode](./ios-template-mode.md).
- Sending the typed line starts a fixture turn. This drive stops before Send so the proof is the composer text, not a fake generated video.

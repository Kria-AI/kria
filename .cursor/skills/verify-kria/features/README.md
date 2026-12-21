# Kria verification map

This directory is the maintained source for verifying Kria. The primary surface is the iPhone app. Read this index, then use the matching feature file. One convenient screen is not a substitute for the others.

## Baseline preconditions

- iOS: from the repo root, `bash .cursor/skills/verify-kria/scripts/verify-kria ios-launch`, then `ios-doctor`. Require `simulator_state=Booted`, `app_installed=yes`, `simulator_owner=verify-kria`, and `doctor_ok=1`.
- Drive only the simulator this run created. Its name starts with `verify-kria-`. The UDID is the `simulator=` line from launch, not a simulator that was already on the Mac.
- Web, when the journey is the public site: `bash .cursor/skills/verify-kria/scripts/verify-kria launch`, then `doctor`. Require `web_http=200`, `web_title=present`, and `web_port_owner` matching the recorded pid group.
- Full web mode (API, worker, scratch database) is required for admin music. Web-only mode is enough for the public landing pages.

## Driving conventions

- Start every recipe from the launch baseline unless its preconditions say otherwise.
- On iOS, prefer accessibility identifiers, then accessibility labels. The helper is `verify-kria ios-drive <journey>`.
- On the web, prefer ARIA roles and accessible names. The helper is `verify-kria drive <feature>`.
- Treat `verdict=unreachable` as a failed user journey for that feature. Do not mark it passed because a different screen loaded.
- A Debug fixture (`-ui-testing-chat`, `-ui-testing-editor`) is the repo's offline stand-in. Report it as a fixture. It is not a live render.
- Keep evidence. Cleanup must not delete `.dev/verify-kria/runs/<run-id>/evidence/`.

## Proof and skip reporting

- Capture the user action and the resulting state, not only the final screen.
- iOS proof includes `simctl` screenshots, an accessibility dump, `result.txt`, and `journey.mp4`.
- Web UI proof includes an ARIA snapshot and a screenshot that shows the Kria wordmark or the page heading.
- HTTP proof includes the URL, status code, and saved body.
- A health JSON body is process proof, not feature proof.
- When a model key, worker, database, or signed-in account is missing, name that precondition. Do not swap in a test-only endpoint and call it the production path.

## Feature entry contract

Each feature file has an H1, one opening paragraph, then exactly these H2 sections: `Sub-features`, `How to get to it (user POV)`, `Driving it with verify-kria`, `Gotchas`.

## Features

- [Sign in](./ios-sign-in.md) covers the iPhone sign-in screen, the email sheet, and the Debug local account. On an unsigned simulator build the local account stops at the Keychain error, so AI consent is not reached.
- [Creation](./ios-creation.md) covers a new chat and the format carousel (Montage, Voiceover, Talk to camera, Slider).
- [Template mode](./ios-template-mode.md) covers the missing iOS template creator and the removed public web page.
- [Music and song order](./ios-music.md) covers the song-order card and what beat-sync still requires.
- [Editor](./ios-editor.md) covers the editor preview and tool rail.
- [Captions and visuals](./ios-captions-visuals.md) covers the Captions and Visuals tools.
- [Landing](./landing.md) covers the public home page, hero playback, and the legal and support URLs.
- [Admin music](./admin-music.md) covers the operator music library at `/admin/music`.
- [Chat-first creation (web)](./chat-first-creation.md) covers `/plan`, which this web tree does not serve.
- [Template mode (web)](./template-mode.md) covers the removed public template creator and the admin template dashboard.
- [Music beat-sync (web)](./music-beat-sync.md) covers the removed public `/music` gallery and what a beat-sync proof still requires.

`/output-review` is a public route and is not mapped yet.

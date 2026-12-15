# Kria verification map

This directory is the maintained source for verifying Kria surfaces a Linux VM can open. Read this index, then use the matching feature file. One convenient URL is not a substitute for the others.

## Baseline preconditions

- Launch with `bash .cursor/skills/verify-kria/scripts/verify-kria launch` from the repo root.
- Run `bash .cursor/skills/verify-kria/scripts/verify-kria doctor` and require `web_http=200`, `web_title=present`, and `web_port_owner` matching the recorded pid group.
- Drive only a run this verification session started. The web URL is the `web=` line from launch, not a guessed `localhost:3000`.
- Full mode (API, worker, scratch database) is required for admin music. Web-only mode is enough for the public landing pages. Doctor prints `api=not-started` and the missing pieces when full mode did not start.
- The iPhone app is not part of this map. Creating a video, dropping clips on a template, and picking a song in the gallery happen in `src/apps/ios`.

## Driving conventions

- Start every recipe from the launch baseline unless its preconditions say otherwise.
- Prefer ARIA roles and accessible names over CSS selectors or coordinates.
- Run browser and HTTP probes through `verify-kria drive <feature>`.
- Treat a `verdict=unreachable` result as a failed user journey. Do not mark the feature passed because a different page loaded.
- Keep evidence. Cleanup must not delete `.dev/verify-kria/runs/<run-id>/evidence/`.

## Proof and skip reporting

- Capture the user action and the resulting state, not only the final screen.
- UI proof includes an ARIA snapshot and a screenshot that shows the Kria wordmark or the page heading.
- HTTP proof includes the URL, status code, and saved body.
- A health JSON body is process proof, not feature proof.
- Record `verdict=passed` or `verdict=unreachable` in the feature's evidence directory.
- When a model key, worker, or database is missing, name that precondition. Do not swap in a test-only endpoint.

## Feature entry contract

Each feature file has an H1, one opening paragraph, then exactly these H2 sections: `Sub-features`, `How to get to it (user POV)`, `Driving it with verify-kria`, `Gotchas`.

## Features

- [Landing](./landing.md) covers the public home page, hero playback, and the legal and support URLs.
- [Admin music](./admin-music.md) covers the operator music library at `/admin/music`.
- [Chat-first creation](./chat-first-creation.md) covers `/plan`, which this web tree does not serve.
- [Template mode](./template-mode.md) covers the removed public template creator and the admin template dashboard.
- [Music beat-sync](./music-beat-sync.md) covers the removed public `/music` gallery and what a beat-sync proof still requires.

`/output-review` is a public route and is not mapped yet.

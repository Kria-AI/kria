---
name: verify-kria
description: "Build the Kria iOS app and drive it in a dedicated iOS Simulator the way a creator does, capturing simctl screenshots and video. Use before calling iOS work done, or when asked to prove sign-in, creation, the editor, captions, or visuals. Web and API checks remain for the public site."
---

# Verify Kria

The primary surface is the native iPhone app in `src/apps/ios` (SwiftUI, AVFoundation, iOS 18 target, XcodeGen). On a Mac with Xcode, drive that app in a simulator this skill creates. Capture proof under `.dev/verify-kria/runs/<run-id>/evidence/`. Read `features/README.md`, then follow the feature file.

`make ios-verify` is the repo's unit and UI regression (`scripts/ios/verify.sh`). It is not this harness. This skill also does not replace `.claude/skills/verify-kria-turns` or `.agents/skills/verify-kria-ios`.

The Next.js app in `src/apps/web` is the public site. Its launch and drives are below, under Web. Creator flows that used to be web pages are not served there (KRI-1398).

## iOS launch

From the repo root, on macOS:

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria ios-launch
```

The helper:

1. Creates a simulator named `verify-kria-<run-id>` (iPhone 17, iOS 26.5 runtime `com.apple.CoreSimulator.SimRuntime.iOS-26-5`). It never boots, erases, or deletes any other simulator.
2. Runs `xcodegen generate` in `src/apps/ios`, then `xcodebuild` Debug for that simulator with `CODE_SIGNING_ALLOWED=NO`. Derived data is `<run>/derived`, not `~/Library/Developer/Xcode/DerivedData` and not `src/apps/ios/.derived-data`. The helper does not re-sign the app. An unsigned simulator binary launches. Adding entitlements, `get-task-allow`, or this Mac's `com.kria.app.dev` development profile makes launchd refuse the spawn (POSIX 163).
3. Installs `com.kria.app.dev` (from `Config/Development.xcconfig`) and launches it with no `-ui-testing-*` arguments.

Ready means the simulator state is `Booted`, `simctl get_app_container` finds the app, and `ios-doctor` prints `doctor_ok=1`. A booted device with no installed app is not ready. The first cold launch shows Sign in (`Continue with Google`, `Sign in with Apple`, `Sign in with email`). Debug builds also show `Continue with local account` because `DEV_AUTH` is on. That button tries to write a Keychain session and does not call the API. On this unsigned simulator build the write fails and the screen says "Secure sign-in storage is unavailable."

Needs Xcode, the iOS 26.5 simulator runtime, and XcodeGen (`xcodegen` on `PATH`, typically `/opt/homebrew/bin/xcodegen`). No Apple team. The build is the long step. Logs: `.dev/verify-kria/runs/<run-id>/logs/build.log`.

If launch fails after the simulator exists, shut it down with `ios-cleanup` so it is not left booted.

## iOS side by side

Two iOS runs can coexist only as two `verify-kria-*` simulators, each with its own derived data and its own installed app. Do not point both at one UDID: install and launch would replace each other's app.

Do not run two `ios-launch` builds in the same checkout at once. Both generate `src/apps/ios/Kria.xcodeproj` and compile the same sources. After each run has its own booted simulator and its own `Kria.app`, their drives can overlap.

An iOS run can sit beside a web `launch` or `scripts/dev-auto.sh`. They do not share ports, databases, or simulators. Cleanup of one does not signal the other.

Never `simctl erase` or `simctl delete` a device whose name does not start with `verify-kria-`. Never kill Simulator, `xcodebuild`, or SpringBoard by process name. Cleanup deletes only the UDID recorded in that run's `meta.env`.

## iOS doctor

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria ios-doctor
bash .cursor/skills/verify-kria/scripts/verify-kria ios-doctor <run-id>
```

Doctor is read-only. It checks the recorded device is booted, its name starts with `verify-kria-`, the app is installed, `status=ready`, and prints `app_running`. Exit 1 means this instance is not worth driving. Run it before the first drive and again after any surprising failure. A drive relaunches the app; `app_running=no` alone is not a failure if the device is booted and the app is installed.

`bash .cursor/skills/verify-kria/scripts/verify-kria doctor` dispatches here when the current run is an iOS run.

## iOS drive

Drives use an XCUITest harness in `ios-harness/` (generated with XcodeGen, not part of `Kria.xcodeproj`). It launches `com.kria.app.dev` by bundle id and taps accessibility identifiers. The test bundle is an iOS simulator process, so it cannot spawn `simctl`. Each shot step writes `<journey>/.shot-request`. The helper, on the Mac, runs `xcrun simctl io <udid> screenshot` for that name and records the whole drive with `xcrun simctl io <udid> recordVideo`.

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria ios-drive sign-in
bash .cursor/skills/verify-kria/scripts/verify-kria ios-drive creation
bash .cursor/skills/verify-kria/scripts/verify-kria ios-drive template-mode
bash .cursor/skills/verify-kria/scripts/verify-kria ios-drive music
bash .cursor/skills/verify-kria/scripts/verify-kria ios-drive editor
```

`sign-in` reinstalls the app first, then drives the real Sign in screen (no `-ui-testing-*` flag): email field, cancel, then Continue with local account. The expected end on this build is the sentence "Secure sign-in storage is unavailable." `result.txt` then has `verdict=blocked`. That proves the providers and the email sheet. It does not prove consent or a workspace. Consent (`ai-consent-toggle`) appears only after the Keychain write succeeds, which this unsigned build cannot do. Google, Apple, and the email submit still need a reachable API and a real account.

`creation`, `template-mode`, `music`, and `editor` launch Debug with the repo's fixture arguments (`-ui-testing-chat` or `-ui-testing-editor`). Those screens are the real SwiftUI views with HTTP intercepted. They do not prove a live render, a signed-in production account, or beat detection. Say so when you report them.

Stable handles:

- Sign in: `signin.google`, `signin.apple`, `signin.email`, `signin.email.field`, `signin.email.cancel`, `signin.local`, `ai-consent-toggle`, `ai-consent-continue`
- Creation: `workspace-menu-toggle` (Open projects), `drawer-new-chat`, `format-carousel`, `format-montage`, `format-narrated`, `format-talking_to_camera`, `format-slides`, composer label `Message Kria`
- Song order fixture: `song-order-card` after Send clips, with `KRIA_CHAT_FIXTURE_MEDIA=1` and `KRIA_CHAT_SONG_ORDER=list`
- Editor: `native-editor-preview`, `native-editor-tool-captions`, `native-editor-captions-tab-Style`, `native-editor-captions-done`, `native-editor-tool-visuals`, `visuals-tools` or `visuals-add-sources`

There is no Template card and no `format-template` identifier. `ios-drive template-mode` records `verdict=unreachable` when that absence holds. Exit 0 there means the absence was recorded, not that template mode works.

Journey scripts live in `scripts/journeys/*.json`. The harness reads `<run>/current-drive.json`.

## iOS evidence

Proof for a drive is `<run>/evidence/<journey>/`:

- `result.txt` with `verdict=`
- `drive.log`
- numbered `.png` screenshots from `xcrun simctl io <udid> screenshot` and a matching `.a11y.txt` dump
- `journey.mp4` from `xcrun simctl io <udid> recordVideo --codec=h264`

Doctor writes `<run>/evidence/doctor.txt`.

A screenshot of the final screen is not enough. Sign-in keeps the typed email shot and the providers shot after cancel. Creation keeps the format carousel and the composer after the text is typed. Editor keeps the preview, the captions panel, and the visuals panel.

Do not call a fixture journey a production render. Do not call the song-order card beat detection. Do not call workspace recovery a created video.

## iOS cleanup

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria ios-cleanup
bash .cursor/skills/verify-kria/scripts/verify-kria ios-cleanup <run-id>
```

Cleanup sends SIGINT to the `simctl recordVideo` process this run started, terminates the app, shuts down that simulator, and deletes it only after the name still starts with `verify-kria-`. It deletes that run's `derived` and `drive-derived` directories. It does not delete `evidence/` or the logs. After cleanup, the screenshots, `result.txt`, and `journey.mp4` must still be at the evidence path doctor printed.

`cleanup` and `cleanup --all` use the same iOS teardown when `SURFACE=ios`. They still only signal pid groups recorded for web runs.

## iOS helpers

The only supported entry is the executable helper:

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria ios-launch
bash .cursor/skills/verify-kria/scripts/verify-kria ios-doctor
bash .cursor/skills/verify-kria/scripts/verify-kria ios-drive sign-in
bash .cursor/skills/verify-kria/scripts/verify-kria ios-cleanup
bash .cursor/skills/verify-kria/scripts/verify-kria ios-runs
```

`ios-drive` sources `scripts/ios.sh`, generates `ios-harness/KriaSimDrive.xcodeproj` if it is missing, and runs `DriveUITests/testDrive`. Do not hand-edit `src/apps/ios/Kria.xcodeproj` or the generated harness project.

## Web launch

From the repo root:

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria launch
```

The helper picks a free web port starting at `4310` and a free API port starting at `8410`. It records the run in `.dev/verify-kria/runs/<run-id>/` and writes that id to `.dev/verify-kria/current`.

**Full mode** starts a scratch Postgres database, runs `alembic upgrade head`, starts uvicorn without `--reload`, starts one Celery worker, then starts `npm run dev`. It uses filesystem storage (`STORAGE_PROVIDER=local`, `E2E_FIXTURES=true`) and a run-scoped admin token. It does not read or write the repo-root `.env`, and it does not call `scripts/dev-auto.sh`.

Full mode needs all of:

- `src/apps/web/node_modules` (`npm ci` in `src/apps/web`)
- `src/apps/api/.venv` with the project installed. On Linux, install CPU torch before the project deps so pip does not pull CUDA: `pip install 'torch>=2.4,<3' 'torchvision<1' --index-url https://download.pytorch.org/whl/cpu`, then `pip install -e '.[dev]'` from `src/apps/api`. System packages the API imports at boot include `ffmpeg` with the libass `subtitles` filter, `libmagic1`, `libgl1`, `libegl1`, and `libheif1`.
- Postgres on `127.0.0.1:5432` and permission to `CREATE DATABASE` as the `postgres` user (`sudo -u postgres psql`)
- Redis on `127.0.0.1:6379`

`GEMINI_API_KEY` and `OPENAI_API_KEY` are not required to serve pages, `GET /health`, or an empty admin music list. They are required for clip analysis, chat turns, and song classification. URL ingest also needs `yt-dlp` and, for YouTube, cookies (`YTDLP_COOKIES_PATH`). Export those in the shell before `launch` if the journey needs them. The helper does not invent model credentials.

**Web-only mode** starts Next.js when any full-mode requirement is missing, or when `VERIFY_KRIA_WEB_ONLY=1`. The log line `api=not-started reason=...` is the blocker list. Web-only is enough for the landing feature. It is not enough for admin music or any API mutation.

Ready means `GET /` returns 200 and the HTML title contains `short-form content` (`Kria — AI video editor for short-form content`). In full mode, ready also means `GET /health` returned `{"status":"ok"}` before the web process started. A database port that accepts TCP while migrations are still running is not ready; launch waits on `alembic upgrade head`.

`scripts/dev-auto.sh` is the human dev entrypoint. Do not use it for verification. It kills the checkout's `.dev/pids` and shares `DATABASE_URL` plus the worktree Celery namespace from `scripts/dev-namespace.sh`.

## Web side by side

Two web verification runs can run in one checkout. Each `launch` allocates its own ports, run directory, scratch database, local storage directory, and `NOVA_CELERY_QUEUE_NAMESPACE` (`verify-<run-id>`). Redis may be shared because the namespace prefixes queue keys. Postgres may not: never point two runs at one database.

A web verification run can sit beside `dev-auto.sh` only when the ports differ (the helper avoids a busy port) and the runs do not share the developer's database or `NOVA_CELERY_QUEUE_NAMESPACE`. Two `dev-auto.sh` processes in the same checkout cannot. The script kills the previous pid file, and both would use one database and one namespace.

Do not kill a process because its name is `node`, `next`, `uvicorn`, or `celery`. Web cleanup signals only the pid groups that web run recorded.

## Web doctor

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria doctor
bash .cursor/skills/verify-kria/scripts/verify-kria doctor <run-id>
```

When the current run is a web run, doctor checks the recorded web pid is alive, that the listener on the web port belongs to that process group, and that `GET /` is 200 with the Kria title. In full mode it also checks the API pid, `GET /health`, and the worker pid. In web-only mode it prints `api=not-started` and the reason, and still exits 0 when the web checks pass.

## Web drive

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria drive landing
bash .cursor/skills/verify-kria/scripts/verify-kria drive admin-music
bash .cursor/skills/verify-kria/scripts/verify-kria drive chat-first
bash .cursor/skills/verify-kria/scripts/verify-kria drive template-mode
bash .cursor/skills/verify-kria/scripts/verify-kria drive music
```

Browser drives use Playwright from `src/apps/web/node_modules` (`npx playwright install chromium` once per machine). Viewport is 1440×900. The landing drive forces `prefers-reduced-motion: no-preference` because the hero play control is `display: none` under reduced motion.

Stable handles:

- Landing heading: `Kria turns the moments in your camera roll into finished short-form videos.`
- Landing control: `Pause hero reel` after muted autoplay, then `Play hero reel`. If autoplay is blocked the first control is `Play hero reel`. Wait until the name matches `video.paused` before clicking.
- Legal pages by URL, because the landing footer is not rendered (`SHOW_FOLLOWUP_SECTIONS` is false): `/privacy` heading `Privacy Policy`, `/terms` heading `Terms of Service`, `/support` heading `Kria iPhone support`
- Admin basic auth realm `Kria Admin`, then heading `Kria Admin`, textbox placeholder `Admin token`, button `Sign In`
- Admin nav `Music` → heading `Music Tracks`, buttons `Upload file` and `From URL`, empty copy `No tracks yet.`

`/plan`, `/music`, and `/templates` have no `page.tsx` in this tree (KRI-1398; `src/apps/web/src/components/Header.tsx`). Those drives record HTTP 404 and `verdict=unreachable`. That is not a pass for creation, templates, or the music gallery. Drive those creator surfaces with `ios-drive`.

Playwright's own `e2e/` project still waits on `http://localhost:4310/dev-qa/clips` and matches specs that are not in the tree. Do not use `npm run e2e` as this harness.

## Web evidence

Web proof lives in `.dev/verify-kria/runs/<run-id>/evidence/` (gitignored). A passing UI drive writes:

- an action screenshot and a resulting-state screenshot
- an ARIA snapshot (`.aria.txt`)
- `drive.log` with the checks
- a `.webm` of the browser session

Doctor writes `evidence/doctor.txt`. Unreachable routes write `evidence/<feature>/result.txt` and `body.html`.

Exercise the real page. Do not call an internal setter or a test-only endpoint and call that the journey. `GET /health` proves the API process, not a user flow. An empty `Music Tracks` list proves the operator page, not beat detection. Beat detection is proven only when a track leaves `pending` and shows a ready or failed status from the worker. Local storage and the dev-login flag are the repo's own local boundaries. A run that never had `GEMINI_API_KEY` did not exercise model calls; say so.

## Web cleanup

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup <run-id>
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup --all
```

Web cleanup signals the recorded process groups, drops a scratch database this run created, and deletes that run's local storage directory. It does not delete `evidence/` or the run log files.

Run cleanup after a failed launch too, so the next attempt does not inherit a live port or a booted `verify-kria-*` simulator.

## Helpers

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria ios-launch
bash .cursor/skills/verify-kria/scripts/verify-kria ios-drive sign-in
bash .cursor/skills/verify-kria/scripts/verify-kria launch
bash .cursor/skills/verify-kria/scripts/verify-kria doctor
bash .cursor/skills/verify-kria/scripts/verify-kria drive landing
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup
bash .cursor/skills/verify-kria/scripts/verify-kria runs
```

`drive landing` calls `scripts/drive-landing.mjs`. `drive admin-music` calls `scripts/drive-admin-music.mjs`. Both read `VERIFY_KRIA_BASE_URL`, `VERIFY_KRIA_EVIDENCE`, and `VERIFY_KRIA_WEB_ROOT` from the run. Playwright resolves from `src/apps/web/node_modules`. iOS commands are implemented in `scripts/ios.sh`. Do not invent a second launcher.

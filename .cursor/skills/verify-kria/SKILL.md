---
name: verify-kria
description: "Drive the Kria web app and local API the way a user or operator does, and capture screenshots, video, and command output. Use before calling web or API work done, or when asked to prove landing, admin music, or that /plan, /music, and template creation are not on this web tree."
---

# Verify Kria

Drive the Next.js app in `src/apps/web` and, when local infra is present, the FastAPI app in `src/apps/api`. Capture proof under `.dev/verify-kria/<run-id>/evidence/`. Read `features/README.md` before a journey, then follow that feature file.

The iPhone app in `src/apps/ios` is out of scope on a Linux VM. It needs macOS, Xcode, and an iOS 18 simulator or device. `make ios-verify` is that path. This skill does not substitute for `.claude/skills/verify-kria-turns` or `.agents/skills/verify-kria-ios`.

## Launch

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

## Side by side

Two verification runs can run in one checkout. Each `launch` allocates its own ports, run directory, scratch database, local storage directory, and `NOVA_CELERY_QUEUE_NAMESPACE` (`verify-<run-id>`). Redis may be shared because the namespace prefixes queue keys. Postgres may not: never point two runs at one database.

A verification run can sit beside `dev-auto.sh` only when the ports differ (the helper avoids a busy port) and the runs do not share the developer's database or `NOVA_CELERY_QUEUE_NAMESPACE`. Two `dev-auto.sh` processes in the same checkout cannot. The script kills the previous pid file, and both would use one database and one namespace.

Do not kill a process because its name is `node`, `next`, `uvicorn`, or `celery`. Cleanup signals only the pid groups this run recorded.

## Doctor

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria doctor
bash .cursor/skills/verify-kria/scripts/verify-kria doctor <run-id>
```

Doctor is read-only. It checks the recorded web pid is alive, that the listener on the web port belongs to that process group, and that `GET /` is 200 with the Kria title. In full mode it also checks the API pid, `GET /health`, and the worker pid. In web-only mode it prints `api=not-started` and the reason, and still exits 0 when the web checks pass. Exit 1 means this instance is not worth driving. Run doctor before the first drive and again after any surprising failure.

## Drive

Prefer the helper. It doctors, then runs the feature script.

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

`/plan`, `/music`, and `/templates` have no `page.tsx` in this tree (KRI-1398; `src/apps/web/src/components/Header.tsx`). Those drives record HTTP 404 and `verdict=unreachable`. That is not a pass for creation, templates, or the music gallery. The iPhone app is the creator surface.

Playwright's own `e2e/` project still waits on `http://localhost:4310/dev-qa/clips` and matches specs that are not in the tree. Do not use `npm run e2e` as this harness.

## Evidence

Proof lives in `.dev/verify-kria/runs/<run-id>/evidence/` (gitignored). A passing UI drive writes:

- an action screenshot and a resulting-state screenshot
- an ARIA snapshot (`.aria.txt`)
- `drive.log` with the checks
- a `.webm` of the browser session

Doctor writes `evidence/doctor.txt`. Unreachable routes write `evidence/<feature>/result.txt` and `body.html`.

Exercise the real page. Do not call an internal setter or a test-only endpoint and call that the journey. `GET /health` proves the API process, not a user flow. An empty `Music Tracks` list proves the operator page, not beat detection. Beat detection is proven only when a track leaves `pending` and shows a ready or failed status from the worker. Local storage and the dev-login flag are the repo's own local boundaries. A run that never had `GEMINI_API_KEY` did not exercise model calls; say so.

## Cleanup

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup <run-id>
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup --all
```

Cleanup signals the recorded process groups, drops a scratch database this run created, and deletes that run's local storage directory. It does not delete `evidence/` or the run log files. After cleanup, the screenshots and `drive.log` must still be at the `evidence=` path doctor printed.

Run cleanup after a failed launch too, so the next attempt does not inherit a live port.

## Helpers

The helper is executable and is the only supported entry:

```bash
bash .cursor/skills/verify-kria/scripts/verify-kria launch
bash .cursor/skills/verify-kria/scripts/verify-kria doctor
bash .cursor/skills/verify-kria/scripts/verify-kria drive landing
bash .cursor/skills/verify-kria/scripts/verify-kria cleanup
bash .cursor/skills/verify-kria/scripts/verify-kria runs
```

`drive landing` calls `scripts/drive-landing.mjs`. `drive admin-music` calls `scripts/drive-admin-music.mjs`. Both read `VERIFY_KRIA_BASE_URL`, `VERIFY_KRIA_EVIDENCE`, and `VERIFY_KRIA_WEB_ROOT` from the run. Playwright resolves from `src/apps/web/node_modules`. Do not invent a second launcher.

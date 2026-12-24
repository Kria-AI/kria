# Admin music

Operators open the music library, see every track or an empty library, and switch between uploading a file and adding a YouTube or SoundCloud URL.

## Sub-features

- `admin-music-auth` asks for the admin token after HTTP basic auth.
- `admin-music-list` shows the track list or the empty library.
- `admin-music-url-form` reveals the URL field.
- `admin-music-beats` is the analysis result on a track. It is not exercised by the list drive.

## How to get to it (user POV)

- Open `/admin/music` and sign in.
- From any signed-in admin page, choose `Music` in the admin navigation.

## Driving it with verify-kria

Preconditions:

- `verify-kria doctor` reports `mode=full`, `api_health` containing `"status":"ok"`, and `worker_pid` alive.
- Launch created the scratch admin user, password, and token. They are in the run's `meta.env` as `ADMIN_USER`, `ADMIN_PASSWORD`, and `ADMIN_TOKEN`. The web `ADMIN_TOKEN` and the API `ADMIN_API_KEY` are the same value.
- An empty library is valid. Missing `GEMINI_API_KEY` does not block the list.

- **Sign in.** Open `/admin/music` with HTTP basic auth. Run `bash .cursor/skills/verify-kria/scripts/verify-kria drive admin-music`. A heading named `Kria Admin` and a field with placeholder `Admin token` appear. Evidence: `evidence/admin-music/auth-gate.png`.
- **Unlock.** Enter the run token and choose `Sign In`. The heading becomes `Music Tracks`.
- **List.** Wait until `Loading…` is gone. The page shows `No tracks yet.` or at least one link into `/admin/music/<id>`. An error such as `Failed to load tracks` or `Backend unavailable` fails the journey. Evidence: `list.png` and `list.aria.txt`.
- **URL form.** Choose `From URL`. A field with placeholder `YouTube or SoundCloud URL` appears. Evidence: `from-url.png`.
- **Proof.** `evidence/admin-music/drive.log` contains `verdict=passed` and `beat_analysis=not-exercised`.

## Gotchas

- Two gates: missing `ADMIN_BASIC_AUTH_USER` or `ADMIN_BASIC_AUTH_PASSWORD` returns 503 before the page. Wrong basic auth returns 401. The token form is a second check against `ADMIN_TOKEN`. The browser never sends that token to FastAPI; the Next proxy injects it as `X-Admin-Token`, and the API compares it to `ADMIN_API_KEY`.
- Next.js does not read the repo-root `.env`. The helper exports the run env into the Next process. A hand-started `npm run dev` that only has `src/apps/web/.env*` will 503 on `/admin`.
- Web-only mode cannot pass this feature. The drive writes `verdict=unreachable` and exits non-zero. Do not count the landing page as this journey.
- `Ingest via extension` needs the Kria Chrome extension. The server URL ingest needs `yt-dlp`. Neither is required to prove the list and the URL field.
- A track reaches `ready` or `failed` only after the worker runs beat detection. Listing `No tracks yet.` does not prove beat-sync. Uploading a file also needs the worker and local storage; a stuck `pending` or `analyzing` row is not `ready`.

# Music beat-sync

Beat-sync is the creator flow that picks a song and lands every cut on a detected beat. The public gallery at `/music` is not in this web tree. The operator library and the analysis worker are what a Linux VM can still reach.

## Sub-features

- `music-gallery` would open `/music` and list published tracks.
- `music-admin` opens the operator library. Follow [Admin music](./admin-music.md) for that drive.
- `music-analyze` moves one uploaded track to `ready` or `failed` and shows the analysis on the track page.

## How to get to it (user POV)

- A creator used to open `/music`, pick a song, and upload clips.
- An operator opens `/admin/music`, adds a file or a supported URL, and opens the track when analysis finishes.
- The iPhone app is the creator client. The song-order card is [Music and song order](./ios-music.md). Beat detection is still the worker described below.

## Driving it with verify-kria

Preconditions:

- `verify-kria doctor` reports `web_http=200` before the gallery probe.
- A beat-sync pass needs `mode=full`, a live worker, local or object storage, and an audio file the operator can upload. `GEMINI_API_KEY` is not required for beat detection. Song classification uses it and is allowed to fail without failing the track.
- An empty library fails `music-analyze`. Do not substitute the empty-state copy for a finished analysis.

- **Public gallery.** Go to `/music`. Run `bash .cursor/skills/verify-kria/scripts/verify-kria drive music`. The status is 404. Evidence: `evidence/music/result.txt` with `verdict=unreachable` and `http=404`, plus `body.html`.
- **Operator library.** Run `bash .cursor/skills/verify-kria/scripts/verify-kria drive admin-music` only in full mode. That proves the library UI. `drive.log` says `beat_analysis=not-exercised`.
- **Analysis.** Upload an audio file from `/admin/music` with `Upload & analyze`, open the new track, and wait until the status badge is `ready` or `failed`. `ready` with a visible beat or section band is the pass. A row stuck on `pending` or `analyzing` is a failure. This step has no helper script yet; record the screenshots beside the admin-music evidence and do not claim it from the list page.
- **Proof.** The gallery result file proves the public page is absent. Analysis proof is the track page after the worker finishes, not `GET /health` and not `No tracks yet.`

## Gotchas

- `src/apps/web` has no `music` page outside `/admin/music`. The public API prefix `/music-tracks` is not the gallery UI.
- URL ingest accepts only YouTube and SoundCloud and shells out to `yt-dlp`. A missing cookie file fails that path. Use a local audio file when cookies are absent.
- Two runs must not share a database or a Celery namespace, or one worker will consume the other's analysis job.
- Tracks with zero detected beats are marked `failed`. That is a completed analysis, not a stuck job.

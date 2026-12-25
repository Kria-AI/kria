# Template mode

Template mode is the flow where a person drops clips into a viral template and the service matches each clip to a slot. The public creator page is not in this web tree. Operators still have a template dashboard.

## Sub-features

- `template-public` would open the creator template flow.
- `template-dashboard` lists templates for an operator at `/admin`.
- `template-new` opens the new-template form at `/admin/templates/new`.

## How to get to it (user POV)

- A creator used to start template mode from the web app. There is no remaining public route; `/templates` is the probe this map uses.
- An operator opens `/admin` and sees the template dashboard, or chooses `New Template`.
- A creator on iPhone does not get a template chooser. Drive that absence with [Template mode](./ios-template-mode.md).

## Driving it with verify-kria

Preconditions:

- `verify-kria doctor` reports `web_http=200`.
- The public probe does not need the API. The operator dashboard needs `mode=full` and the same admin gates as admin music.

- **Public creator.** Go to `/templates`. Run `bash .cursor/skills/verify-kria/scripts/verify-kria drive template-mode`. The status is 404. Evidence: `evidence/template-mode/result.txt` with `verdict=unreachable` and `http=404`, plus `body.html`.
- **Operator dashboard.** This drive does not sign into `/admin`. When full mode is up, open `/admin` with the run's basic auth and admin token and expect the heading `Template Dashboard` and a link named `Debug jobs →`. Record that as a separate pass only after those elements are on screen. Do not copy the 404 result into that claim.
- **Proof.** The unreachable file is the proof for the public creator. It is not proof that clip-to-slot matching works.

## Gotchas

- There is no `src/apps/web/src/app/templates` page. Admin template screens live under `src/apps/web/src/app/admin`.
- `npm run e2e` still names a `desktop-editor` project and a `/dev-qa/clips` ready URL. Those specs are not the template journey.
- Matching clips to slots calls Gemini. An admin table that loads without `GEMINI_API_KEY` does not prove a match.
- A 404 here is the current web behavior, not a license to delete the operator dashboard from the map.

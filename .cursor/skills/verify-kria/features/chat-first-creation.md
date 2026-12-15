# Chat-first creation

Chat-first creation is the signed-in conversation where a person picks Montage, Narrated, or Talking, adds footage, and directs the edit. On this web tree that conversation is not served.

## Sub-features

- `plan-open` would open `/plan`.
- `plan-thread` would open `/plan/<thread id>`.
- `plan-direct` would resume an existing conversation from a direct link.

## How to get to it (user POV)

- Open `/plan` on the web app. Legacy `/create` links used to land here.
- On an iPhone, start a creation thread in the Kria app. Drive that with [Creation](./ios-creation.md).

## Driving it with verify-kria

Preconditions:

- `verify-kria doctor` reports `web_http=200` for the same run.
- Web-only mode is enough to observe the missing page. A database and dev-login session are not a substitute for a page that is not in the tree.

- **Open the conversation.** Go to `/plan`. Run `bash .cursor/skills/verify-kria/scripts/verify-kria drive chat-first`. The response status is 404. Evidence: `evidence/chat-first/result.txt` with `verdict=unreachable` and `http=404`, plus `body.html`.
- **Proof.** The result file names the URL that was requested. A 200 from `/` or a JSON payload from the API is not this proof.

## Gotchas

- `src/apps/web/src/app` has no `plan` page. `Header.tsx` states the web editor was removed (KRI-1398) and that creation happens in the iPhone app. Docs that still call `/plan` the canonical browser workspace describe a surface this checkout does not build.
- Exit 0 from this drive means the absence was recorded. It does not mean a person created a video. Do not weaken the journey into a landing-page check.
- If the status is anything other than 404, the command exits non-zero. The map is then stale and needs a real drive of whatever page came back.
- API routes under creation threads still exist. Calling them without the iPhone UI skips the user path.
- `ALLOW_DEV_LOGIN` and `INTERNAL_API_KEY` only matter once a web session page exists again.

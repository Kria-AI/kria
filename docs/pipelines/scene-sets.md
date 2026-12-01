# Scene sets in the chat thread (KRI-1709, Generated scenes step 5)

A scene set is one offer of full-screen animated scenes in a creator's chat: up to four text-only
ideas, the creator's pick (which ideas, an edited prompt for any, prompts of their own), then the
scenes made one by one, each placed as a reversible draft with Undo. Nothing is rendered or spent
until the creator picks. State and events copy `overlay_set` (`docs/pipelines/kria-agent-runtime.md`,
"Overlay generation on the thread"): the whole set in every event, ids as idempotency keys, retry on
failure, a relaunch repeats the make route.

Code: `app/kria/scene_set.py` (state, phases, rules), `app/routes/scene_sets.py` (routes),
`app/kria/scene_backend.py` (the seam), `app/services/scene_set_open.py` + `app/tasks/scene_sets.py`
(the server opens a set). Guard: `tests/routes/test_scene_thread_events.py` (its docstring is the
failure list), real routes on real Postgres with a recorder for the backend.

## Gate (dark by default)

`GENERATED_SCENES_ENABLED` (kill switch) AND `GENERATED_SCENES_USER_IDS` (JSON list; empty admits
nobody, `["*"]` every account), both default off and defined once, with the scene asset (KRI-1706, `generated_scenes_for` is the one
allowlist check). Also required: a scene backend registered
(`scene_backend.register_backend`), a build at `SCENE_SET_MIN_CLIENT_PROTOCOL` (default 67; `999` = kill switch)
that names `sceneSets` in `X-Kria-Client-Features`. Anything missing: every route is a 404 (a build
below the protocol or without the token gets a 426 on a write), `scene_sets` on
`GET /creation-threads/capabilities` is false and `scene_set` events are left out of that build's
thread read and delta read. Apply: fly secret on api + worker, then restart.

The feature token is there because a protocol number alone also admits builds that took the same
number without a scene card (the `speakerSections` precedent). An older build never decodes a
`scene_set` event.

## The seam

`SceneBackend` has three methods, all sync and called off the event loop:

| Method | Does | Plugged in by |
| --- | --- | --- |
| `propose_ideas(owner_id, item_id, request) -> SceneIdeas` | text only; loads the take's words, clips, brief and cards, calls `propose_scene_ideas` (KRI-1708) | not wired: needs the loader of the take clock |
| `make_scene(owner_id, item_id, spec, event_id) -> SceneMade` | makes the scene asset (KRI-1706) and places it as a reversible draft; keyed on `event_id` | not wired |
| `undo_scene(owner_id, item_id, placement_id)` | takes the placed scene out of the draft; idempotent | not wired |

## Event

`event_type: "scene_set"`, role `assistant` (the creator's pick is role `user`), one event per
change, each the whole set. The newest event of a `set_id` is what the creator last saw. The same
object is every route's answer.

```json
{"v": 1, "set_id": "<uuid>", "phase": "ideas|making|done", "origin": "server|creator|chat",
 "request": "", "max_scenes": 4, "skipped": "no_speech|too_short|too_long|no_room|null",
 "scenes": [{"id": "<uuid>", "title": "...", "shows": "...", "mode": "cover|segment",
             "quote": "...", "quote_start_s": 12.0, "quote_end_s": 14.1,
             "start_s": 12.0, "length_s": 3.0, "own": false, "prompt": "...",
             "state": "idea|passed|making|ready|failed|undone", "operation_id": "<uuid>|null",
             "placement_id": "...|null", "error_code": "provider_rejected|null", "retryable": false}],
 "scene_ids": ["<ready ids>"]}
```

- `ideas`: the pick is open. Every row is `idea`, its `prompt` is its `shows` line (editable). A set
  with no rows and a `skipped` reason still lets the creator write their own.
- `making`: some picked row is `making`. `done`: none is. A `failed` row with `retryable: true`
  released its reservation (the make route retries it, only it); `retryable: false`
  (`provider_outcome_unknown`) may have been paid and is never made again.
- `passed` is an idea the creator did not pick. `undone` is a scene taken out again.
- `own: true` rows are the creator's own prompt: `quote` is empty and the times are `null`. The
  backend places them.
- Times are seconds on the take clock (see `docs/pipelines/scene-ideas.md`).

## Routes

All under `/creation-threads/{thread_id}`; native, protocol at or above the floor, `sceneSets` token.

1. `POST /scene-sets` `{set_id, request?}` proposes the ideas and writes the set (origin `creator`).
   The same `set_id` again returns the set and proposes nothing; a proposer failure is a 502 and
   nothing is written.
2. `POST /scene-sets/{set_id}/pick` `{picks: [{scene_id, prompt?}], own: [str]}` is the one answer
   (role `user`). Empty `picks` and `own` is "not now". At most 4 scenes in all; a prompt over 500
   characters, a blank own prompt or a repeated scene is a 422; a blank edit is the idea's own line;
   an unknown scene is a 404. The same answer again (any order) returns the set, a different one is a
   409, also after the set is done.
3. `POST /scene-sets/{set_id}/scenes/{scene_id}/make` makes one picked scene. One call serves the
   first request, a repeat after a relaunch or while the operation is in flight (it polls), and the
   retry of a `failed`, `retryable` scene (a new attempt, only that scene). A scene that was not
   picked is a 409: that is the "nothing is spent before the pick" guard.
4. `POST /scene-sets/{set_id}/scenes/{scene_id}/undo` takes a `ready` scene out (a 409 for any
   other state, a 502 and the scene stays `ready` when the backend cannot). Twice undoes once.

**Resume.** The phone drives the makes: after a relaunch it reads the thread and repeats route 3
for every scene still `making`.

## The iPhone card (KRI-1711)

`Kria/Core/SceneSetThread.swift` reads the events, `Kria/Core/SceneSetCoordinator.swift` makes the
calls and `Kria/Features/SceneSetCards.swift` draws the card. The ideas are one ask in the chat's
one-at-a-time ask stack (`AskKind.scene`). A typed reply walks away from them, like an overlay set.

- The card builds the pick from ticks, the pencil and own prompts. The pencil edits the prompt
  inside the card, not in the composer, because a composer send is a chat turn and never reaches
  `/pick`. The field stops at 500 characters and shows a count from 400. Ideas and own prompts
  count together against `max_scenes`.
- An unedited idea sends no `prompt`. "Not now" sends the empty pick.
- The phone runs one make or undo of a set at a time, because each one changes the same draft: Undo
  waits until no scene of the set is being made. It repeats a make while the scene is in flight or
  the phone is offline, and shows a make the server refuses (404, 409, 426) as failed. Retry is the
  creator's tap, and only for a `retryable` row.
- The field counts code points, as the server does, so an emoji with a skin tone counts two.
- Every request names `sceneSets` in `X-Kria-Client-Features`. Open on a made scene opens the
  editor. It selects nothing yet: the shape of a placement in the draft comes with KRI-1723.
- UI test fixture: `SceneSetUITestFixture` (`KRIA_CHAT_SCENE_SETS=1`), driven by
  `SceneChatUITests` and `verify-kria-ios drive scenes`.

## The server opens a set

`open_server_set(thread_id)` (task `tasks.open_server_scene_set`, queue `agent-control`; enqueue with
`enqueue_server_scene_set`, which never raises) writes a set with origin `server`, and only in a
quiet thread: the flag and list admit the creator, a backend exists, the newest finished video
(`assistant_review` with `render_generation_id`) is the one offered, the creator has not spoken
since it, and no turn or approval is in flight. One set per video (the set id derives from the
thread and the generation). It writes nothing when the proposer finds nothing. Outcomes: `opened`,
`off`, `no_video`, `exists`, `creator_moved_on`, `busy`, `no_ideas`, `propose_failed`,
`thread_changed`.

## Not done here (owners)

- The three backend methods are not registered, so the feature cannot run yet.
- Nothing calls `enqueue_server_scene_set` after a render settles ready. The one-line hook belongs
  beside `enqueue_for_thread(..., trigger="render_ready")` in `tasks/kria_runtime.py`, a
  completion path, so it needs the `verify-kria-turns` check when added.
- "Add a scene about X" in chat opens a set through the planner (origin `chat`): `record_ideas`
  already takes `origin` and `request`; the planner hook is not written.
- The `make kria-replay` fixture (video made, set opened by the server, two of four picked with one
  edited prompt, both placed, Undo removes them) needs the real backend; the route test covers the
  same chain with a recorder.
- Whether scene ideas are also a suggestion card kind (AI suggestion blocks, one tap opens a set) is
  undecided; `scene_set` is in the suggestion chips' bookkeeping list so a set never counts as an
  open question.

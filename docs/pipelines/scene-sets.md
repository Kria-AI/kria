# Scene sets in the chat thread (KRI-1709, Generated scenes step 5)

A scene set is one offer of full-screen animated scenes in a creator's chat: up to four text-only
ideas, the creator's pick (which ideas, an edited prompt for any, prompts of their own), then the
scenes made one by one, each placed as a reversible draft with Undo. Nothing is rendered or spent
until the creator picks, except a scene her own words name (before the first video, KRI-1716, or in
chat, KRI-1730), which is made at once. State and events copy `overlay_set` (`docs/pipelines/kria-agent-runtime.md`,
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
(`scene_backend.register_backend`), the full-screen video card a scene rides on
(`PHONE_SUBTITLED_FULLSCREEN_OVERLAYS_ENABLED` and `phone_subtitled_video_overlays_supported()`; the
account switch plus these is `generated_scenes_available`, the one check the capability, every route
and the server's own open read, KRI-1731), a build at `SCENE_SET_MIN_CLIENT_PROTOCOL` (default 67; `999` = kill switch)
that names `sceneSets` in `X-Kria-Client-Features`. Anything missing: every route is a 404 (a build
below the protocol or without the token gets a 426 on a write), `scene_sets` on
`GET /creation-threads/capabilities` is false and `scene_set` events are left out of that build's
thread read and delta read. Apply: fly secret on api + worker, then restart.

The feature token is there because a protocol number alone also admits builds that took the same
number without a scene card (the `speakerSections` precedent). An older build never decodes a
`scene_set` event.

## The seam

`SceneBackend` has three methods, all sync and called off the event loop. The real one is
`app/services/scene_set_backend.py` (KRI-1723), registered by `scene_set_backend.install()` in the
API (`main.py`) and the worker (`tasks/scene_sets.py`) only while `GENERATED_SCENES_ENABLED` is on.

| Method | Does |
| --- | --- |
| `propose_ideas(owner_id, item_id, request) -> SceneIdeas` | text only: loads the take (`load_take`), clips and brief, calls `propose_scene_ideas` (KRI-1708). On a Montage (KRI-1717) it asks no model and reads no clip: `SceneIdeas(skipped="no_speech")`, so she writes her own. Refuses with `ScenesNotOffered` (the open route's 502, `not_offered` for the server open and a chat ask; nothing is written) when the item is not a phone Talking, Voiceover or Montage edit (`scene_host`, KRI-1717), a Montage for a build without `sceneClips`, or the account has no full-screen video card. Any other failure is a proposer failure: the open route and a chat ask still write the set with no ideas, the server open writes nothing (`propose_failed`). |
| `make_scene(owner_id, item_id, spec, event_id) -> SceneMade` | follows the operation recorded for `event_id` if there is one; else checks the switch and the daily limit, designs (`design_scene`, KRI-1707), records the scene (`request_scene`, KRI-1706) and, once it is ready, places it in the draft (`scene_placement.place`). |
| `undo_scene(owner_id, item_id, placement_id)` | takes that card out of the draft (`scene_placement.remove`); a card already gone changes nothing |

**One clock** (KRI-1773). The scene set works on the speech clock (`scene_placement.Clock`): the
video's own seconds with each pause (her inserted clips, scenes as their own part) folded to its
point. A cover never runs across a pause, so its length on this clock is its length in the video,
and a pause placed while a scene renders moves no window on it. The words are the take's own
transcript (`overlay_transcript`, which the Talking worker writes in the original take's time when
the media lanes are on), never the caption cues. `load_take` moves them onto the speech clock once
(`Clock.words`, through the speaker's cleanup cut) and drops every word the cut removed: a removed
pause has none, and a repeat's first try never reaches the proposer or the designer. The take's
length is the one speaker clip's, cut. The full-screen card windows and the placement come from the
edit a chat turn would see now (the saved Talking variant with the fresh draft head over it,
`resolve_editor_base`), whose cards are on the video's clock and cross the pauses only
(`Clock.taken`, `Clock.to_video`). A scene's passage is the words the video plays under its window,
held inside it, so the scene (its passage's span) never runs past its card. A scene designed before
the first video (KRI-1716) is on the clip's own seconds: a poll that places it after the video
moves its start through the cut once and keeps its designed length (`_onto_speech`). A scene designed after the video records `clock: speech` in its `frame_check` ask; one without it was designed by a release before KRI-1773 on the take's own seconds, and a poll after the deploy moves both ends of its window through the cut, where that release would have placed it. Every card's window is taken, on top of the video or full screen: a Save
refuses a full-screen card that overlaps any card (`overlay_apply.validate_fullscreen_constraints`),
and the chat compiler calls that same function on every card an op touches (KRI-1731), so a placement
or a chat `add_overlay` the Save would refuse is refused before any draft is written. The replay fixture puts its cues a second early, as after a cut, and a loader that read them would
place every scene a second early.

**Spend.** Opening a set pays for one proposer call and nothing else. A make looks up the attempt's
operation first and never designs twice for one attempt: until the attempt's request records the
operation (a retry starts with none), a repeat waits on a lease (`MAKE_LEASE`, 480 s, on the row in the thread state) instead
of designing again. A request killed before it recorded an operation is redesigned once the lease
runs out. The switch, the full-screen card gate and the daily limit are checked before the design.
Each paid call carries a `RunContext` with the job, item and creator. A make may also make up to two
generated pictures, only when the pick agreed to them (`docs/pipelines/scene-pictures.md`); the
lease covers them.

**Prompt ownership.** `SceneSpec.prompt_by_creator` is true for an own prompt or an edited idea.
Only then is the prompt a fact source for the designer (`SceneDesignInput.prompt_is_hers`): a line
the proposer wrote cannot ground a figure it invented, so the figure is refused, repaired once, and
the scene falls back to her own words. The designer is told whose prompt it is (`prompt_by`:
`creator` or `kria`, KRI-1731), so it cites her words instead of Kria's line and does not pay a
repair turn for `quote_not_found`.

**Look** (KRI-1731, `services/scene_look.py`). Every design (a make, a retry, Edit prompt, Try
again) is asked in the edit's own look, read from the edit as a chat turn sees it now (her unsaved
caption change wins): her captions' face, their ink, and the colour that lights the spoken word as
the one accent (none for a sentence caption or with the highlight off). The face menu
(`SCENE_FONTS`) still decides the face that draws it: a caption face with no passing scene render
(TikTok Sans) is set in Inter. An ink that reads better on light gets the warm white background.
Captions off, a Montage, or no video yet: the default look. A frame-check remake and fallback keep
the first design's look.

**Where a scene plays.** A picked idea covers its quote in the take as it is now (`scene_window`);
a video re-rendered since the ideas that no longer says the quote fails the row as `passage_gone`
before any design. A `segment` idea (KRI-1715) pauses the take at the end of the sentence that says
its quote, held half the silence after it (`scene_ideas.pause_point`), and plays as its own part
of the video, for a build that shows a paused take (`scene_segments_available`); for any other
build, or an edit carrying a lane the pause cannot move, it covers its quote as before
(docs/pipelines/generated-scenes.md, "A scene as its own segment"). An own prompt covers the first
sentence that keeps the hook, the tail and every card clear (`free_window`), and clear of what the
thread's other scenes being made right now hold (KRI-1731). `begin_make` books it before the
attempt pays for a design, under the thread lock it already holds: it asks the backend
(`choose_window`, a quick model-free read of the take that never takes that lock) for the first
free sentence clear of every card and of `scene_set.windows_held` (an idea's proposed window, an
own prompt's window booked for its attempt or recorded with its operation), and keeps it on the
row (`window_attempt`; `SceneSpec.window_booked`). Bookings happen one after another, so two own
prompts made at once land on two sentences on their first attempts, whatever order the phone
sends them in or whichever sets they sit in. A repeat after a lost request keeps the window its
design was made for; a retry books afresh; a failed row holds nothing. With no sentence left the
row fails `no_room` (retryable) and nothing is designed. A Montage books nothing (its own scenes
are clips). On a Montage (KRI-1717)
every scene is an own prompt that becomes a clip of the sequence: the opening, then the first
boundary after clip 1, 2, ... not beside another scene, at a length from her song's beats
(docs/pipelines/generated-scenes.md, "Scenes on Montage edits"); the row's `start_s` is where the
clip would start on the video when it was designed. The make reports the
design window (`SceneMade.start_s`/`length_s`), the set keeps it on the row, and every later poll
places the scene there (a segment at its pause point).

**Placement.** `scene_placement.place` writes one new draft head revision with the full-screen card
(`add_overlay` compiled on the chat base), keyed on the scene's asset, so a repeated poll never
stacks a second card. It checks the Save's own overlap rule first, so it never writes a draft the
Save would refuse (`placement_refused`). While a turn or an approval is in flight it leaves the draft alone and the
make stays `making`; the phone's next poll places it. Undo writes one revision without that card.
The creator's Save renders the draft on the phone, as for any draft write.

**Failure codes** on a `failed` row (all retryable: a retry is a new attempt that designs again):
`scenes_unavailable`, `scene_limit_reached`, `not_editable`, `passage_gone`, `no_room`,
`budget_reached`, `design_failed`, `scene_not_designed`, `request_scene`'s `SceneRefused` codes, the
render's failure codes (`docs/pipelines/generated-scenes.md`), `scene_frames_failed` (KRI-1732: the
first render, its remake and the fallback of her own words all failed the frame check) and
`placement_refused`.

**Frames** (KRI-1732). Each scene is looked at before it becomes a Visual (three frames, the free
pixel reading, then a paid look while `AI_OPENAI_SCENE_FRAME_CHECK_BUDGET_USD` is above 0). A fail
is remade once by the designer, then falls back to her own words, each a new operation followed by
the make's polls; the row's `operation_id` names the one the card shows. Remakes and fallbacks do
not count against `GENERATED_SCENES_DAILY_LIMIT`. Details: `docs/pipelines/generated-scenes.md`,
"On the make path".

Guard: `tests/routes/test_scene_set_backend.py` (failure list W1 to W14), real routes, real agents
with the provider replayed, real operation, render task and draft.

## Event

`event_type: "scene_set"`, role `assistant` (the creator's pick is role `user`), one event per
change, each the whole set. The newest event of a `set_id` is what the creator last saw. The same
object is every route's answer.

```json
{"v": 1, "set_id": "<uuid>", "phase": "ideas|making|done", "origin": "server|creator|chat",
 "request": "", "max_scenes": 4, "skipped": "no_speech|too_short|too_long|no_room|null",
 "max_pictures": 2, "picture_price_usd": 0.04, "pictures_agreed": false,
 "scenes": [{"id": "<uuid>", "title": "...", "shows": "...", "mode": "cover|segment|clip",
             "quote": "...", "quote_start_s": 12.0, "quote_end_s": 14.1,
             "start_s": 12.0, "length_s": 3.0, "own": false, "prompt": "...",
             "state": "idea|passed|making|ready|failed|undone", "operation_id": "<uuid>|null",
             "placement_id": "...|null", "error_code": "provider_rejected|null", "retryable": false,
             "pictures_made": 0, "pictures_note": "picture_refused|null",
             "frames": "pass|remade|fallback|unchecked|null", "frames_codes": ["text_missing"],
             "waits_for_video": false}],
 "scene_ids": ["<ready ids>"]}
```

- `ideas`: the pick is open. Every row is `idea`, its `prompt` is its `shows` line (editable). A set
  with no rows (a `skipped` reason, or a proposer that failed) still lets the creator write their own.
- `making`: some picked row is `making`. `done`: none is. A `failed` row with `retryable: true`
  released its reservation (the make route retries it, only it); `retryable: false`
  (`provider_outcome_unknown`) may have been paid and is never made again.
- `passed` is an idea the creator did not pick. `undone` is a scene taken out again.
- `own: true` rows are the creator's own prompt: `quote` is empty and the times are `null`. The
  backend places them.
- Times are seconds on the speech clock (the video's seconds, KRI-1773; before the first video the
  clip's own), see `docs/pipelines/scene-ideas.md`.
- `frames` (KRI-1732, additive: a build that does not read it ignores it, and rows written before
  it read as `null` and `[]`) says what the frame check did to the scene the card shows: `pass`,
  `remade` (its first render failed and was designed again), `fallback` (her own words after two
  fails) or `unchecked` (nothing looked: `budget_off`, `ledger_unavailable`, `invalid_reply`,
  `look_error`, ...). `frames_codes` are the failed looks' codes (`text_missing`,
  `text_low_contrast`, `off_idea`, ...) or why nothing looked. A `failed` row with
  `scene_frames_failed` keeps the codes and `frames: null`. A change that lands sets them for its
  scene; its Undo puts back the earlier scene's. The iPhone card says `remade` and `fallback` in
  plain words (see "The iPhone card").
- `waits_for_video` (KRI-1716, additive: rows written before it read as `false`, a build that does
  not read it ignores it) is true on a `making` row whose scene is made while the thread has no
  video: nothing is left to make, the first render takes it and the render-ready open settles it.
  The row carries `frames` from then on. Every other outcome clears it.

## Routes

All under `/creation-threads/{thread_id}`; native, protocol at or above the floor, `sceneSets` token.

1. `POST /scene-sets` `{set_id, request?}` proposes the ideas and writes the set (origin `creator`).
   The same `set_id` again returns the set and proposes nothing. A proposer that fails still writes
   the set with no ideas, so she can describe her own, as a chat ask does (decided by Emir,
   2026-12-03); the same `set_id` then returns that empty set. An item that cannot take a scene
   (`ScenesNotOffered`) is a 502 and nothing is written.
2. `POST /scene-sets/{set_id}/pick` `{picks: [{scene_id, prompt?}], own: [str], pictures?: bool}`
   is the one answer (`pictures: true` agrees to the set's `max_pictures`, KRI-1714)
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
for every scene still `making`. A scene that waits for the video (`waits_for_video`) is asked once
per run, and once more when the thread's newest video changes.

## Changing a made scene (KRI-1713)

Code: `app/kria/scene_change.py` (state, rules; its docstring is the failure list C1 to C21),
`app/pipeline/scene_words.py` (a scene's words and the reworded document), the three routes below in
`app/routes/scene_sets.py`, and `SceneSetBackend.change_scene` / `undo_change`. Guard:
`tests/routes/test_scene_change.py`. Replay: `make kria-replay FIXTURE=kri1713_scene_change`
(writes `.dev/kri1713-scene-change/report.json`).

- **The card is the handle.** A made scene is a `ready` row and a full-screen card in the draft (the
  row's `placement_id`). The chat card and a card selected in the editor both name the card; the
  server finds the row. A card whose set was trimmed (past 8 sets) cannot be changed.
- **Edit prompt and Try again** design again (`design_scene`) for the words under the card's window
  as the draft holds it now, so a card the creator moved gets a scene for its new passage. The window
  is on the video's clock; `scene_placement.card_window` maps it onto the speech clock
  (`Clock.to_speech`), where the words are, so the new scene lasts as long as the card. Try again
  keeps the scene's prompt and who wrote it: a line Kria wrote never grounds its own figure.
  Try again also tells the designer the scene the card shows (`earlier_scene`: its background
  type, node and part kinds, and its words under `untrusted`) and asks for a clearly different
  one. A remake after a failed frame check keeps that context.
- **Edit prompt** gives the designer the full revised prompt, the earlier prompt and the previous
  drawing when readable. The creator can ask for a new design or refer to the old one. Only the
  current brief and the existing sources can support facts. Repeating the drawing, even with
  renamed nodes, or ignoring an explicit transparent background triggers a repair. If the repair
  fails, the card keeps its earlier scene and the editor reopens with the failed prompt.
- **A scene that plays as its own part** (a `segment` row, KRI-1715) is not changed: every kind
  fails as `placement_refused` in `card_window`, before anything is designed, rendered or counted
  (the phone shows "The new version didn't fit in your video."). `replace_overlay_media` refuses a
  segment row too. Changing one needs remove, then add, so the pause takes the new length.
- **Frames** (KRI-1732). The frame check can request a remake. A revised prompt never falls
  back to a transcript slide. When model review is enabled, it also checks for missing details. An Edit words render is read by
  the pixels only: with no designer to remake her words, a fail fails the change
  (`scene_frames_failed`) and the earlier scene stays.
- **Edit words** renders the stored document with her words and calls no model. The edited document
  goes through `check_scene_doc` and the designer's fit and emoji rules before anything is recorded,
  so a word too long for its place is refused with its key and a reason in the edit's language
  (`text_overflow`, `word_too_long`, `empty_words`, `emoji_not_offered`, `glyphs_missing`,
  `unknown_word`, `words_unchanged`), never drawn smaller or cut. A document an older schema made
  cannot be reworded (`scene_outdated`, 409); Edit prompt and Try again still work. A words change
  counts against `GENERATED_SCENES_DAILY_LIMIT` like any scene: it holds the render worker
  (decided by Emir, 2026-12-03).
- **Replace.** The new scene is a new operation and a new Visuals row. Once it is ready,
  `scene_placement.replace` writes one draft revision with the editor op `replace_overlay_media`:
  the same card id, window, layer and display, the new file. A chat turn in flight holds it (the
  change stays `making`); a card taken out or showing something else (an editor Undo of the change)
  fails the change as `scene_gone`, checked again before the design is paid for. The old and new
  scenes are looked up by id, not in chat's six-row asset pool, so Undo reaches the first scene. The op is compile-only: chat asks for a change with `change_scene` (below), which starts this same change.
- **The row stays `ready`** while a change is made: the earlier scene is in the draft until the new
  one replaces it, so the make route and the relaunch resume never place a second card. A failed
  change keeps the earlier scene. The row's `change` is the newest change
  (`{id, kind, state, prompt, error_code}`), and `undo_change_id` names the change Undo takes back
  (null: Undo takes the scene out, the set's own Undo).
- **Undo** swaps the earlier scene back, newest change first. Undo of an older change while a newer
  one shows is a 409. Twice undoes once. A scene keeps its newest 8 changes (`MAX_CHANGES`, failed
  ones included), so Undo steps back through those only; past them, Undo takes the scene out.

Routes, under `/creation-threads/{thread_id}`, gated like the set routes:

1. `GET /scene-cards/{card_id}/words` returns `{card_id, operation_id, words: [{key, text,
   max_chars}]}` for the card's scene.
2. `POST /scene-cards/{card_id}/changes/{change_id}` with `{kind: prompt|again|words, operation_id,
   prompt?, words?: [{key, text}]}` starts a change; `operation_id` is the scene the phone read (a
   scene changed since is a 409). The same request again polls it, and a relaunch sends `{}`. The
   same id with other details is a 409, and so is a new change while one is being made. A refusal's
   `detail` is `{code, message, key}`.
3. `POST /scene-cards/{card_id}/changes/{change_id}/undo` brings back the scene before that change.

## From chat (KRI-1730; the chat path of KRI-1713)

"Add a scene about the formation", "try that scene again", "make the scene show the 4-4-2
instead" and "make the scene's title say 3 wins" work from chat, in any language: the copilot
reads the message, as for any edit of a ready video, and nothing reads her words for a list of
phrases. Code: `app/kria/scene_chat.py` (gate, check, what runs after the commit; its docstring is
the design), `app/agents/editor_ops_v2/scene_chat.py` (the two ops),
`prompts/edit_copilot_ops/scene_chat.txt`. Guard: `tests/kria/test_scene_chat_postgres.py` (its
docstring is the failure list S1 to S18: a real chat turn on Postgres with the copilot's answer
hand-written) and `tests/agents/test_scene_chat_ops.py` (the gate's byte-identical pin, the
parser). Replay: `make kria-replay FIXTURE=kri1730_scene_chat` (writes
`.dev/kri1730-scene-chat/report.json`).

- **Two copilot ops, no draft edit.** `request_scenes {request}` carries her words for a new
  scene; `change_scene {card_id, kind: again|prompt|words, prompt?, words?}` names a made scene by
  its card. The parser keeps them out of the draft (`run_copilot_turn` hands them to the planner
  apart from `ops`; the compile check never sees them), so a draft op and a scene ask can share a
  message.
- **What the copilot sees.** The family `scene` and a `scenes.made` section (each ready row whose
  card is in the edit as the turn sees it: card id, title, what it shows, its window, its words with
  their keys, and `changing` / `segment` marks), printed as MADE SCENES with the SCENES FROM CHAT
  rules. A card the editor took out is not listed, so it cannot be named.
- **A turn only starts the work.** `scene_chat.check` reads the thread's sets as they are, keeps at
  most one open and one change per card, derives every id from the turn, and writes one sentence
  per ask in the chat's language (the model's reply never describes them). A scene still changing,
  a `segment` scene and words that do not fit (`reword`, the phone's C4 check) are said, never
  recorded. The plan carries the rest (`KriaTurnPlan.scene_actions` and the sentences in
  `scene_reply`, server-only). Whatever else the turn ends as (a draft edit, a speech cut and its
  render, a failed-render correction, a refusal or an unmet part), `SceneTurn.carry` puts both on
  that plan, so an ask is started if and only if the reply names it. A respond plan ends with the
  sentences; for an act plan the runtime adds `scene_reply` to the reply and to the receipts' lead
  line, which stands in for the reply on the phone. A turn whose only other content is the
  copilot's boilerplate is the scene sentences alone.
- **After the commit.** The runtime enqueues `tasks.run_chat_scene_actions` with the turn's id
  once its completion commits: enqueue-only, never raises, no turn status, lease or promotion
  change, so the turn model (`formal/kria_turns`) does not cover it, like the KRI-1716 enqueue
  beside it. The task reads the asks from the plan the turn committed (`plan_json`), so her words
  never ride the broker and a draft turn that ended as another reply starts none. A turn that is
  thrown back to plan again starts nothing until the commit that carries its asks.
  - **Retry and republish (KRI-1743).** The three scene tasks retry a database error (`_RETRY`:
    3 retries, 5 to 30 s apart; a retry keeps the message's 600 s expiry, which the retry budget
    stays inside, as it does the broker's visibility timeout). The enqueue itself can be lost: a
    publish the broker refused, a message that expired in a backed-up queue, a worker that died
    after the commit. The reply already named the ask, so `tasks.redrive_chat_scene_actions`
    (beat, every 5 minutes, `maintenance` queue) republishes every turn committed 3 to 30 minutes
    ago whose plan carries asks that `scene_chat.unstarted` finds without a mark (its set, or its
    change, in the thread's scene sets), through a partial index on those turns
    (`idx_creator_agent_turns_scene_actions`). A turn the creator followed with another scene ask
    is left alone: her newest ask rules, and the old one made late would make the same scene
    twice. An ask that records nothing (`off`, `not_offered`, a refusal) is republished each sweep
    until the window ends and is a no-op each time (a refused change stays refused). The window is
    the limit of how late a named scene may still land on the edit she asked about, and bounds the
    mark's life (`scene_set.trim` keeps 8 sets, a row keeps 8 changes). A turn that committed its
    asks cannot be cancelled (`cancel_turn` takes back only a turn that has not committed work).
    The server and planned opens retry the same way and have no sweep: they are offers, not
    answers to a named ask.
  - `open`: one proposer call (text only) on her words, with origin `chat` and her words as
    `request`. The ideas the proposer marks `asked` (the scene she named) are made at once, without
    a pick (decided by Emir, 2026-12-03): KRI-1716's split (`scene_set.asked_records`) writes them
    as a set already answered, rows `making`, and the rest as the one ask, which may take only what
    the named ones left of four. Both ids derive from the turn and are written under one lock, so
    a redelivered task finds them and proposes nothing. The phone's make loop
    (`SceneSetCoordinator.reconcile`, on its next thread read: the chat polls `/delta` every 1 to
    8 s while open) makes every `making` row through the make route, so a named scene keeps the
    daily limit, the budget, the card gate and the frame check of any make, and is placed over the
    words that say it with no tap. With nothing asked, only the ask is written, as before. A
    proposer that fails still writes the ask with no ideas, so she can write her own. The turn's
    sentence is said before the proposer runs, so it names no outcome ("Working on scenes for
    that. They'll show up here.").
  - `change`: `scene_change.record_change` records the change `making` with no lease, fenced on the
    scene the turn saw (a scene changed since is a 409 and nothing is recorded). The phone's resume
    (`SceneSetCoordinator.reconcile` polls every `making` change it did not start with `{}`) claims
    it on its next thread read; the change route designs, renders and swaps the card as for a tap.
    A turn in flight holds the swap (C9).
- **Gate.** The account's switch and full-screen video card (`generated_scenes_available`, the one
  scene gate of KRI-1731, read by the planner, the enqueue and the task), a scene backend, the item's current video on a Talking or Voiceover edit (`scene_host` asked without the
  job, so a Montage stays closed: its scenes are clips, not cards a change can swap) and a sending
  build at `SCENE_SET_MIN_CLIENT_PROTOCOL` naming `sceneSets` (the turn's message stamp, read by the
  planner). Closed: no family, no section, no fragment, so the snapshot, the JSON prompt and the
  tools request are byte-identical (`tests/agents/test_scene_chat_ops.py` pins them from the
  merge base).
- **Known limits.** On a turn that also edits the draft, a reply led by its receipts may not show
  the scene line; the set or the change still shows in the thread. With the creative brief on, the
  brief extractor reads the message first and may keep the ask as an open requirement. An asked
  idea the timing rules drop is logged (`scene_chat_asked_dropped`) and not said. A named
  `segment` idea makes her video longer with no pick: the status card says so once it is being
  made, and Undo takes it out. An ask that names a scene writes two sets, so the eight kept sets
  fill faster.

## A new version of the video (KRI-1864)

A re-plan ("redo", or a message read as a rebuild) makes the whole video again, and every render
path skips Kria-made scenes (`generated_scenes.not_a_scene`), so the new version has none. In
production the Main Creator read the old scene ask as missing footage and asked for an upload
("I can't make scenes here"), and a plan would have been held on that ask at approval.
`scene_chat.for_remake` gives a re-plan three things:

- **What Kria made.** The scenes in the current edit, as the Main Creator's `made_scenes` section:
  it asks for no upload, claims nothing about scenes and leaves them out of its plan. An upload ask
  it still answers with is looked at once more.
- **The answered scene asks come off the request.** An ask is linked by turn, never by its words: a
  requirement only ever recorded by turns whose whole answer was starting scene asks
  (`scene_actions` with no `scene_reply` and no picture request). They are removed as the server's
  own removal, and only by a turn that plans a new version: a question from the Main Creator leaves
  them. A plan held at approval has already taken them off. The clip planner, which reads her
  messages, does not look for them among her clips either.
- **One sentence on the plan** (`scene_reply`): the scene is not in this version, is still in her
  Visuals and can be put back; or, with no scene in the video now, that she can ask again.

Not covered:

- A message that asked for a scene AND something else, and a scene change that started nothing
  ("still being changed"). Their requirements all stay, because which one is the scene is not known
  or nothing answered it, so the new version can still be held on them.
- An ask beside the scene that the edit model neither did nor reported. The turn reads as scenes
  only, so that ask comes off with the scene.

Keeping a placed scene in the new version is an open product question.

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
  creator's tap, and only for a `retryable` row. A make whose 60 rounds run out is asked again 30 seconds
  later, behind the set's other scenes: the server may be waiting out a lease longer than
  the rounds (KRI-1740).
- A scene that waits for the video (KRI-1716) is made: the phone stops asking about it, so the set's
  next scene starts, and an approval that expires or a typed reply leaves nothing asking. Its row
  says "Ready for your video" with a check, with no Open or Undo (there is no card yet), and the set
  says "Scenes ready for your video". It does not count as being made, so it holds no other scene's
  Undo. Build 2188 and older do not read the field and keep drawing a spinner.
- A row whose `frames` is `remade` or `fallback` says so in plain words ("Redesigned once after a
  quality check", "Shows your words because the designs failed a quality check"), on a made or
  waiting row only. `pass`, `unchecked` and an unknown value say nothing.
- The field counts code points, as the server does, so an emoji with a skin tone counts two.
- Every request names `sceneSets` in `X-Kria-Client-Features`. Open on a made scene opens the
  editor. It selects nothing yet: the shape of a placement in the draft comes with KRI-1723.
- UI test fixture: `SceneSetUITestFixture` (`KRIA_CHAT_SCENE_SETS=1`), driven by
  `SceneChatUITests` and `verify-kria-ios drive scenes`. `KRIA_CHAT_SCENE_PLANNED=1` opens the set
  beside the render approval and echoes every ask about a waiting scene into its title;
  `KRIA_CHAT_SCENE_FRAMES=<value>` sets the first picked scene's `frames`.

**Changing a made scene on the iPhone (KRI-1713).** The pencil in chat offers Edit prompt and Edit words.
The Visuals inspector opens the selected scene’s words directly. A pause in typing or leaving the
inspector submits the changed fields together. The chat sheet still has Save. Both use the same
coordinator, which serializes changes for the set and refreshes the open editor after the change.

- A new design requires a changed prompt. A chat request to make the same scene again, or to use its
  unchanged prompt, asks the creator what to change and queues no work. The original API request
  kind `again` remains readable for older clients and changes already in flight.
- Each word field uses its `max_chars` limit. Both editors send only changed words with their original
  `operation_id`. A validation error appears under the affected field and preserves the typed text.
  A legacy scene without editable words can still be changed through its prompt.
- One change id per tap; every repeat sends the same body, and a relaunch polls a `making` change with `{}`.
  A 409 is worded from the row's state: "already making a new version" while a change is in flight, else
  "changed since you opened it". A failed change shows its `error_code` as a sentence (`SceneChange.reason`).
- Undo calls the undo-change route when the row names `undo_change_id`, else the set's Undo.
- After a change or an undo settles, the coordinator refreshes the thread and syncs the open editor's draft.
  The editor's preview reads a card whose `src_gcs_path` differs from the saved card's by path from her
  Visuals (`NativeEditorSession.preparePathCardMedia`), so a swapped scene plays its new file and a newly
  placed one is drawn instead of skipped.
- Fixture: `KRIA_CHAT_SCENE_CHANGE=hold|elsewhere|outdated|fail`; `KRIA_EDITOR_SCENE_CARD=<card id>` makes
  an editor fixture card a made scene held by an in-process stub.
- From the tap to the export: `SceneChangeExportUITests` makes a scene in the chat, changes it with Edit words,
  saves and exports from the editor, then changes it with Edit prompt, saves and exports again. Each export is this
  iPhone's render of the recipe the Save pinned. Its inputs come from the server code
  (`scripts/ios/generated-scene-render-e2e.py prepare --mode change`, served by `SceneChangeExportFixture` under
  `KRIA_SCENE_CHANGE_DIR`), and `check` holds both exports to the card's window. It runs only in the
  `kri-1713-scene-change-export` journey step on the nightly `creation` leg (`journey_only` in
  `scripts/ios/ui-test-groups.json`).

**Pictures on the iPhone (KRI-1738).** When `max_pictures` is above 0 and `picture_price_usd` is set, the ideas card
draws one notice for the set above its confirm: Kria may make up to that many pictures for each scene, at the price
each in the phone's number format. The notice records the offer it drew on `ScenePickDraft.shownPictures`; the pick
sends `pictures: true` only when the set still offers exactly that, so a card that never drew it (a relaunch, a pick
before it appeared) or a changed offer sends no yes. A failed pick sent again keeps the yes. A made row shows
`pictures_made` and `pictures_note` in plain words, only while it shows the first make (no `undo_change_id`, no change
being made), because a change does not update them. A note on a `failed` row is not shown: that scene does not play.
An unknown note reads as none. No feature token or protocol: an older build sends no yes and gets no pictures.
Fixture: `KRIA_CHAT_SCENE_PICTURES=<n>`, `KRIA_CHAT_SCENE_PICTURE_NOTE=<code>`.

## The server opens a set

When a render settles ready, the completion path (`_observe_dispatched_execution` in
`tasks/kria_runtime.py`, after the commit that writes the video's `assistant_review`, beside the
suggestion chips' `render_ready` enqueue) calls `enqueue_server_scene_set`, which checks the switch
and the list and never raises. The task `tasks.open_server_scene_set` (queue `agent-control`) runs
`open_server_set(thread_id)`, which writes a set with origin `server`, and only in a quiet thread:
the flag and list admit the creator, a backend exists, the newest finished video (`assistant_review`
whose payload names a `render_generation_id`; a review that names none does not hide the video
before it) is the one offered, the creator has not spoken since it, and no turn or approval is in
flight. One set per video (the set id derives from the thread and the generation). It writes nothing
when the proposer finds nothing. Outcomes: `opened`, `off`, `no_video`, `exists`,
`creator_moved_on`, `busy`, `not_offered` (not a phone Talking edit), `no_ideas`, `propose_failed`,
`thread_changed`. The turn model (`formal/kria_turns`) does not cover this path: it adds an enqueue
after the commit and changes no turn status, lease or promotion.

Replay: `make kria-replay FIXTURE=kri1723_scene_set` (a `*_test` database in `DATABASE_URL`) runs the
ticket's chain: video made, set opened by the server, two of four picked with one edited prompt,
both placed, Undo removes one. It writes `.dev/kri1723-scene-set/report.json`.
Guards: `tests/kria/test_scene_set_render_ready_postgres.py` (O1 to O4).

## Scenes planned with the first video (KRI-1716)

Kria offers scenes before the first video is made, beside its render approval. The approval is
never held: a scene that is not made by the time the video compiles is placed afterwards through
the same set. Code: `scene_set_open.open_planned_set` / `settle_planned`, `scene_set.planned_records`,
`services/planned_scenes.py` (the first render's cards), `scene_set_backend.take_before_video`.
Failure list and guard: `tests/kria/test_scene_planned_postgres.py` (P1 to P17).

- **Trigger.** After a draft turn commits, `run_kria_turn` enqueues `tasks.open_planned_scene_set`
  (flag-checked, enqueue-only, never raises; no turn status, lease or promotion changes). The task
  opens only when the thread has no video yet, no turn is planning, a render approval is waiting
  on a phone Talking draft (`defers_caption_words_to_phone_render`), the take's understanding holds
  timed words (one video clip), and the build that sent the message names `sceneSets` at the
  floor protocol (read from the turn's source event; an older build gets nothing and nothing is
  spent). Outcomes: `opened`, `off`, `old_build`, `video_made`, `exists`, `busy`, `no_approval`,
  `not_talking`, `no_transcript`, `not_offered`, `no_ideas`, `propose_failed`, `thread_changed`.
- **The take.** Before approval a clip carries sentence times only; `take_before_video` times each
  word by its share of its sentence (`opening_cut_ask.segment_words`). These seconds only choose the
  passage: the worker finds the quote again in its own transcript.
- **Two sets.** The proposer marks an idea `asked` when her request asks for that scene
  (`scene-ideas.md`). Asked ideas form the `named` set, written already answered with its rows
  `making`: made without a pick (the phone's make loop starts them). A chat ask uses the same split
  (`scene_set.asked_records`, "From chat"), without the `planned` mark. The rest form the `ideas` set,
  the one ask, whose `max_scenes` is what the named ones left of four (a bigger pick is a 422).
  Both ids derive from the thread (`planned_set_id`), so a second trigger finds them. The record
  keeps `planned` (`named` / `ideas`) and `video` (the generation it was bound to), never sent.
- **Before the video.** A make designs from the take's understanding (no Job: the run context is
  owned by the item) and answers `making` until a video exists. No draft is written. Once the
  scene is made (its render passed the frame check, or was remade or fell back), the row says
  `waits_for_video`, in an event. That answer also takes one step of the next planned row still
  to be made (`scene_set.next_planned`: the named set first, then in offer order, a waiting row
  never), through the same make route code: its own attempt, lease, daily limit, budget, card
  gate and frame check, so a repeat never designs twice. iPhone build 2188 makes one scene of a
  set at a time and asks about the first for 60 rounds per pass while it is `making`, which held
  the next scene back; this starts the others before the video while the phone is asking (a
  suspended app asks nothing). In the 2026-12-04 report the second of two picked scenes was
  designed 24 minutes after the first was made; how much of that was the app not asking is not
  known. A row whose design fails stays failed (a retry is her tap). An approval
  that expires, or a typed reply instead of approving, leaves waiting rows as they are: the next
  first render takes them.
- **The first render.** `_run_phone_subtitled_job` takes every planned row whose operation is
  `ready` when it compiles (`planned_scenes.ready_for_job`), after her reaction beats and before the
  generic pass, which keeps clear of them. Each is a muted full-screen video card where the real
  words say its quote (else the window it was designed for), left out when it would overlap another
  card. A `segment` idea plays as a cover here. The variant's `phone_lane_receipt.scenes` names
  what was placed and what was left out. Only while the editor's card lanes are on
  (`phone_subtitled_editor_lanes_supported`): otherwise the make after the video could not see the
  card and would place the scene twice.
- **After the video.** The render-ready open calls `settle_planned` first: it binds both sets to
  the video, then settles every `making` row whose recorded operation is `ready`, through the
  backend's make. A scene the render took is found in the video by its file (no new draft); one it
  missed is placed in the draft. Any other row (no operation yet, still rendering, or a render that
  failed its frame look, whose remake the phone's make pays for) is left to the phone. It returns
  `planned`, so the first video gets no second ask, unless she typed past the unanswered ask (a
  typed reply closes it on the phone): then the video is offered as before. A later video is
  offered as before.

Replay: `make kria-replay FIXTURE=kri1716_scene_planned` (writes
`.dev/kri1716-scene-planned/report.json`).

## Not done here (owners)

- The iPhone half of scenes on Montage edits (KRI-1717): the server places them, but every build is
  gated off (`scene_clips_min_client_protocol` 999) until an editor shows a scene clip at its own
  length, muted and locked, and offers a way to open a montage set (the server open writes nothing
  without ideas). Contract: `docs/pipelines/generated-scenes.md`, "Scenes on Montage edits".

- Whether scene ideas are also a suggestion card kind (AI suggestion blocks, one tap opens a set) is
  undecided; `scene_set` is in the suggestion chips' bookkeeping list so a set never counts as an
  open question.

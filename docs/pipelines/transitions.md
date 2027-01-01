# A generated transition between two shots (KRI-1830)

The creator picks a cut between two of her own clips. Kria looks at whether the two pictures connect,
says what a version costs, buys the one she approves, looks at it, and lets her put it on the cut. The
place on the cut, its codes and how it plays are in [cut-effects.md](cut-effects.md).

Off by default: `EFFECT_GROUPS_ENABLED`, `EFFECT_GROUPS_USER_IDS` and the client token `effectGroups`.
`GENERATED_EFFECTS_ENABLED_IDS` without 02, 03, 05, 06 or 07 stops prices and new versions, and keeps
the bought ones usable. No protocol number and no migration.

## The two pictures

[`boundary_pictures.py`](../../src/apps/api/app/pipeline/boundary_pictures.py) draws the frame before
and the frame after the effect at 720 lines: crop, fit, scale, turn, position, coloured or black
background, dim. These are the rules of the phone's compositor, written again in Python. They are
tested on drawn pictures and have **not** been compared with a phone's own frames.

- A golden hour look, a supporting card and a blurred or media background are refused
  (`picture_unsupported`). Guessing them would make the take jump at the join.
- A camera pulse on one of the two frames is refused (`picture_moving`): it moves the clips and not a
  clip laid over them.
- A clip uploaded from the phone is on the server only as its analysis copy, 640 px at most, so its
  picture is enlarged. A clip from Visuals is read from its own file, HEIC photos included.
- A file that is gone is told as `source_missing`, one that does not open as `source_unreadable`. Both are
  logged as `transition.clip_unavailable` with the clip. A look at the whole video leaves out the cuts
  beside that clip and keeps the others.

They are kept as one `effect_joins` row for each effect. Deleting the post deletes the row, and its
trigger queues the files.

## Does it connect?

`connection` in [`transition_frames.py`](../../src/apps/api/app/pipeline/transition_frames.py) scores
colours and edges, one material that fills the frame, line directions, and movement. It costs nothing
and answers the same each time. It does not know what a picture shows. Its threshold is set on drawn
pictures, so expect to tune `CONNECTED` on real clips.

`options` tries four lengths (1, 1.5, 2, 3 s) at three balances and returns the best five. When none
connects, `recommended` is `plain_cut` and `message` says so. She can still make one.

## Ideas

The creator picks a finished idea or writes one prompt
([`services/transition_ideas.py`](../../src/apps/api/app/services/transition_ideas.py),
[`agents/transition_ideas.py`](../../src/apps/api/app/agents/transition_ideas.py)). A vision model gets one
picture for each cut, the last frame beside the first frame of the next shot, and writes the whole
request for the video model. The rule behind the tested clips is in its prompt: something real in the
first shot has to cover the whole frame before the next place shows.

- **Room.** 2 s is tried first, then 1.5, 1, an uneven 2, and 0.7 s for the short shots of a fast recap.
  A cut with room for none of them is left out.
- **The whole video** is one look at up to six joins, the loop included. It keeps one idea for each.
- **A typed prompt** is the idea. It may be a whole prompt. When the model is off, down, says no or answers
  badly, the creator's own words become the idea, so typing always works.
- **Kept.** Looks are stored with the thread and found again by the pictures, so an unchanged video is
  never looked at twice. At most 30 paid looks and 24 kept ones for a video, $0.40 at most each.
- **Switch.** `AI_OPENAI_TRANSITION_IDEAS_BUDGET_USD`, default 0. At 0 only typed prompts give ideas.

Making an idea checks the price before anything is placed. `tap` names the order, so a repeated tap or
a lost answer finds the same version.

## Looking at a take

The worker does it before the take is `ready` ([`transition_checks.py`](../../src/apps/api/app/services/transition_checks.py)).

| Check | Fails when |
| --- | --- |
| `ends` | The first or last frame is not the picture that was sent |
| `jump` | One step changes far more than those around it. Example 01, the arch, and 04, the clock |
| `hold` | The middle stands still for a third of a second |
| `words` | Writing in at least two looks that neither picture has. Needs `tesseract` |
| `faces` | A face in at least three looks and in neither picture |

A failed take is `rejected`: the cut stays, the reason is told, it cannot be chosen, and nothing is
ordered. The clip was paid for, so it stays in Visuals. When a check could not run, the take can be
chosen and `look_over` asks her to look. A pass means that these faults were not found, not that the
transition is good.

## Routes

All under `/plan-items/{item_id}/transitions`, iPhone only. Errors are `{"code", "message"}`, with the
message in the chat's language: 404 switched off, gone or another creator's; 409 refused; 426 an app
without the token; 422 a malformed body.

| Route | Does |
| --- | --- |
| `GET ""` | Every transition, its state and its versions |
| `POST /ideas` `{cut?, loop, wish, another}` | Ideas for one cut, the loop, or the whole video when neither is named. Buys no clip |
| `POST /ideas/{idea_id}/make` `{tap, estimate_usd}` | Places that effect and orders one version of it |
| `POST /options` `{left_slot_id, right_slot_id}` | Places on the cut, best first, `recommended`, and starters for the idea |
| `POST ""` `{left_slot_id, right_slot_id, duration_s, balance}` | Adds one. The plain cut plays until a version is chosen |
| `GET /{group_id}` | One transition. Poll while `pending` |
| `POST /{group_id}` `{duration_s?, balance?, bypassed?}` | Moves it, or turns it off and on |
| `DELETE /{group_id}` | Takes it out. Undo brings it back |
| `POST /{group_id}/quote` `{idea: {detail, opening, reveal}}` | Price, seconds and `digest`. Buys nothing |
| `POST /{group_id}/takes` `{idea, digest}` | Buys that version once |
| `POST /{group_id}/takes/{take_id}/choose` | Plays this version, a new or an earlier one |

`options`, `quote` and `takes` with an `idea` of fields are the form of older app builds. The current app
uses `ideas`.

`digest` covers the two pictures, the prompt, the price and the last version. When any of them moved
the answer is `quote_changed`. It is also the key of the order, so a repeated tap finds the same
version. An idea already made for the same pictures has `reuse_take_id` and costs `0.00`.

| `takes[].state` | Means |
| --- | --- |
| `making`, `unknown` | Not here yet. `unknown` may still arrive and is not ordered again |
| `ready` | `can_choose` is true |
| `alternative` | Made for the cut as it was before an edit. It can be chosen again when the cut is back |
| `rejected`, `failed` | See `code` and `message` |

A version never starts to play by itself. To compare, play from before `start_s` to after `end_s`
twice: once as the edit is, once with the version's file over `[start_s, end_s)`, muted, from
`take_starts_at_s` in the file.

Titles, captions, music and sound levels are not in a take, so changing them never makes it stale. The
camera movement is in it, which `note` says.

## The prompt

`Move through {detail}. Let {opening} fill the frame. Reveal {reveal} with consistent motion and
settle into the supplied final composition. One continuous shot. No added titles, graphics or cuts.`

An idea that asks for lettering is refused in the three languages (`idea_asks_for_words`). The five
tested requests of the ticket are in `effect_routing.EFFECTS`, run word for word by the tests, and no
route takes them.

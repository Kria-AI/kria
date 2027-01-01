# The illustrated intro of a Montage (KRI-1828)

An opening made from two of the creator's own frames: a clean picture of an object turns into a
drawing, and the drawing becomes the shot her video really opens on. It is an effect group of kind
`illustrated_title` ([`video-groups.md`](video-groups.md)), so the picture, the title, the subtitle,
the stars, the cue sound and the grade are separate parts.

## What can go wrong

Written before the code. `tests/kria/test_illustrated_intro_postgres.py` has the case for each number.

1. A take is bought before the creator saw its price, twice for one tap, or at another price.
2. The provider's 73 frames at 24 fps are cut short, held on the last picture, or leave the slot a
   frame long or short, so every later clip moves by a frame.
3. A finished clip of another length is used again for free and does not fit the slot.
4. The clip ends on a picture that is not the one the video goes on with: the first clip was
   trimmed or replaced, or the intro was moved from before the clip to over it.
5. Covering moves a clip, a cut or the first spoken word. Inserting moves them by anything but the
   length of the slot.
6. Covering runs past the first clip and hides footage of the next one.
7. The edit's ordinary title is changed, moved or removed with the intro, or the other way round.
8. The second language pays again, stores a second file, or shows the first language's words.
9. Switching the language loses a color, a font, a size, a place or the stars, or a word that was
   changed by hand.
10. A Save, a reopen or Undo loses a part, or leaves the clip without its group.
11. Hiding the title takes the picture with it, or leaves words that are baked into the picture.
12. The framing zooms twice, shows an edge outside the clip, is measured on the wrong file, or
    changes one of the creator's own clips.
13. A control for the colors says something changed when no renderer draws it.
14. An app that cannot show a clip of a Montage places the intro, or its Save leaves a video that
    does not play.
15. A lane an inserted clip would leave on the wrong second (color moments, timed cards, drawings).
16. The switch is off and something is written, or an edit without an intro is stored differently.
17. Another creator's clip, frame or take is used.
18. A Save turns a guided Montage into an authored one, and the clip the server just placed is
    refused as unknown (409 `TIMELINE_STALE`), or a cover saved before is no longer seen.
19. An older app opens an edit that has an intro and its Save loses the clip or the group.

## How it is made

1. **An idea.** Kria looks at up to six moments of the video beside the shot it opens on, and writes finished
   openings: the object, the drawing, the framing, the title and the subtitle
   ([`intro_ideas.py`](../../src/apps/api/app/services/intro_ideas.py)). Or the creator types one prompt.
   Nothing else is asked. A look is kept and paid from `AI_OPENAI_TRANSITION_IDEAS_BUDGET_USD` (default 0,
   and then only typed prompts give ideas), 15 times for a video at most.
   **Two frames.** The start is any moment of one of the creator's clips, with a framing. The end is
   not asked for: it is the frame the video goes on with. Before the first clip that is the first frame
   the clip shows. Over it, it is the frame 89 frames in, the last one the cover hides. Both come from
   the analysis proxy the server already has, and are saved as one join
   ([`reference-frames.md`](reference-frames.md)).
2. **A price.** `quote` writes nothing at fal and answers the cost of one 3 s, 720p, silent
   `alibaba/happy-wan/image-to-video` take. `takes` orders it only with that quote's
   `approved_digest`. The pair is cut again from the same inputs, so a first clip that was trimmed in
   between is a changed quote. A second tap returns the same take. The effect must be listed in
   `GENERATED_EFFECTS_ENABLED_IDS` as `08`.
3. **Exact frames.** fal returns 73 frames at 24 fps. `make_phone_copy(frames=90)` spreads them over
   90 frames at 30 fps so the first and the last picture stay the first and the last. A stored take of
   any other length is never placed.
4. **Placing.** It costs nothing and is one draft revision, so Undo takes it back.

| | `insert` | `cover` |
| --- | --- | --- |
| Picture's row | a scene clip, first in `timeline_slots` | a full screen block in `visual_blocks`, 0 to 3 s |
| Her clips | all start 3 s later, same seconds of footage | do not move |
| First spoken word | 3 s later, with its clip | does not move |
| Refused when | drawings, timed cards or color moments exist (`intro_lanes_blocked`) | clip 1 shows under 91 frames (`intro_clip_too_short`), or a picture already plays there (`intro_no_room`) |

The ordinary title of the edit (`guided-title`) is never read, moved or removed. On an insert it stays
at the second it had, so a title at 0 s is drawn over the intro.

Words are ordinary text rows, never in the picture. Placing takes the words of every language at once.
Switching writes the wording of the new language into the same rows, so colors, fonts, places and stars
stay, and the media file is the same one.

## Wire contract

All under `/plan-items/{item_id}/illustrated-intro`, and all need `EFFECT_GROUPS_ENABLED` on for her.
Asking the price, buying and placing also need her account in `SCENE_CLIPS_USER_IDS`, an app that sends
`effectGroups` and `sceneClips` and a protocol from `SCENE_CLIPS_MIN_CLIENT_PROTOCOL` on, and a server where a Save takes added media
(`PHONE_EDITOR_MEDIA_ENABLED`, `VISUAL_BLOCKS_ENABLED`). Reading, switching the language and removing do
not, so an intro that is there can always be taken out. A refusal is `{code, message}`: 404 when the switch is off or there is no intro, 426
`unsupported_client`, 409 for the rest.

| Request | Body | Answer |
| --- | --- | --- |
| `POST /ideas` | `{wish, another}` | `{code, message, ideas: [{id, name, line, title, subtitle, start, seconds, estimate_usd}]}`. Buys no clip |
| `POST /ideas/{idea_id}/make` | `{tap, estimate_usd}` | `{take_id, state, placement, locale, words}`, the body of `POST` below. The same `tap` finds the same take. `placement` is `insert`, or `cover` when an insert would be refused |
| `POST /quote` (older apps) | `{placement, start: {media_id, source_s, zoom, center_x, center_y}, look: {source_object, texture, medium, destination}}` | `{version, attempt, seconds, estimate_usd, approved_digest, take_id}`. `take_id` is a take she already has at this quote |
| `POST /takes` (older apps) | the quote's body with its `version`, `attempt` and `approved_digest` | `{take_id, state}` |
| `GET /takes/{take_id}` | none | `state` is `making`, `ready` or `failed` |
| `POST` | `{take_id, placement, locale, words: {"en": {title, subtitle}}, sound_effect_id}` | the answer of `GET`. On an edit that has an intro only the picture and its place change |
| `POST /locale` | `{locale}` | the answer of `GET` |
| `GET` | none | `{can_make, intro}`. `intro` is `null` or `{group_id, placement, take_id, locale, locales, ends_on_opening}`. `can_make` is whether this app may ask for a price now |
| `DELETE` | none | the answer of `GET`, without an intro. The take stays in Visuals, and placing it again is free |

`ends_on_opening` is false when the first clip changed or the placement did, so the take no longer
ends on the picture that follows. It still plays. A new take is offered, never made.

One part is changed through `effect-groups` ([`video-groups.md`](video-groups.md)). Entrance and
rotation are the text row's own, changed with the text tools.

An older app that opens an edit with an intro keeps it. Its Save pins the same recipe, which needs no
capability beyond the ones an added video already needs, as for a scene clip placed before. Its editor
still shows an inserted intro as a 3 s photo.

## Framing and grade

`framing` is drawn, as the `source_crop` of the intro's own row (`effect_group_edits.picture_crop`). It
is measured on the provider's file, so it is moved onto our copy first. Only the side with the
provider file's orientation is drawn, zoom 1 or less is the whole picture, and without `sourceCrop` in
`PHONE_RENDER_VERIFIED_FEATURES` the field is `not_drawn`.

`grade` is drawn by the phone ([`clip-grade.md`](clip-grade.md)). Its four values are open once `clipGrade` is
in `PHONE_RENDER_VERIFIED_FEATURES` and the app sends protocol 80 or later. Until then they are
`unavailable`, reason `not_drawn`, and chat does not offer them.

## What the iPhone has to do

1. The six points of [`generated-scenes.md`](generated-scenes.md), "What the iPhone editor must do
   before the gate opens". They are what an inserted intro is, and the gate is the same one. Point 1
   matters most: the clip is a video of its own length, not a 3 s photo.
2. Send `estimate_usd` back when an idea is made, and poll the take. The app shows no price.
3. Offer the other placement once the intro is in the video. Kria chooses the first one.
4. After any answer here, read the draft again. The placing is a server revision.
5. Post the clip's `slot_id` (`scene-<asset id>`) back unchanged on Save.
6. Draw a grade in the editor's preview ([`clip-grade.md`](clip-grade.md)).

## On the iPhone

`IllustratedIntroCoordinator` ([`IllustratedIntro.swift`](../../src/apps/ios/Kria/Core/IllustratedIntro.swift))
talks to the routes and `IllustratedIntroPanel` shows them. The panel opens from Visuals ("Opening")
and from the intro's own moment ("Opening settings"). The openings are pictures to pick from, and the picked
one is shown over the editor's video with its title (Figma, "Kria AI visuals redesign", screen 18). Title, subtitle, stars, sound, framing and
colors are changed in the moment ([`video-groups.md`](video-groups.md), "The inspector").

What can go wrong, written before its tests. `IllustratedIntroTests` has the case for P1 to P10 and
P12, `IllustratedIntroUITests` for P2, P7, P10 and P11 on the screen. Pull requests do not run the screen
tests: the nightly and a manual CI run of the branch do (journey `kri-1828-illustrated-intro`).

- **P1.** The app sends a body the server does not take, or cannot read an answer.
- **P2.** The creator has to fill something in, or a clip is ordered by anything but "Make opening".
- **P3.** She says no to sending her picture, and it is ordered anyway.
- **P4.** She already has the clip and pays again.
- **P5.** A tap without an answer is sent as a new one, or a refused idea stays on screen.
- **P6.** The editor closes while the clip is made, and the clip or her words are lost.
- **P7.** A finished clip goes into the video by itself.
- **P8.** An edit of hers that is not saved yet is lost when the server writes the draft.
- **P9.** The preview shows other colors than the export, colors a clip of hers, or a record it does
  not know stops the editor.
- **P10.** A price is shown anywhere.
- **P11.** An action is cut off or has no name in Turkish at the largest text.
- **P12.** An app or an account that cannot make an intro sees a way to one.
- **P13.** The picked opening stays over the editor's video after the panel is closed, or once a clip is on its way.
- **P14.** "Make opening" makes another opening than the one that is marked and shown.
- **P15.** Another opening is picked, and its title shows over the picture of the one before while its own is read.

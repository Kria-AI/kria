# An effect on a cut (KRI-1827)

A generated clip replaces the picture across a cut in a Montage. Nothing else moves: the clips, the
length, the beats and every sound stay as they are. With a cut at 10 s and a 2 s effect, only the
picture in [9, 11) is replaced.

Off by default, behind the same switch and client token as [groups](video-groups.md):
`EFFECT_GROUPS_ENABLED`, `EFFECT_GROUPS_USER_IDS` and `effectGroups`. No protocol number.

## How it is made

The group's `cut` placement is the only record. Every compile of the phone recipe finds the cut
again and lays the accepted take over it as one silent full-screen overlay
([`phone_cut_effects.py`](../../src/apps/api/app/pipeline/phone_cut_effects.py)). The clips below
keep their full source ranges, so taking the effect out brings the hidden frames back.

- **Not a `Transition`.** Each of those overlaps two clips and shortens the video.
- **Not a stored `visual_blocks` row.** That is anchored to a second of the video, so a trim or a
  reorder would leave it on the wrong place. It is the same overlay in the recipe, worked out anew.
- **Found in the compiled recipe, not the plan.** The compiler may refit a clip's source window, and
  only the recipe says which frame the phone draws.

Times are whole frames at 30 fps. An effect of `n` frames covers `n` output frames. The frame before
and the frame after stay visible, and a take is made from exactly those two. They are already on
screen, so the take's own first and last frame are not played: it needs `n + 2` frames.

A provider sells whole seconds, so the stored copy is stretched to that length, first picture to
last (`make_phone_copy(frames=)`). For a 2 s effect that is 2 s of video over 62 frames, which plays
about 4% slower. Other lengths are retimed more: a 0.5 s effect is made from
1 s and plays almost twice as fast, so whole seconds look best. A take of another length never plays: it would have to be cut short or held.

**Without a take the plain cut plays.** None of what the phone draws today fits as a stand-in: a
transition shortens the video, a blurred fill is one still, colour moments are the creator's own
lane, and an overlay fade is a fixed 0.15 s. So a placeholder costs nothing and the recipe is the one
without the effect.

## When it does not play

The plain cut plays, so the video can always be saved. The record stays, with its take, and
the effect comes back when the reason is gone. It never moves to another cut.

| Code | When |
| --- | --- |
| `effect_groups_disabled`, `unsupported_client` | The switch is off, or the app that saves does not name `effectGroups` |
| `not_a_montage` | Talking and Voiceover. Talking names its clips by position, so the ids there can point at another cut |
| `clip_missing`, `not_neighbours` | A clip was deleted, or something is between the two |
| `transition`, `scene_clip`, `full_screen_visual`, `timed_card`, `other_cut_effect` | Something is there already |
| `clip_too_short` | One frame of each clip has to stay visible |
| `protected_dialogue` | A sentence the creator chose to show is being said. Other speech is still heard, and is not a reason |
| `not_supported` | The phone's own recipe checks refuse it |
| `take_stale`, `take_length`, `take_unavailable` | There is a take and it cannot be used. `needs_review` is true |

The words, in English, Turkish and German, are in
[`cut_effects.py`](../../src/apps/api/app/services/cut_effects.py).

| The creator | The effect |
| --- | --- |
| Moves both clips together, or trims the far end of one | Goes with its cut |
| Trims at the cut, or puts other footage in a clip | `take_stale`: the take no longer meets the picture |
| Changes the length or the balance | `take_stale` |
| Splits a clip | Still plays when the part beside the cut kept the clip's id, otherwise `not_neighbours` |
| Deletes one clip | `clip_missing`, and the record waits |
| Deletes both and Saves | The record goes, and its files with it once no draft names them. Undo brings it back while a draft does |
| Saves from an older app | That video has the plain cut. The next Save of a newer app has the effect again |

Montage clip ids survive reorder, split and deletion, on the guided and on the authored clock.

**Stale** means the two boundary pictures or the length changed. `input_sha256` on the take names
both (file, source frame, crop, look). One source frame either way is accepted, because the first Save
moves an approved plan from milliseconds to whole frames. So trimming one frame at the cut keeps the take.

## Calling it

`cut_effects.py` has `add_cut_effect`, `change_cut_effect`, `remove_cut_effect`, `cut_effect_views` and
`boundary_frames`. Each change is one draft revision. They try the real Save on a copy, so what they
answer is what a Save does. A refusal is a `CutEffectRefused` with `code` and `message`; `"busy"` is a
turn in flight.

`boundary_frames` names each picture by file, source second and crop; it does not draw it. It gives
whole seconds and does not check them against what a model sells.

[transitions.md](transitions.md) is the flow the app uses: pictures, price, order, check and choice.
In a landscape video the take is ordered and played at 16:9.

To order a take from other code, pass `boundary_frames(...).metadata` as `metadata={"effect_group": ...}` to
`submit_video_job` and pay for `seconds`. Without the digest a take is stale at once.

`_cut_effects_v1` on the variant is private: the take's file, whether the app that saved can show the
effect, and what each effect did in the last Save.

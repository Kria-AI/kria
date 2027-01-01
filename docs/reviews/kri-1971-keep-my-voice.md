# KRI-1971: "Keep my voice" on a Talking video

## What the creator saw

2026-12-30, one 20.4 s clip with the creator speaking: "Keep my voice and the full length, don't cut
anything." The held first draft said "Couldn't do: Keep my voice." The creator confirmed the
exported video holds their voice.

## Why

`_talking_honest_receipt` (`app/kria/brief_checks.py`) answers every `audio` request it does not know
with "A Talking video can't do this". Two kinds of row ended there:

- "Keep my voice" with no fact, because nothing taught the brief writer how to file it;
- "keep the original camera sound" (`audio_intent: source_unchanged`), which is taught, but was only
  ever judged on a montage.

The saved brief of that run was not available here, so which of the two it held is not known.

## Fix

- The Main Creator is taught `audio_intent: voice_kept` for "keep my voice", on a Talking edit only.
- Both facts are judged by whether the take plays with its sound: on a draft from the plan and the
  upload's own sound check, on a finished video from the recipe the phone rendered.

| The Talking edit | "Keep my voice" | "Keep the original sound" |
|---|---|---|
| The take plays with its sound | Done | Done |
| A song, an effect or another clip is heard too | Done | "other sound plays over it" |
| The take is muted, or its file has no sound | "own sound is off" | "own sound is off" |
| Not known (no recipe; engine noise reduced) | "Have a look" | "Have a look" |

A sound request a Talking video really can't do ("louder voice") is refused as before. The brief
extractor's prompt is unchanged. No new sentence was added in any language.

Switch: `VOICE_KEPT_ASK_ENABLED`, default on. Off gives today's answers and today's prompt, byte for
byte: with it off the four pinned planner prompts keep their old digests.

## Ways this could fail (written before the fix)

They are listed at the top of `tests/kria/test_kri1971_keep_my_voice.py`, each with a test.

## Checks

`bash scripts/check-api.sh test tests/kria/test_kri1971_keep_my_voice.py`: the finished half runs the
real phone Talking worker and judges the recipe it pinned; a muted copy of that recipe is the
wrong-content control. With the switch off 19 of the 23 cases fail, the main ones with the reported
sentence. With it on all 23 pass.

Not covered: no live model was called, so how often the planner files "keep my voice" with the new
fact is not measured. A row it files with no fact is still refused. Not checked on a phone.

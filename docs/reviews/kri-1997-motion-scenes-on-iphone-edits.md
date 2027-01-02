# Photo scenes on iPhone edits (KRI-1997, second half of limit 8)

The iPhone engine could draw motion scenes and the app's Motion panel could make them, but every server path refused
them on a phone edit. This connects the two scenes the panel makes: the card stack and the film strip.

## What changed

- Save pins the chosen photos, then compiles the scenes onto the recipe for every kind of phone edit that takes a zoom
  pulse: guided / montage, Talking, Voiceover and authored.
- `validate_phone_pilot_recipe` trusts the verified-feature list instead of refusing every scene.
- The Motion panel shows on an iPhone edit while the server says Save can draw it.
- A trim moves a scene with its footage, and a cut under a scene keeps it one scene.

**Off by default.** `PHONE_MOTION_SCENES_ENABLED` stays false until someone has looked at both scenes on a real iPhone.
The steps are in `docs/runbooks/phone-rendering.md`.

## Checks

- `tests/kria/test_phone_motion_scenes.py`: the gate, Save on each kind of phone edit, later Saves, removal, trims,
  photos that were never pinned, other presets, and the switch turned off again.
- Not run: a real iPhone. Chat cannot make a scene yet; that would be a new operation.

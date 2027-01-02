# Zoom pulses on iPhone edits (KRI-1997, first half of limit 8)

Limit 8 of the approved limits list: the iPhone engine has code for camera pulses and motion scenes, production's
verified list names both, and the server refused both anyway. This change connects camera pulses. Motion scenes follow
separately.

## What was in the way

1. `validate_phone_pilot_recipe` raised for any recipe with a pulse, whatever the verified list said.
2. The lane was closed in the capability map, in chat, in authored edits and in the editor panel.
3. The engine drew one shape, a zoom in and out. The held zoom-in the cloud offers had no portable form.

## What changed

- Saving a phone edit compiles its `camera_effects` rows onto the recipe, with the cloud's clamps.
- `CameraPulse.easing` carries the held zoom-in. Both engines follow one curve fixture
  (`tests/fixtures/camera-pulses/parity-v1.json`). A plain pulse keeps its old bytes.
- Chat ops and the Camera FX panel open with the capability.
- A build older than `PHONE_CAMERA_PULSE_PROTOCOL` is not offered the lane, and is asked to update for a held zoom-in.

**Off by default.** `PHONE_CAMERA_PULSES_ENABLED` stays false until someone has looked at it on a real iPhone: no record
of that check was found. The steps are in `docs/runbooks/phone-rendering.md`.

## Checks

- `tests/kria/test_phone_camera_pulses.py`: Save on each kind of phone edit, the gate, old builds, chat, the shared curve.
- `CameraPulseTests`, `NativeEditorRenderCompilerTests`: the engine curve and the editor's own preview recipe (CI only).
- The request-following thread for "Add a camera pulse at 3 seconds." now reaches the operation, so its recorded refusal
  was dropped and it waits for a new recording.
- Not run: a live model, and a real iPhone.

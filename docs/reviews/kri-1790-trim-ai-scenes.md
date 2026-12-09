# Trim a placed AI scene like a clip (KRI-1790)

A creator trims a placed AI scene on the iPhone timeline with the same edge
handles as a clip. The leading edge cuts frames off the scene's start (it does
not slide the scene), the trailing edge cuts its end, and both stop at the
scene's own first and last frame, at the video's ends, at a card the Save would
refuse to overlap, and at 0.3 s. One drag is one Undo step. A scene that plays
as its own part of the video (paused take) and a Montage scene clip stay
locked. Contract: "Trimming a placed scene" in
`docs/pipelines/generated-scenes.md`.

Failure modes written before the code: a head trim slides instead of trims; a
head drag goes past the first frame; a tail drag goes past the last frame
(preview holds a frozen frame, export shows the speaker); a phantom Undo or a
phantom `clip_trim_start_s: 0` write; one drag making several Undo steps or
none; an overlap the Save refuses; a window under 0.3 s that the export drops;
a limit hit silently, or a hint that never clears; an uploaded video's edges
changing meaning; a segment becoming trimmable; scene identity unknown when
the edit opens; other lanes rippling or the audio changing; Undo/Redo not
restoring `clip_trim_start_s`.

## Local verification

- `KriaUITests/NativeSceneTrimUITests` passed on an iPhone 16 Pro simulator
  (iOS 26.5, 45 s). A full-screen scene placed at 1–2 s from 0.5 s into its
  2 s file:
  - a 0.5 s leading drag moved `start` and `from` together and kept `end`;
    the playhead, left on the trimmed-away second, showed her take;
  - dragging back past the first frame stopped at `start=0.5;end=2;from=0`
    with "Start of the scene", and the preview showed the scene's same frame
    there again;
  - two Undos restored each step;
  - the trailing edge stopped at `end=2.5` (the file's last frame) with "End
    of the scene", and a drag in, Undo and Redo restored it;
  - an uploaded video's leading drag kept `from=0` (Timing, not Trim).
- `KriaUITests/NativeSceneSegmentUITests` still passed: a paused-take scene
  shows no trim handle and its lock text.
- Native export: `generated-scene-render-e2e.py prepare --trim 1:0.8` put a
  4.0–6.2 s full-screen scene starting 1 s into its file over a 10 s
  talking take, the iPhone engine rendered it
  (`DeviceMontageRenderE2ETests/testTalkingHeadCutawayRendersOnTheIPhone`),
  and `check` passed all 13 checks. The covered frame is the trimmed frame
  (mean diff 1.5 against it, 105 against the frame an untrimmed slide would
  show; 57,330 pixels differ between the two). The speaker shows in the
  trimmed head and tail (2.6 against grey; the untrimmed controls are 86 and
  89). Her voice is unbroken under the scene (worst deviation 0.008; the
  one-second-silenced control is 0.96). The length is unchanged by the trim.
- Screen text: `localization.py check`, `scan` and `built` passed with the 4
  new strings in EN/DE/TR (`needs_review`).

No model was called. Not yet checked: a real iPhone, a picture-in-picture
scene stopping at a full-screen card, and Voiceover on a device.

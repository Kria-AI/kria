# KRI-1769: an overlay's Timing stops where its trimmed source runs out

Slice after Visuals Trim (#2712). Found in the review of the first Trim PR (#2689, Linear
comment 2026-12-05): an overlay's Timing was not limited by the source left after its trim
start, while a visual block's was. A long overlay then held its last frame
(`NativeEditorRenderCompiler`, `holdDuration: max(0, window - moving / playbackRate)`).

## State of the plan on main (8c65fbcc6)

| Slice (Linear plan comment) | On main |
| --- | --- |
| 1. Visuals Trim | Done in #2712 (`NativeEditorRetiming.swift` `footageTrimTarget`, `NativeFootagePanel` Trim button) |
| 2. Visuals Trim on phone-rendered edits | Offered (`canEditFootage`: `source_window` on device needs only the lane), compiler reads the trim; UI test `testPhoneRenderedVideoOffersCropTrimAndBackToVisuals` |
| 2b. Overlay Timing capped by the source left after trim | **This PR** |
| 3. Capability matrix, shared action list, one word for "Range" / "Trim" | Not done |
| 4. Background bars on the shared crop sheet | Not done (`NativeBackgroundCropView` uses `KriaCropEditor` directly) |
| 5. Add Clip / Replace on `FootagePickerView` | Not done |
| 6. One trim bar for song + SFX | Not done |

Seen while auditing, not changed here:
- Turkish "Trim" and "Crop" are both "Kırp" in `Localizable.xcstrings`.
- A phone timed card's Trim writes `source_end_s`, the device compiler reads only
  `clip_trim_end_s` for the end.

## Ways this could fail (written before the code)

1. A placement longer than the source left after its trim start is kept.
2. An explicit trim end is ignored and the cap uses the whole source.
3. The cap ignores the card's speed.
4. A photo is capped.
5. The timeline drag (`setVisualTiming`) still writes the longer placement.

## Change

`setMediaOverlayTiming` caps the end at start + (trim end, else source duration, minus trim
start) / speed, never under the minimum clip length. Same keys Trim writes: `clip_trim_*` /
`clip_duration_s`, `source_*` for phone timed cards. Photos, scenes the take pauses for and
cards with no known source length are unchanged.

## Checks

`Tests/KriaTests/NativeVisualTrimTests.swift`, three new tests. On the red commit (`3e0ff42ae`,
actions run 51848471121) all three fail as expected (end left at 4.5 / 5 / 3 / 3.5 s instead of
2.5 / 4 / 1 / 1.5 s). On the fix (`babec19f0`, run 51852109230) all eight Visuals Trim tests
pass twice each. No phone has run this.

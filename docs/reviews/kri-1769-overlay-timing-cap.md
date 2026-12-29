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

## Review follow-up (Tadic, #prs 2026-12-26)

Two more ways this could fail, written before the code:

6. A phone timed card's Timing is capped by `source_start_s`/`source_end_s`, but the render ignored
   `source_end_s` (`NativeEditorRenderCompiler` read only `clip_trim_end_s`). A card saved longer than
   its trim, by the server or an older build, played seconds the creator had trimmed away.
7. At 2x, the source left after a late trim start can be shorter than the shortest clip
   (`EditorLimits.minClipSeconds`, 0.1 s). The card then kept 0.1 s, and the render silently held the
   last frame for the difference, while the cap claimed to prevent exactly that.

Change:
- The compiler's overlay source end is `clip_trim_end_s`, else `source_end_s`, else the file's end.
- When less than the shortest clip is left, `setMediaOverlayTiming` moves the trim start back so the
  source fills the card at its speed (never before 0 s). The card then holds no frame.

A source that is shorter than the shortest clip at its speed as a whole still holds the difference.
At 0.1 s that means a 0.05 s file at 2x, which no Trim can avoid.

Tests, in `NativeVisualTrimTests`:
- `testAPhoneTimedCardPlaysOnlyItsTrimmedSourceRange`: compiles a card trimmed 1 s to 3 s, once saved
  longer than its trim and once after the editor's Timing cap. Source range, length and held time
  are checked against the compiler's real output.
- `testAShortTailAt2xStartsTheSourceEarlierInsteadOfHoldingTheLastFrame`.

## Second follow-up: keep the creator's trim (Tadic, #prs 2026-12-26; agreed 2026-12-27)

Moving the trim start back (failure mode 7's first fix) silently changed what the creator picked. Tadic
asked for the impossible timing change to be refused with the selected source kept. Ways the refusal
could fail, written before the code:

8. A Timing change still moves `source_start_s` (or `clip_trim_start_s`): the creator's trim is lost.
9. The refused change still lengthens the card, so the render holds the last frame for longer.
10. The refusal blocks a shortening, which only brings the card closer to its source.
11. The refusal reaches a card with enough source left, which must keep the plain cap.

Change: when less than the shortest clip is left after the trim start, `setMediaOverlayTiming` keeps the
trim and refuses any Timing change that makes the card longer (its start and end stay as they were). A
move or a shortening, to no less than the shortest clip, still applies. The `startOverlaySourceEarlier`
helper is removed. Such a card still holds its existing difference until the
creator moves the trim, which is their choice.

Test: `testATimingChangeThatCannotFitTheTrimIsRefusedAndTheTrimIsKept` (8, 9, 10); 11 stays covered by
`testDraggingAnOverlayEndStopsWhereItsSourceRunsOut` and `testAnOverlayLastsNoLongerThanTheSourceLeftAfterItsTrimStart`.

## Third follow-up: tell the creator why (Tadic, #prs 2026-12-27)

A silent refusal looks like a broken slider. Ways the message could fail, written before the code:

12. A refused change shows no message, so the creator sees the card not move and no reason.
13. The message stays after a change that applied (a shortening, a move, another card), so it blames the wrong edit.
14. The message shows for a plain cap (enough source left, the end stops at the source), which is not a refusal.
15. The message is English-only on a German or Turkish phone.

Change: `NativeEditorSession.mediaOverlayTimingMessage` is set when `setMediaOverlayTiming` refuses a longer
card and cleared by the next Timing change that applies and after 6 s. The inspector's Timing section shows it
under the sliders of the card it is about, and the editor's top notice shows it after a drag on the timeline.
German and Turkish are in the catalog (`translated` since `c457ad3dd`).
The German text said "Zuschnitt", which is Crop in this app; it now says "Kürzen", the Trim button (approved by Yasin,
2026-12-28).

Test: `testATimingChangeThatCannotFitTheTrimIsRefusedAndTheTrimIsKept` (12, 13) and
`testDraggingAnOverlayEndStopsWhereItsSourceRunsOut` (14). 15 is the catalog `check`.

## Fourth follow-up: real phone edits and the real timeline drag (own review after the merge with main, 2026-12-27)

The limit worked in the tests and not where a creator meets it. That place is the timeline's edge drag: since #1018 a
selected card opens the Visuals panel (`routeSelection`), so the Timing sliders (`NativeSelectionInspector`) are not
shown for a card today. They share the limit and are tested, for when a screen offers them again. Written before the code:

16. A phone edit's cards carry a trim start and no length: `phone_subtitled_editor.sections_from_lanes` writes no
    `clip_duration_s` or `clip_trim_end_s`, and `SubtitledOverlayCard` (`phone_timed_cards`) has no source end or
    duration field. `overlaySourceSecondsLeft` then returned nil, so a real card was never capped, refused or
    explained. The earlier tests passed because their fixtures add a length the server does not send.
17. An edge drag on the timeline writes the card's bounds itself (`updateTimedEdit`, `setTimedBounds`). It does not go
    through `setVisualTiming` / `setMediaOverlayTiming`; `setVisualTiming` has no caller in the app. Failure mode 5 was
    tested on the function the timeline does not use.
18. A card whose file has not been read yet is cut to a guessed length, or to the length of the file it had before.
19. Moving a card, which changes no length, shortens or refuses it.
20. The reason's notice opens under the finger and pushes the timeline down mid-drag (it is a top inset of the editor).
21. Opening a card's panel sets its sliders, which hands `setMediaOverlayTiming` the card's own times. A card the server
    left longer than its source (its compile shortens it, the row does not) is cut and the edit marked changed. The
    same call takes away the reason of a refused drag just when the creator opens the card to act on it.

Change:
- The length of the file the preview plays counts too, and the smallest known end wins. It is the lookup a generated
  scene's trim (KRI-1790) and the Trim sheet already used, now one helper (`cardMedia`). Until the file is read, a phone
  edit's card stays unlimited, as before.
- The limit moved to `fitOverlayToSource`, which the Timing sliders and the timeline's edge drag both call. A refused
  drag says why once the finger lifts. A move never runs it. A generated scene keeps its own trim (KRI-1790).
- Times equal to the card's own change nothing, and leave a shown reason up.

A leading edge dragged earlier at the limit brings the end along, as it does for a visual block.

Tests, in `NativeVisualTrimTests`, on rows copied from the two server writers:
- `testAPhoneEditsCardStopsWhereItsFileEndsThoughItsRowCarriesNoLength` (16, 18)
- `testDraggingACardsEdgeOnTheTimelineStopsWhereItsSourceRunsOut` (16, 17)
- `testATimelineDragThatCannotFitTheTrimIsRefusedAndSaysWhy` (17, 19, 20)
- `testHandingACardItsOwnTimesChangesNothing` and `testOpeningTheCardKeepsTheReasonItWasRefused` (21)

Runs, iPhone 17 simulator (iOS 26.5), 2026-12-28, after the merge with main:
- Without the fix: the first three fail (the end stays at 3.5 s instead of 2.5 s for both kinds of card, sliders and
  drag; the drag that cannot fit applies and says nothing). The ten older tests pass.
- With the limit, without the last change: only the two tests of 21 fail (the card is cut, Undo is offered, the reason
  goes).
- With both: all 15 pass, and 722 neighbouring tests (session, render compiler, fixtures, gestures, visuals, cutaways,
  intro styles, backgrounds, speaker background, media view).

A second review, by an agent that had written none of this, found no fault on phone edits. From it:
- The refusal's notice hid "Some of your edits were replaced. Undo to restore them" when both came within 6 s. That one
  now goes first. The order of the notices has no automated test.
- Not changed: a sped-up card of a cloud-rendered edit cannot be made longer, since the server derives its
  `clip_trim_end_s` from the card's window (`MediaOverlay._sanitize_trim_pair`). Speed is not offered on phone edits,
  their rows carry no trim end, and cloud rendering is off.
- Not changed: a card already at its source's end does not move when its edge is dragged out, and nothing says why. The
  reason is shown only when less than the shortest clip is left.

Not tested: 18's second half, a replaced card whose new file is still unread. `cardMedia` returns no length for it.

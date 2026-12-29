# The timeline crawled at its edge on a device that draws slowly (KRI-1940)

## What was seen

`NativeEditorInspectorUITests.testDraggingTrailingClipHandleToRightEdgeAutoScrollsPastVisibleWindow` drags the end of a
clip to the timeline's right edge, rests there for 1.5 s and needs the clip to grow by more than 3 s. On some hosted Macs
it fell just short in all three attempts, on changes that do not touch this code:

| Run | Grew by |
|---|---|
| Nightly on main `5a4553e4f`, 2026-12-23 (51196150839) | 2.793, 2.732, 2.782 s |
| #2934 on `f82bed0f5`, 2026-12-27 (51998639475, attempt 3) | 2.862, 2.998, 2.772 s |

## The question: a slow phone, or only the test?

A slow phone. The test was right.

While a finger rests in the 56 pt zone at the edge, the timeline scrolls itself once per drawn frame, by speed times the
time since the last frame. `NativeEditorInteraction.edgeAutoScrollStep` counted at most 1/30 s of that time, to keep a
stall from jumping the timeline. A device that draws fewer than 30 frames a second loses the rest of every frame.

Measured on the local iPhone 17 simulator with every frame slowed on purpose. The finger does the same each time and is
in the edge zone for 3 s:

| Time per frame | Frames in the zone | Clip grew, before | Clip grew, with the fix |
|---|---|---|---|
| 43 ms (nothing slowed) | 71 | 9.3 s | 11.4 s |
| 81 ms | 38 | 5.5 s | 11.6 s |
| 128 ms | 24 | 3.6 s | 11.4 s |
| 176 ms | 18 | 2.9 s | 11.3 s |
| 295 ms | 11 | 2.1 s | 12.1 s |

The hosted 2.7 to 3.0 s fit a Mac that needs about 0.18 s per frame. Even the Mac that nothing slowed lost a fifth.
What no simulator shows: how many frames a real iPhone draws there, so how much of this a creator has felt.

KRI-1602 fixed the same fault in the clip picker and listed the editor's timeline as already right. It was not, because
of the cap.

## Fix

- The step counts the time that really passed. What is capped is the distance: one tick never moves more than a quarter
  of the visible timeline, so a stall still cannot carry the creator away from what she was looking at.
- A long step can run past the end of the footage. The timeline now stops where the dragged edge stopped, so the handle
  stays under the finger. Before, it could stop one (small) step too far.
- The song timeline in the chat, where takes are moved along a song, uses the same step and gets the same speed.

At 30 frames a second and more, the speed is what it was. No flag, no new text, no server change.

## Failure modes, written before the fix

| Mode | Test | Without its part of the fix |
|---|---|---|
| 1. The time of a tick is capped, a slow device crawls | `NativeEditorInteractionTests.testEdgeAutoScrollCoversTheSameTimelineWhateverTheFrameRate`, and on screen `NativeEditorInspectorUITests.testAClipHandleStaysUnderTheFingerWhenTheFootageRunsOutAndFramesAreSlow` (6 frames a second) | both fail |
| 2. A faster display scrolls faster | the same unit test, at 120 Hz | guards |
| 3. One long stall jumps the timeline | `…testEdgeAutoScrollStepConvertsSpeedToSecondsAndNeverPassesAQuarterOfTheTimeline` | fails with the old cap: another limit |
| 4. No time passed, or time went backwards | the same test | guards |
| 5. The limit breaks scrolling to the left, or small steps | the same test | guards |
| 6. A long tick runs past the footage and leaves the handle behind | `…testEdgeAutoScrollStopsTheClockWhereTheDraggedEdgeStopped`, and the same UI test | the unit test fails every time, the UI test 2 of 3 |
| 7. An edge that can go no further keeps the timeline moving | the same two tests | guards |

The slow frames come from a debug-only launch option, `-ui-testing-editor-slow-edge-scroll <seconds>`. It makes every frame
of the edge scroll take that much longer, so a fast Mac shows what the slow one did.

The old test is unchanged: same drag, same 1.5 s, same 3 s, same leading-handle check at its start.
`testLongPressDraggingTextBlockToRightEdgeAutoScrollsPastVisibleWindow` only asks that the block and the clock moved, so
one frame is enough for it; it had the same slow scroll but could not fail from it.

## Runs

Local iPhone 17 simulator (iOS 26.5), 2026-12-27 and 28, on main `cc1af2dec`.

| Version | Result |
|---|---|
| Without the fix | the new UI test fails 3 of 3: the clip grows by 5.3 s, not by the 18 s it has |
| Only the old time cap put back | unit tests of modes 1 and 3 fail |
| Only the stop at the footage's end taken out | the unit test of mode 6 fails; the new UI test fails 2 of 3 (the handle is 41 points behind the finger); in the third the last long step probably ended close to the end |
| Edge scroll switched off | the old test fails 2 of 2 |
| With the fix | the old, the new and the text block's UI test pass 5 of 5 each |

Next to it, with the fix: all 71 tests of `NativeEditorInspectorUITests` and all 35 of `NativeEditorInteractionTests` pass.
On main `f2c851e5c`, 2026-12-28: the three edge drags pass 2 of 2 each, and all 35 `NativeEditorInteractionTests` pass.

## iPhone check, after the next TestFlight build

Open a Montage with a clip that has unused footage. Drag the clip's end to the right edge of the screen and hold it
there. The timeline runs on evenly, and when the footage is used up it stops with the handle under the finger.

Without letting go, move the finger back to the middle, then to the left edge. The timeline stops when the finger leaves the
edge, the clip's end follows the finger at once, and nothing jumps. The older and slower the iPhone, the better.

No UI test covers that turn: XCUITest can drag one way and hold, not come back. The change does not touch the code that runs
when the finger moves (`updateAutoScrollX` stops the scroll outside the edge, `applyCompensatedDrag` places the clip's end).

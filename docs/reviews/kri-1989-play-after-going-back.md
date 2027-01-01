# Play after going back showed and played where the video stood (KRI-1989)

## What was wrong

Paused, the editor shows a drawn picture of the chosen second over a player that still stands somewhere else. Play sends the
player there, and keeps the picture up and the player muted until the video is there (KRI-1939). "There" was decided by two
things: what the compositor has drawn last, and the player's clock.

Going **back**, for example from second 8 to second 1, both said "there" at once:

- the clock says the target as soon as the seek is sent, long before it lands;
- the last frame drawn, of second 8, is past second 1, and only a frame from *before* the target was turned away.

When the new frame was late, the picture was given up 13 to 25 ms after the tap with the old frame still under it, and the old
second was on screen until the new one came. When the player already played on from there, its old sound could be heard.

The server's finished video has no compositor to ask. Its clock alone decided, so it was unmuted before its seek had landed.

## Measured on `90ef50e42`, before the fix

A test video with another colour and another tone at second 8 (yellow, high) than at second 1 (green, low). Play tapped on second
1, the player standing at 8. Local iPhone simulator.

| Case | Rounds | Seen or heard |
|---|---|---|
| Nothing held up | 8 | the right picture and sound in 8 of 8 |
| The new frame comes 1.2 s late | 8 | second 8 on screen for about 1.1 s in 8 of 8 |
| The player plays on from 8 until the seek gets through | 3 | the sound of second 8.3 heard in 2 of 3 |
| The finished video, the same | 5 | no old sound heard, but unmuted 51 to 74 ms before the seek landed in 5 of 5 |
| Going forward, 1 to 8 | 8 | right in 8 of 8 |

## Fix

- When Play sends the player back, the compositor's frame receipt notes the second it stood at. Until a frame from *before* that
  second is drawn, what the player shows counts as old, whatever its clock says, and also after the seek has landed.
- A slow phone can skip every frame up to where the video stood. Then it has to have played and drawn on past it.
- Less than 0.15 s back, about four frames, old and new cannot be told apart. Nothing changes there.
- The finished video counts as there once its clock has moved on from the target by two frames, as it already did for a swap
  (`liveVideoShowsItsSecond`), or once the seek has landed.
- Going forward nothing changes.

## Failure modes

| # | Mode | Test | Without the fix |
|---|---|---|---|
| 1 | The new frame is late: the old second is seen | `testPlayAfterGoingBackNeverShowsWhereTheVideoStood` (8 to 1) | fails, 3 of 3 |
| 2 | The same for a step shorter than the half second the clock check allows | the same test (6.05 to 5.6) | fails, 3 of 3 |
| 3 | The player plays on before the seek gets through: the old second is heard | `testPlayAfterGoingBackIsNotHeardFromWhereTheVideoStood` | fails, 2 of 3 |
| 4 | The finished video is unmuted before it is there | `testPlayAfterGoingBackInAFinishedVideoIsNotHeardFromWhereItStood` | fails, 5 of 5 |
| 5 | AVPlayer leaves the seek's completion out: the picture stays for good | `testPlayAfterGoingBackUncoversTheVideoWithoutASeekReport` | passes, guards the fix |
| 6 | Uncovered on the old frame once the clock gets to it, then the picture jumps back | the same test as 2. Found with the first version of this fix | |
| 7 | The first sound is cut because it stays muted for too long | 3 and `testAnOrdinaryPlayIsHeardFromItsSecond` | |
| 8 | A lost seek no longer says so | `testAFinishedVideoWhoseSeekIsLostStopsAndPlaysAtTheNextTap`, `testALostSeekToASecondTheVideoHasLongPassedSaysSo` | |

## Runs with the fix

Local iPhone simulator, `-testLanguage en`.

| What | Result |
|---|---|
| `NativeEditorPreviewSwapPictureTests`, `NativeEditorSessionTests`, `NativeEditorPlaybackFrameReceiptTests`, one run | 548 of 548 |
| The four new tests, ten times each | 40 of 40 |
| The four new tests and six neighbours, three times each, with the app given a twelfth of the time | 30 of 30 |

## The HDR test's video was too short

`testPlayWhileAnHDRClipIsConvertedKeepsThePictureUntilTheVideoPlaysFromIt` failed 2 of 3 at a twelfth of the speed on main
`c5198d916`, at its last check that the video still plays. Repeated with the clock logged, a 3.6 s video failed once in five, at
3.60 of 3.60 s: it had rightly stopped at its end. A 9.6 s video passed 5 of 5. The first two failures had no clock in their log,
so that they had the same cause is likely but not proven. The clip is now 8 s instead of 2 s. Every assertion about frames, sound,
seek and playing is unchanged.

## What a simulator cannot prove

How late frames and seeks are on a real iPhone.

## iPhone check, after the next TestFlight build

With the sound on, play a video for some seconds, pause, go back to an earlier second and tap Play at once. About ten times, with
long and short steps back. Each time it starts from the second on screen: no picture and no sound of the later second.

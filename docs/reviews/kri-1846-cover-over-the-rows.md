# KRI-1846: the chat's rows turn almost invisible with the keyboard up

## Report

TestFlight 2273 (contains #2815), iPhone 14, a Montage chat of about 118 events, 2026-12-26. Right after a second
message was sent while Kria was still working, every row in the chat dropped to about 14% of its strength for 4.3 s,
then came back in one step. Two other sends in the same recording showed it for about 0.07 s.

## Cause

The rows are fully drawn. A paper-white cover is laid over them: the bottom scrim of `kriaScrollEdgeFade` (#2845), a
24 pt gradient that continues at `paper.opacity(0.86)` behind the composer. 14% is what 86% paper leaves.

`edgeOverlay` was one stack: header blur, spacer, gradient, then a block as tall as the bottom inset (composer plus
keyboard), with `.ignoresSafeArea()` on the stack. The overlay is laid out in the room between header and composer
first, and the stack cannot be shorter than its fixed parts (header + 24 + bottom inset). With the keyboard up those
parts are taller than that room, and iOS then grows the overlay by less than the full safe area. The stack ends well
above the screen's bottom edge, and the cover with it lands on the rows.

Measured on the iPhone 17 simulator (iOS 26.5, screen 874 pt), bottom inset as reported by the scroll view:

| Moment | Bottom inset | Cover should start at | Cover started at |
|---|---|---|---|
| keyboard down | 98 | 752 | 752 |
| keyboard up, reader scrolled up | 399 | 451 | 291 |
| keyboard up, second message waiting | 399 | 451 | 260 |
| the same, once the waiting bar's inset landed | 430 | 420 | 198 |

A clear view with no fixed parts, extended the same way in the same place, measured the full 874 pt each time. In the
phone recording the gradient runs from 137 to 161 pt and the header blur sits 12 pt too high, in all three sends: the
same overflowing stack.

The cover shows only while content is hidden below the composer. So the fault needs no second send: with the keyboard
up, scrolling up a little gives it every time. A send does it because the waiting bar takes 31 pt of room before the
chat is pinned to its end again. On the simulator that lasted 0.03 to 0.06 s.

It can also stay. The paper was as tall as the bottom inset the scroll view last reported, and that report can go stale:

- iOS 26.5, back in the main chat from the editor after a send in its chat sheet: the keyboard is gone, the chat still
  reports a bottom inset of 399 instead of 98. On the old layout the paper lay up to 301 pt over the rows and the watch
  fired twice, so for more than 300 ms each time.
- iOS 18.3, hosted view: 300 ms after the composer shrank from 424 to 98 the paper still lay 295 pt over the rows.

Both are gone with the fix, which does not use the reported inset. Whether a stale report is also what held it for 4.3 s
on the phone is likely but not proven (see Gaps).

## Failure modes, written before the fix

The list came first; the tests were then written and run on the old layout. The row about the editor came out of those
runs, and the last row was covered already.

Failure modes for KRI-1846 (after fix #2)
- keyboard up, reader scrolled up a little -> rows between header and composer keep full strength | covered by ChatBlankViewportUITests/testReadingBackWithTheKeyboardUpKeepsEveryRowAtFullStrength
- keyboard up, a second message waits and the bar grows the composer -> the cover never climbs over the rows, not even for a frame | covered by ChatBlankViewportUITests/testSendingWhileKriaIsStillAnsweringInALongMixedChatKeepsTheRowsDrawn (cover check)
- Chat/Editor switch shown, iPhone 14 sizes (header 149, composer and keyboard 424, screen 844) -> cover starts at the composer | covered by ScrollEdgeFadePlacementTests/testTheCoverStaysBelowTheRowsWithTheKeyboardUp
- room between header and composer smaller than the header (largest text, long note over the waiting bar) -> cover starts at the composer | covered by ScrollEdgeFadePlacementTests/testTheCoverStaysBelowTheRowsInASmallRoom
- keyboard down -> the scrim still covers what runs behind the composer, to the screen's bottom edge | covered by ScrollEdgeFadePlacementTests/testTheCoverStillFillsTheComposerToTheScreenEdge
- the composer grows (waiting bar) or shrinks (keyboard goes) while the reported inset is a step behind -> the cover is never laid out above the composer, not even once | covered by ScrollEdgeFadePlacementTests/testTheCoverFollowsTheLayoutWhenTheComposerGrowsAndShrinks
- Reduce Transparency, keyboard up -> the mask neither cuts rows off nor moves the top fade | covered by ScrollEdgeFadePlacementTests/testTheReducedMaskKeepsTheRowsWithTheKeyboardUp
- rows on screen but under the cover for 300 ms -> the chat watch reports it | covered by ChatBlankViewportTests/testRowsUnderTheCoverAreReported
- back in the main chat from the editor, the reported inset still the keyboard's -> the cover starts at the composer in both chats | covered by EditorChatSheetUITests/testComingBackFromTheEditorAfterASendKeepsTheMainChatDrawn
- no row drawn at all (lazy stack lost its place) -> the chat watch reports it | covered by ChatBlankViewportTests/testABlankChatIsReportedOnceItHasLastedTheThreshold

## What changed

- `kriaScrollEdgeFade` lays its full-screen bands (header blur, material bottom band, Reduce Transparency mask) out over
  a clear view that ignores the safe area (`FullScreenBands`), not as an overflowing stack that ignores it itself.
- The chat's paper scrim is laid out against the composer's top edge: the gradient sits on it, the 0.86 paper grows down
  from it through the composer and the keyboard. Its size no longer comes from the scroll view's reported inset, so that
  number (`insetBottom`) and the `aboveBottomInset` switch are gone. Looks and strengths are unchanged.
- The modifier reports how far the solid paper reaches over the rows. `ChatBlankViewportWatch` takes more than 24 pt as
  "no readable row": 300 ms of it gives the same report as a blank chat (`chat.blankViewport`, the `chat-layout` log line
  and the `chat-blank-viewport` diagnostics record), with a new field `covered` (pt). `visible=0` is a chat with no
  rows; `visible>0 covered>0` is rows under the paper. Before this change the watch counted rows on screen only, so it
  could not see this fault: on TestFlight 2273 it stayed silent by construction.
- DEBUG only: counters `chat.<surface>.coverOverRows` (the furthest since launch) and `chat.<surface>.coverMeasured`.

## Evidence

iPhone 17 simulator, iOS 26.5, arm64, offline fixtures, 2026-12-26. "Old layout" is `ScrollEdgeFade.swift` as on main
with only the new measurement added, so a test fails on the fault and not on a missing counter. "Half-fix" lays the
bands out over a full-screen clear view but still sizes the paper from the scroll view's reported inset.

| Test | Old layout | Half-fix | Fixed |
|---|---|---|---|
| `ScrollEdgeFadePlacementTests` (5, pixels of a hosted view) | 5 fail: rows at 0.14 to 0.91 of their strength, paper up to 326 pt over them | 1 fails: `…WhenTheComposerGrowsAndShrinks`, 326 pt for one layout as the keyboard goes | 5 pass, 0 pt |
| `ChatBlankViewportUITests/testReadingBackWithTheKeyboardUpKeepsEveryRowAtFullStrength` | fails: 160 pt, the lower rows without ink, the watch fires once | not run | passes: 0 pt, watch silent |
| `ChatBlankViewportUITests/testSendingWhileKriaIsStillAnsweringInALongMixedChatKeepsTheRowsDrawn` | fails: 222 pt. Its pixel samples alone passed (0 blank stretches in 18) | not run | passes: 0 pt |
| `EditorChatSheetUITests/testComingBackFromTheEditorAfterASendKeepsTheMainChatDrawn` (cover check added) | fails: main chat 301 pt, editor's chat sheet 44 pt, the watch fires twice | not run | passes: 0 pt in both |
| `ScrollEdgeFadePlacementTests` on iOS 18.3 (iPhone 16) | 5 fail | not run | 5 pass, 0 pt |

![Reading back with the keyboard up: old layout left, fixed right](kri-1846/reading-back-keyboard-up-before-after.png)

With the iPhone 14 sizes of the recording (screen 844, header 149, composer and keyboard 424) the paper lies 261 pt over
the rows on the old layout, where the recording shows it: the strength read at 151 pt (0.38) puts the gradient's top at
about 135 pt; in the recording it is at 137 pt.

**The pixel tests under a system prompt.** Their first full CI run (12-27) failed all 5 before drawing anything: they
waited for an active app. On a fresh simulator `BackgroundUploadRetryTests` brings up the Photos permission prompt, nobody
answers it, and the app stays inactive from then on. Repeated locally with permissions reset, that suite first: waiting
for an active app fails 5 of 5 with CI's message; taking the inactive app, which is drawn just the same, passes 5 of 5.

**Reading back still works.** On the overloaded Mac the reading-back test first failed on the fixed layout because the
chat did not move under the drag. To tell a fault from a stall, the same 120 pt drag was repeated on both builds, one
simulator, alternating, load average 5 to 12. On the fixed layout it moved the chat 105 pt in 18 of 18 drags; on the
old one 105 pt or more in 22 of 24, and 79 and 88 pt in a run where the app stalled for up to 1.4 s. (An eighth run, on
the fixed layout right after the simulator booted, never got past the project drawer and has no drags.) The test now
repeats a drag that came up short; what it checks about the rows is unchanged.

## Gaps

- **Why it lasted 4.3 s on the phone is not proven.** The recording shows the paper clearing in one step without the rows
  moving, which fits a stale report from the scroll view being replaced (Cause), but the phone logged no numbers. With
  this fix that state leaves only the 24 pt gradient above the composer, which is what the chat looks like whenever
  something is hidden there.
- **Not checked on a real iPhone.** Owed on the first TestFlight build with this change: a long chat with the keyboard
  up, scrolled up a little (rows stay dark), then the queued sends of the recording; export diagnostics and look for
  `chat-blank-viewport` records. `visible=0` there is the fault below, `covered>0` would be this one again.
- **A chat with no rows at all is a different fault and stays open.** The TestFlight 2244 recording of 12-19 shows no
  rows where this one shows faint rows. It was also seen twice on the simulator on 12-26 while the Mac was overloaded:
  a 100-row chat opened white with the paper at strength 0, once on unchanged main code at a load average of about 80
  (`trigger=growth offset=9272 viewport=670 height=10048 rows=100 visible=0 budget=6`), once with the fix at about 40.
  The watch reported it both times.
- **Chats that open empty** after quick switching between chats (a second TestFlight 2273 recording of 12-26) are a
  third fault. The transcript is hidden until it has loaded and nothing is drawn in its place; this fix does not touch
  that, and it is followed up separately.
- **What the watch can and cannot see.** It compares the paper with the room between header and composer that SwiftUI
  lays both out in. In this layout the answer is 0 by construction; it is a guard against a layout that stops being so,
  shown to fire on the old one. A fault that moves room and paper together, away from the real composer, would read 0
  too. The pixel tests would see it, a phone would not report it.

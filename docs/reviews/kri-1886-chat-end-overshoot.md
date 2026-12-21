# KRI-1886: the chat rests past its end after scrolling to the newest message

## Symptom

`CreationUITests/testEditorChatDraftPersistsWhenReturningToTheMainChat` fails at
`kria.waitForExistence(timeout: 15)`: the editor never opens after the test taps
"Open editor".

| Run | Leg | Result |
| --- | --- | --- |
| main nightly full iOS run 50542014783 (`6308e3abe`) | ui leg, job 155953362115 | 3/3 failed |
| #2831, run 50513097075 | ui-3 | 3/3 failed |
| #2696, run 50468256731 | ui-3 | 2/3 failed, 3rd passed |
| 12-13, 12-15 full runs | ui-3 | passed |

Main's push CI does not run this test; only the nightly full iOS run on main does.

## What the CI attachments show (#2831, ui-3, iteration 1)

- **The tap:** the synthesized tap was at (245.5, 599.33) in all three iterations, read
  from the "Synthesized Event" plists.
- **Before the jump:** in the screen recording, "Open editor" is centred at y ≈ 599
  until about 5.4 s.
- **The jump:** at about 6.0 s the transcript moves 70 pt up and 16 pt left, and the
  text then touches the screen edge. This happens after XCUITest found the button and
  before it touched.
- **The miss:** the tap at about 6.35 s lands on empty space. The transcript stays
  shifted for the rest of the test.
- **Final accessibility snapshot:** it still shows the main chat, and the scroll
  content's frame is at x = -16.

## Measured mechanism (iPhone 17 Pro simulator, iOS 26, local)

The debug build logged `onScrollGeometryChange` (content size, offset, container,
insets), every `scrollToEnd()` call, the `ScrollPosition` value, and SwiftUI
`_logChanges()`. In the main chat, the header inset is 164 and the composer inset
is 98.

1. **Rows get measured.** XCUITest's accessibility snapshot makes the lazy stack
   measure rows it had only guessed, so the content shrinks from 1466 to 1266 pt.
   `BottomLayout` sees the height change and calls `scrollToEnd()`.
2. **The scroll overshoots.** `scrollPosition.scrollTo(edge: .bottom)` lands at
   offset **(16, 560)**. The real end is (0, 1266 − 612 − 164) = **(0, 490)**.
3. **SwiftUI clamps.** About 25 ms later the offset is clamped to (0, 490), but the
   binding still holds `edge: .bottom`.
4. **A redraw puts it back.** About 20 ms after that, `CreationWorkspaceView:
   _eventLog changed` re-renders `ChatConversationScroll`. The offset goes back to
   **(16, 560)** without any `scrollToEnd()` call, and stays there.

| Build | Overshoot after `scrollTo(edge:)` | Stuck at the overshoot after a redraw |
| --- | --- | --- |
| main (`6308e3abe`) | (16, +70): inset 98 − padding 28 | 4 of 6 runs |
| before #2787 (`71d21046b`) | (16, +88): inset 116 − padding 28 | 0 of 5 runs |
| main, lazy stack not a scroll-target layout | none: lands at (0, 490) | — |
| main, `scrollTo(id: newest rows, anchor: .bottom)` | 28 pt short; editor sheet with keyboard leaves the ready card under the keyboard (test fails at the sheet's "Open editor") | — |

The overshoot is older than #2787. The scroll-target layout has been there since #2575,
and the edge scroll since before that. #2787 is what makes a redraw land in the window
right after the clamp. Locally the shrink happens before XCUITest's Find, so local runs
pass. On CI it happens between Find and the tap.

The lazy stack stays the scroll-target layout. The question jump needs it
(`scrollPosition.scrollTo(id:)`), and KRI-1780 depends on it to keep a reader's row
in place when a row above changes.

## Fix

`ChatConversationScroll` watches for an offset past the end, or off to the side, while
the position is still the programmatic bottom edge. When it sees one, it makes the
clamped end the position: `scrollTo(point:)` with y = content height − visible height.
A position's point is measured from the content's top, and the offset is measured from
under the top inset. The first local try passed the end offset (490) as the point and
landed at 326, which is 164 short and equals the top inset.

From then on, a redraw re-applies the exact end. The value the scroll view reports
carries the offset itself, not only the end. So a second jump that overshoots to the same
end at the same content height still changes the value and is corrected. With only the end
as the value, the change callback would not fire for it (review on #2844).

The correction acts only while the position is the bottom edge that `scrollToEnd()` set
and the reader is not scrolling. The question jump puts a message at the top by its id, so
it is expected to be untouched; its UI test in the full suite checks that. Growth after a
correction (a reply arriving) goes through the existing paths: each conversation update
calls `scrollToEnd()` again, and the `BottomLayout` height budget covers rows being
measured.

## Second race, found on the probe run (50633244366, `9fdd745ca`)

`testEditorChatDraftPersistsWhenReturningToTheMainChat` failed on attempt 1 and passed on attempt 2.

- **The recording:** the chat rests correctly at 7.0-7.5 s. By 8.0 s, right when XCUITest's existence check snapshots the app and the lazy rows get measured, the chat sits 70 pt up and 16 pt left. It stays there. The tap at 8.55 s lands at (245.5, 599.3), on empty space.
- **The final accessibility snapshot:** the content frame is at (-16, -560) with a height of 1266. That is exactly the edge overshoot, so the bottom edge is the position again.
- **Likely cause:** the measured rows change the content height. The `BottomLayout` follow handler and the overshoot watcher both act in that same layout. If the watcher's correction runs first and the follow handler then sets the bottom edge again, the overshoot comes back with the same offset and end. The watcher's value does not change, so it never acts again. This was inferred from the code and the final state, not logged.

**Change (`ChatConversationScroll`):**
- The follow handler now goes to the end it just measured, as a point (content height − visible height), instead of the bottom edge. A geometry callback never sets the edge, so the watcher's correction cannot be undone in the same layout.
- The other callers (load, conversation updates, the "Latest" pill, the deferred resize) keep the edge, and the watcher corrects it.
- When scrolling settles (phase idle), the last overshoot the watcher saw is corrected. This covers one that landed while the scroll view was moving, which the watcher skips.
- The changed file was type-checked locally against stand-ins for the app's own types. The fix has not been run yet.

## Third path, found on the repeat probe (50677135997, `959e00179`)

`testJumpingToLatestTwiceAtTheSameHeightRestsAtTheEnd` passed iterations 1 and 3 but failed iteration 2 on jump 1. After the "Latest" tap, "Open editor" rested at (101, 505.3) instead of the hand-scrolled end at (117, 575.3): 16 pt sideways and 70 pt past the end. It was still there a second later. The tap came 3.8 s after the last swipe, so the reader was not scrolling.

- **Likely cause:** the pill glides with an animated bottom edge, which overshoots. The watcher corrects mid-glide (to a point), but the glide carries on to its old target. Once it stops, the position is the point, not the edge, so neither the watcher nor the settle check acts again. Whether a run passes depends on when the correction lands in the glide, which explains passing on iterations 1 and 3. This was inferred from the code and the frames, not logged.
- **Change:** the pill glides to the end the watcher last measured, as a point. No animated edge is left. The watcher records the measured end on every offset or size change, and it falls back to the edge only if nothing has been measured yet.

## Fourth change, after repeat probe 50683835927 (`01d645ae1`)

The same test failed again on one iteration, at jump 2 this time, with byte-identical numbers: "Open editor" at (101, 505.3) instead of (117, 575.3). Those are the edge-overshoot numbers (16 pt sideways, past the end by the bottom inset less the 28 pt padding), not a mid-glide frame. The frame moved about 1.9 s after the tap, between two settle reads.

- **Ruled out:** the glide hypothesis behind `01d645ae1` (the pill now sets a point). A point scroll cannot shift x.
- **What it implies:** something left the chat in the edge overshoot after the pill had set a point. The correction then stood aside, because the position was no longer `.bottom`. What did it is not known yet.
- **Change:** the correction now acts whenever the chat follows the end (`followsLatest`) and the reader is not scrolling, as well as while the position is the edge. A rest past the end or sideways is never right while following. Reading history (`followsLatest == false`) and question jumps are unchanged.
- **Evidence for next time:** Debug perf counters name every scroll-to-end call (`chat.end.load|follow|resize|request|update|pill`, `chat.end.edge|point`) and every correction (`chat.overshoot.fix.edge|point|view|other|byUser`, `chat.overshoot.skip.scrolling|reading`). The jump test prints them per jump as an activity, and in its failure messages.

## What the counters showed (probe 50692169542, `6f3fae598`)

- **Overshoot source:** no app scroll call happened in any jump window (no `chat.end.edge`), and the position was a point whenever the correction acted (`chat.overshoot.fix.point`). So iOS itself moves the chat into the exact edge-overshoot spot (+16 x, +70 y) while lazy rows get measured, as XCUITest's snapshots do. The `followsLatest` correction brought it back every time, and every jump rested at the hand-scrolled end. At large text it never overshot.
- **Draft test:** `testEditorChatDraftPersistsWhenReturningToTheMainChat` failed 1 of 3 iterations. Its tap, aimed 1.3 s after "Open editor" appeared, missed: the editor never opened, and the button's action is synchronous. Likely the snapshot that found the button read its frame mid-overshoot.
- **Agreed with review (Tadic, option A):**
  - The draft test waits for a stable frame (three equal reads, no fixed sleep, no retry) before its first tap.
  - The immediate tap keeps its own test, `testOpenEditorTappedAsSoonAsItShowsOpensTheEditor`. It logs whether the button action ran (Debug counter `chat.openEditor`) and the overshoot corrections so far.
  - That test is compared on main and on this head.
- **"Passed on retry" label:** in the probe summary it comes from `scripts/ios/ui_tests.py`, which counts every test with more than one Repetition as flaky. Under the probe's `-run-tests-until-failure -test-iterations 3`, three passing iterations are three Repetitions, so all-green tests are labelled "passed after 3 attempts". The raw log shows each iteration passing.

## Touch probes and scope (runs 50706255705 and 50719579370)

- **Two-arm probe (`1fecbc42c` vs main scroll code):** the stable-frame wait did not stop the draft test missing. The immediate tap also missed with main's `ChatConversationScroll.swift`. In every miss the button action ran 0 times.
- **Touch-landing probe (8 plain runs per arm):** this head opened 5/8, main scroll code 4/8.
  - Every miss on both arms: the touch began at the button's previous centre, (246, 599). 2–9 ms earlier the button had moved by exactly (−16, −70), offset 490 → 560, with no drag. So the touch began outside it, and the action never ran.
  - Here the correction had moved it back by touch-up; on main it stayed moved.
  - Every hit: the button had been still for 143–478 ms.
- **What it means:** the missed tap predates this change and has the same mechanism on both arms. This change corrects the overshoot after iOS sets it, and it cannot stop the jump that comes before a tap. That is now KRI-1894.
- **Scope (agreed in review):** this PR keeps the scroll correction and its scroll tests. The immediate-tap test, the draft test's stable-frame wait and the `chat.openEditor` counter moved to KRI-1894. Main's `testEditorChatDraftPersistsWhenReturningToTheMainChat` is unchanged here.

## Tests (KRI-1886, after review)

In `CreationUITests`:

- **`testJumpingToLatestTwiceAtTheSameHeightRestsAtTheEnd`:** the editor chat fixture.
  The reader scrolls back to the end by hand, which gives the true resting frame of
  "Open editor". Then three jumps run via the "Latest" pill, each from the same content
  height. After jumps 1 and 2 the frame must match the hand-scrolled end, sideways and
  vertically, once settled and a second later. After jump 3 the test taps at once, like
  the editor chat test, and the editor must open.
- **`testJumpingToLatestAtALargeTextSizeRestsAtTheEnd`:** the same at AccessibilityXL.
- **`testReplyArrivingAfterTheJumpToTheEndStaysInView`:** long history with a slow reply.
  Send jumps to the end, and the reply arrives after the clamp. The reply must be in view
  (hittable, not under the composer), and the "Latest" pill must not show.
- **Question jump:** `testCreativeCopyQuestionShowsOneQuestionAndCompactReturnLink`, which
  already exists, covers it.
- **Reader anchoring:** `testIncomingResponseDoesNotPullReaderFromScrolledHistory`, which
  already exists, covers it. Its launch and send moved into a shared helper, and its
  checks are unchanged.

## Remaining gaps

- **Local check of the final version:** not run locally. The shared Mac ran out of disk
  while linking, and local iPhone builds were then paused. The new tests were only
  type-checked locally (`swiftc -typecheck` over `Tests/KriaUITests`). Their evidence is
  this PR's full native UI suite.
- **Red first:** the new tests were not shown failing on main. That would take a
  tests-only CI run without the fix.
- **Physical iPhone:** a 10-tap check of "Open editor" on today's TestFlight build (main) is owed.
- **Draft test:** `testEditorChatDraftPersistsWhenReturningToTheMainChat` can still miss its first tap until KRI-1894 lands.

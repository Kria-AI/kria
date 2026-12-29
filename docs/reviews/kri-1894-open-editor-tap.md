# KRI-1894: a tap on "Open editor" as soon as it shows can miss

A creator taps "Open editor" on the Ready card the moment it appears, and nothing happens. The same missed tap fails
UI tests that open the editor (KRI-1903).

## Cause

The chat's lazy stack was a scroll-target layout (`.scrollTargetLayout()`). With one, iOS places the chat by the
stack's frame each time it lays out lazy rows again. The stack sits inside the transcript's 16/20/28 pt padding, so
that placement is 16 pt to the side and 70 pt past the end, until KRI-1886's correction puts it right. While a chat
opens this happens about ten times, for about one frame each (median 16 ms, longest 437 ms). A touch that begins in one
of those moments is outside the button, and its action never runs.

One recorded miss (main's scroll code): the button moved from (117, 575) to (101, 505), the touch began at (245, 599)
2 ms later, and the button was back 29 ms after that.

## What was tried

Local iPhone 17 simulator, iOS 26.5, `testOpenEditorTappedAsSoonAsItShowsOpensTheEditor`, plain iterations, no retry.
"Button moves" counts every change of the button's frame in the app, from its first frame on.

| Chat scroll code | Opened | Touches outside the button | Button moves per run | KRI-1886 corrections per run |
| --- | --- | --- | --- | --- |
| main (padding, scroll-target layout) | 7 of 8 | 1 | 26 | 8 to 13 |
| spacing as `.contentMargins` (this PR's first version) | 7 of 8 | 1 | 24 | 6 to 13 |
| main without the bottom-edge scrolls | 3 of 3 | 0 | 7 | 0 to 1 |
| main without the initial bottom anchor | 3 of 3 | 0 | 28 | 12 to 14 |
| main without the scroll-target layout | 3 of 3 | 0 | 4 | 0 |
| this PR | 20 of 20, then 20 of 20 without the touch log | 0 | 4 | 0 |

- `.contentMargins` did not help, so the first version of this PR was wrong.
- Three runs are too few to show that a tap never misses. The moves and corrections are what separate the rows: only
  removing the scroll-target layout takes the corrections to 0.
- On GitHub's Macs main's scroll code missed 4 of 8 (run 50719579370). They are slower, so more taps land in a jump.

## Change

- Neither lazy stack is a scroll-target layout any more. The 16/20/28 pt padding is main's.
- Two things needed scroll targets and now do without:
  - **"View question"** jumps through the `ScrollViewReader`.
  - **The blank-chat watch (KRI-1846)** asked iOS which targets were on screen. Each transcript row now says so itself
    (`chatTranscriptRow()`, `ChatVisibleRows`).
- KRI-1886's correction stays as a safety net. It can go once CI shows `chat.overshoot.fix.*` at 0 for a while.

## Ways it could fail, and what covers them

| Failure | Covered by |
| --- | --- |
| The tap still misses, or one tap runs the action twice | `testOpenEditorTappedAsSoonAsItShowsOpensTheEditor` (exactly one action, and the editor opens) |
| "View question" goes nowhere, stops short or snaps back when the row was never drawn | `testViewQuestionBringsAnOldQuestionOnScreenAndKeepsItThere` (new) |
| The watch calls a drawn chat blank after a send, a keyboard or a jump | `ChatBlankViewportUITests` |
| The watch calls a closed chat blank | `testComingBackFromTheEditorAfterASendKeepsTheMainChatDrawn` |
| The chat no longer rests at its end, or moves a reader | the KRI-1886 jump tests, `testIncomingResponseDoesNotPullReaderFromScrolledHistory` |

The fourth one happened while this was built: when the editor's chat sheet closed, its rows signed off after the sheet
did, and the closed sheet reported itself blank. The watch now stops listening when its transcript goes.

## Local run on the final code

iPhone 17 and iPhone 17 Pro simulators, iOS 26.5, no retry flags, on the app code of `f34bbe242` (it differs from the
build under test in one comment).

- **Tap:** 10 of 10, one action each, no corrections. The 10 before that ran on a build that differs only in the
  blank-chat watch.
- **Coming back from the editor:** 3 of 3.
- **Chat:** 41 of 42 passed, unit tests included. The one failure is
  `testSendingALongPromptWithTheKeyboardUpAfterFifteenUploadsKeepsTheChatOnScreen`, which fails on main too; #2892
  repairs it (KRI-1917).
- **Editor:** 17 of 17: the chat sheet, the halo, returning to the editor, discarding, drafts, Save.

## Remaining gaps

- **iPhone:** no phone has run this. Owed on TestFlight: ten taps on "Open editor" the moment the Ready card shows.
- **KRI-1903:** the tests listed there pass locally. The next nightly on main decides whether every failure in that
  ticket was this one.

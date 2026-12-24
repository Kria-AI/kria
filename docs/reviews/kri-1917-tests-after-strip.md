# KRI-1917: five chat UI tests that still expected the chat from before #2798

## Report

Five UI tests passed in the last iPhone nightly before #2798 (50542014783, 2026-12-19) and have failed three of three
attempts in every nightly since in which their shard ran (50684130804, 50938660459, 51196150839). The app is right in
all five: #2798 replaced the one-row-per-clip receipts with one short strip, moved the video type into the header and
took the unchecked asks out of a reply's Details. The tests still drove the old chat.

## Acceptance

- Each test guards what it guarded before, on the chat as it is now.
- The blank-chat guard (KRI-1351) fails again when the chat goes blank after Send. Shown by a run, not by reading.
- No app code changes.

## The five tests

| Test | Why it failed | Now |
| --- | --- | --- |
| `CreationUITests/testCollapsedReplyShowsTheLeadAndKeepsTheRestBehindDetails` | Expected "Details · 5" and a "look" block. #2798 drops that block on purpose (`ReplyDetailsPresentation`) | Expects 3 lines. Also checks that both unchecked asks are listed nowhere, folded and open, and have no row |
| `CreationUITests/testCollapsedReplyAtAccessibilityTextSize` | Same count | Expects 3 lines; size and width checks unchanged |
| `CreationUITests/testSendingALongPromptWithTheKeyboardUpAfterFifteenUploadsKeepsTheChatOnScreen` | Scrolled up to collect fifteen receipts and waited for the Latest pill. Fifteen clips are one strip of about 95 pt, so nothing scrolled and no pill came | Reads the count and the fifteen tiles where the reader is, and checks that the chat is at its end. Everything from typing the prompt on is unchanged |
| `CreationUITests/testFirstPromptChipsScrollAwayWithTheTranscriptWhileTheKeyboardIsOpen` | See below | A full phone's upload notice stands above the chips, at the largest text size. The drags and the checks after them are unchanged |
| `AttachmentFlowUITests/testMixedMontageFootageConfirmsOnceAndKeepsSuccessfulPicksInOrder` | Looked for file names in the chat and compared heights. Tiles carry no names and stand side by side | Reads each photo's id from its Add media row, finds that photo's tile, and compares the picked order from left to right. Also checks that both photos are ready and that exactly one video was added |

## Why the chips could not leave the page

The test drags the page down until the first-prompt chips are below the composer. That needs more above the chips than
the room the keyboard leaves. #2798 removed the video type row, the receipt row and the "clips ready" heading, and left
one strip of about 95 pt. Scrolled to its very top, the page then puts the first chip about 240 pt from the top of the
screen, with the composer at about 485 pt, so no drag can take it off. In the failing run (2026-12-22) six full drags
moved nothing and the Latest pill never came; in the last passing run (2026-12-19) two were enough. That is a short
chat, not a fault: KRI-1260 was about chips that stay put when there is something to scroll.

## The mixed footage test on the pull request's own checks

Run 51443586903 (attempt 4) failed this test three of three times while the other four passed. It stopped at the Photos
gallery, long before anything #2798 changed, so this is not the strip and not KRI-1916.

- A pull request runs its UI tests on the simulator that just ran the 4,068 unit tests. When the app opened, iOS's
  "Kria would like full access to your Photo Library" question was already on screen. The app asks only after a tap on
  Photos, so the question came from before this test. It was open in all three jobs checked whose UI tests followed the
  unit tests. Which unit test raises it is not known.
- XCTest answered it with "Don't Allow". Without access the app opens Apple's picker instead of its own gallery, so the
  gallery's Done button never came. iOS remembers the answer, so both retries failed the same way.
- The nightly shards run no unit tests first. There the question comes after the tap, and the test answers it itself.

Every other UI test that seeds Photos resets the permission before it launches the app. This one did not. Now it does,
and it allows access if the question is already open. What the test checks is unchanged.

The setup sits in the test itself, not in the helper it shares. A change to a helper makes CI run the whole creation
group on machines that run no unit tests, which cannot show this fault. A change inside the test keeps the selection to
the changed tests, on the simulator that has just run the unit tests.

## Red controls

Hosted run 51409594701 (2026-12-23, attempt 7; the first six never got a Mac), branch `probe/kri-1916-1917-chat-2`, never
merged. Its head job reads "failure" because of a KRI-1916 test in the same run; every row below is from its log. No test
was retried.

Without a fault, all five tests passed. Each row below is the same build with one fault switched on.

| Fault put into the app | Test | Result |
| --- | --- | --- |
| The chat goes blank once the prompt is sent: a tall page with no row in it | long prompt | Failed: "the sent prompt is in the visible chat: not drawn" |
| The blank chat the way it first came about (KRI-1351): fifteen clips as one row of about 1,560 pt, and the pin to the end inside the layout that resizes the chat | long prompt | Failed: "the transcript is drawn in the visible chat" |
| The chips sit above the composer instead of at the end of the page (KRI-1260) | chips | Failed: "scrolling the transcript up carries the chips off the page" |
| The strip draws the picks in reverse | mixed footage | Failed: 116 is not less than 66 |
| The unchecked asks are listed in Details again, and the number on it stays right | reply details | Failed: "no Have a look block, expanded" |

The tall row alone, with today's pin, does not blank the chat, and the test passes there. That is expected: KRI-1846
moved the pin out of the resizing layout.

`testCollapsedReplyAtAccessibilityTextSize` has no fault of its own. It differs from the reply details test only in text
size, and its size and width checks did not change.

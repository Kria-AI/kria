# KRI-1846: the main chat goes blank white in long and new Montage chats

## Report

The chat list turned completely white, more than ten times in one Montage conversation of about 105 events on the
dev app: right after sending, with the keyboard up while a question waited, after the create tap, in the editor's
chat with the keyboard up, and after coming back from the editor. On TestFlight 2240 it happened on the first message
of a new Montage chat (63 events, mostly clips), with "View question" (Soruyu gör) on screen. The app stayed alive and
kept polling; a long swipe brought the rows back.

It is the fifth ticket of this kind: KRI-1351 (one media row taller than the room above the keyboard), KRI-1770 (an
endless animation transaction moving rows away from their places), KRI-1780 (a card taller than the screen feeding the
lazy stack's guesses), KRI-1842 (the editor sheet pinned its end inside the keyboard's layout). Each fix was right
about one trigger. This PR does not claim to have found the last one: it removes the one trigger the main chat still
shared with KRI-1842, and adds a detector so the next white chat on a phone names its own cause.

## Failure modes (written before the fix)

Each suspect got a test before any app change. "Before" is the app as on main (plus the detector, which only
watches); "after" adds T3. All runs: iPhone 17e simulator, iOS 26.5, `-testLanguage en`, one run each.

| # | Way the chat goes blank | Test | Before | After |
|---|---|---|---|---|
| FM1 | Keyboard rises in a 100-row mixed chat; the resize pin runs inside the keyboard's layout | `ChatBlankViewportUITests/testRaisingTheKeyboardInALongMixedChatKeepsTheRowsDrawn` | green | green |
| FM2 | Send in that chat with the keyboard up | `…/testSendingInALongMixedChatWithTheKeyboardUpKeepsTheRowsDrawn` | green | green |
| FM3 | First message of a new Montage chat: plan, clip-order strip and create card taller than the room (TestFlight 2240) | `…/testTheFirstMessageOfANewMontageChatKeepsItsCardsDrawnAboveTheKeyboard` | green | green |
| FM4 | A tall reply replaces a pending row (update pin) | not written: no fixture makes the swap deterministic | – | – |
| FM5 | Tapping create: the stage row changes while a pin is in flight | `…/testTappingCreateInALongMixedChatKeepsTheRowsDrawn` | green | green |
| FM6 | Back from the editor after a send in its chat sheet: the main chat changed size while hidden | `EditorChatSheetUITests/testComingBackFromTheEditorAfterASendKeepsTheMainChatDrawn` | green, with a defect (below) | green, defect gone |
| FM7 | The height-follow budget runs out and new content does not refill it (KRI-1239 loop guard) | `ChatBlankViewportTests/testTheHeightFollowBudgetRunsOutAndNewContentRefillsIt` | green | green |
| FM11 | A send while Kria is still answering, ~100 events (TestFlight 2244, 2 of 2; added after the fix) | `ChatBlankViewportUITests/testSendingWhileKriaIsStillAnsweringInALongMixedChatKeepsTheRowsDrawn` | green (CI, T3 undone) | green (CI) |
| FM8 | Answering capsule appears or goes | manual (T7) | – | – |
| FM9 | Reduce Transparency on (edge-fade mask) | manual (T7) | – | – |
| FM10 | The detector misreports: silent when blank, loud on a glance, a swipe, an empty or covered chat, repeats, logs text | `ChatBlankViewportTests` (12 tests) | green | green |

Every UI test samples the pixels of the chat area (two dark-free samples in a row = a blank stretch) and asserts the
detector's counter stayed at zero, so it fails for the reason a creator would complain about.

**FM1 to FM3 and FM5 were green on main.** On the simulator none of those suspects reproduces the white chat, so this
PR does not claim them as the cause. FM6 found a real defect that the pixel check alone missed:

- Before T3, back in the main chat after a send in the editor's sheet (keyboard up there), a frosted band sat across
  the middle of the transcript, 383-437 pt from the top: the bottom edge fade placed where the keyboard's top had been,
  with the rows below it drawn normally. The main chat's scroll geometry was left at its keyboard-sized room.
- After T3 the band is gone and the transcript reports its real room (viewport 597 pt, bottom inset 98 pt: the
  composer only).

## What changed

- **T3**: `pinsEndAfterResize` is deleted. Every transcript now pins its end after a resize on the next main-actor
  turn, once the layout that resized it is over (KRI-1842 did this for the editor sheet only). This is the only change
  to how the chat scrolls.
- **T1**: a blank-viewport detector in `ChatConversationScroll` (below). It changes no SwiftUI state: its timer lives
  in `ChatBlankViewportWatch`, so watching never redraws the transcript it watches.
- **T2**: offline fixtures `KRIA_CHAT_MIXED_HISTORY=<n>` (mixed clip, short and long messages, bullets) and `=first`
  (12 clips, then the first message), with `KRIA_CHAT_CLIP_ORDER=1` for the plan + order strip + create card.
- **T4**: `PerfUITests/testKeyboardRiseInALongMixedChat` (CPU and hitch metrics over the keyboard rising and falling in
  a 100-row chat; asserts no blank report).
- DEBUG only: perf counters `chat.<surface>.viewport`, `chat.<surface>.bottomInset`, `chat.visibleRows`.

## The detector

Blank = the timeline has rows, the content has height, no row is on screen (`onScrollTargetVisibilityChange`, any part
of a row counts), or the whole chat is still hidden (`kri-1846-hidden-chat.md`), or the paper behind the composer lies
over the rows (`kri-1846-cover-over-the-rows.md`), the reader is not swiping and the chat is not hidden under the editor,
for 300 ms. Rows that count as on screen while UIKit paints none are blank too (`kri-1846-chat-safety-net.md`). Each blank
stretch is reported once, until a readable row is on screen again.

On a report it increments `Perf.event("chat.blankViewport")`, writes one `chat-layout` log line at error level
(subsystem `com.kria.app`) and one `chat-blank-viewport` record to the on-device diagnostics file. Fields, numbers and
names only:

| Field | Meaning |
|---|---|
| `surface` | `main` or `editor-sheet` |
| `trigger` | last thing that moved the transcript: `load`, `resize`, `growth`, `update`, `request`, `question-jump`, `editor-return` |
| `height`, `offset`, `viewport`, `inset` | content height, scroll offset, visible height, bottom inset (pt) |
| `follows` | 1 when the transcript follows its end |
| `budget` | height follows left (KRI-1239 budget) |
| `rows`, `visible` | timeline rows, rows on screen |
| `covered` | how far (pt) the paper behind the composer reaches over the rows |
| `painted` | what UIKit says: 1 when a row is painted, 0 when none is, `unproven` or `unknown` when it cannot say (`kri-1846-chat-safety-net.md`) |
| `hidden` | 1 when the chat had rows but was not shown yet (rows laid out in a hidden chat still count in `visible`) |

`offset + viewport == height` with `visible=0` is the KRI-1842 signature: pinned at the end of a content height the
lazy stack does not share.

## Evidence

- After T3, the regression contract on the iPhone 17e simulator: `ChatAppendOnlyUITests` (2), `LongApprovalCardUITests`
  (1), the KRI-1780 test `SceneChatUITests/testTurkishLongTitlesARightToLeftQuoteAndTheLargestTextKeepTheActionsOnTheCard`,
  KRI-1351 `CreationUITests/testSendingALongPromptWithTheKeyboardUpAfterFifteenUploadsKeepsTheChatOnScreen`,
  `CreationUITests/testIncomingResponseDoesNotPullReaderFromScrolledHistory` and KRI-1842
  `EditorChatSheetUITests/testTypingInTheEditorChatSheetNeverSqueezesTheConversation` (0 squeezed layouts) passed.
- Main-thread stalls in the four new UI tests, one run each (`main.maxStallMs`, before → after): 1043 → 571,
  841 → 571, 709 → 532, 651 → 450 ms; `chat.scrollToEnd` calls fell in each (14 → 11, 11 → 10, 16 → 12, 11 → 10).
- Full iOS run on `edf916b63` (`ios.yml` workflow_dispatch, run 50483964681, iPhone 17 Pro, iOS 26.2): every new test
  passed on its first attempt (`ChatBlankViewportTests` 12, the four `ChatBlankViewportUITests` with `detector=0` and
  no blank stretch, FM6 with main viewport 612 and bottom inset 98). The KRI-1770 cards variant passed; the chips
  variant failed once and passed on retry. Shard 1 hit its 120-minute limit (main's 12-19 nightly took 114 minutes on
  that shard).
- Two tests failed 3 of 3 on this branch and on main's 12-19 nightly (run 50542014783, `6308e3abe`, without this PR):
  `EditorChatSheetUITests/testTypingInTheEditorChatSheetNeverSqueezesTheConversation` and
  `CreationUITests/testReceiptChipsAndGuessedNamesStartACorrection`. Both passed in the nightlies before #2787 (the chat
  restyle). The typing test reads a row under the top fade #2787 widened from 6 to 56 pt as undrawn (the CI screenshot
  shows the sheet drawn); the receipt test taps the header's centre, which #2787 left as an empty gap between its two
  rows, so the keyboard stays up. This PR changes neither test.
- An earlier local sighting stays open: on an iPhone 17 Pro simulator the detector reported the editor sheet blank once
  after a send (`surface=editor-sheet trigger=growth offset=2747 viewport=366 height=3113 visible=0`).

## FM11: a send while Kria is still answering (TestFlight 2244)

On TestFlight 2244 (main with #2787, without this PR) the main chat went white 2 of 2 times when the creator sent the
next message while Kria was still answering the previous one, at about 100 events; waiting for each reply never did
it. In the 19:53 recording the message area is empty from 10.5 s to 18.4 s:

- 8.0 s: the second message shows in the bar on top of the input box (sent, not yet accepted); the transcript is drawn,
  ending in the first message and "Düşünüyor".
- 10.5 s: the bar now offers "Yönlendir" (Steer), so the server has accepted the message as waiting; the transcript is
  empty, keyboard up. It stays empty while the keyboard goes down (13.3 s).
- 18.7 s: the transcript is back, ending in the running turn's first thought summary ("Reading your request and the
  editor"); the first reply lands at 21.5 s.

So the blank starts when the waiting message is accepted (the timeline drops the pending row and hides the server's
queued `user_message`) and ends at the next change to the transcript's newest rows.

`ChatBlankViewportUITests/testSendingWhileKriaIsStillAnsweringInALongMixedChatKeepsTheRowsDrawn` replays the sequence
(100-row mixed chat, keyboard up, second send accepted as waiting, keyboard down, first reply lands). It passed with
this PR and with T3 undone (CI runs 50516308516 and 50516311496, iPhone 17 Pro; `detector=0`, no blank sample), so it
does not reproduce FM11 and this PR is not shown to fix it. What the replay lacks: a real iPhone 14; an editor-backed
chat whose sends export the editor state first; and a running turn that streams thought summaries.

## Gaps and what is owed

- FM11 is not reproduced. On a build with this PR the detector logs a `chat-blank-viewport` record (surface, trigger,
  offset, viewport, content height, visible rows) when it happens; repeat the 2244 sequence three times in a chat of
  100+ events and export diagnostics.
- The two #2787 test failures are main's to fix, apart from this PR.
- None of the new UI tests or `PerfUITests` run in PR CI; they run in the full regression. T4's hitch numbers were
  not measured (`PerfUITests` is not in the full UI run).
- FM4 has no test; FM8, FM9 are manual.
- T7 (after merge, with the KRI-1802 re-runs): TestFlight build, 100-event chat, Montage cases 1 and 9, Reduce
  Transparency on and off, answering capsule; export diagnostics and check for `chat-blank-viewport` records.
- PR 2 (T5 re-pin on leaving the editor, T6 stable stage-row id) is not needed by these results: FM5 and FM6 are
  green after T3 and the detector never named `editor-return`. The open leads are FM11 and the editor-sheet sighting.

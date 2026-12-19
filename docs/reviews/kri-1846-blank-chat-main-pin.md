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

Blank = loaded, the timeline has rows, the content has height, no row is on screen (`onScrollTargetVisibilityChange`,
any part of a row counts), the reader is not swiping and the chat is not hidden under the editor, for 300 ms. Each
blank stretch is reported once, until a row is on screen again.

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
- **Open:** the two KRI-1770 tests, `EditorChatSheetUITests/testEditorChatSheetWith{SuggestionCards,SuggestionChips}…`,
  failed after T3 on the iPhone 17e (rows listed in view but not drawn: the cards variant 1.5 s after the send, the
  chips variant as the sheet opened, its "Ready" label under the sheet's top fade). On an iPhone 17 Pro simulator the
  cards variant and the KRI-1842 typing test failed, and the detector reported the editor sheet blank once after a send
  (`surface=editor-sheet trigger=growth offset=2747 viewport=366 height=3113 visible=0`). T3 does not change the editor
  sheet (it already deferred its pin); the detector then still started its timer through SwiftUI state, which is now
  removed. Whether these tests fail on main on these simulators (iOS 26.5 locally, 26.2 in CI) was not measured: local
  simulator runs were stopped to save disk before the base run.

## Gaps and what is owed

- The editor-sheet failures above: run `EditorChatSheetUITests` on this head and on main (CI full regression or a
  local run once there is disk). PR CI selects smoke only for this change (shared chat sources), so it does not run
  them.
- None of the new UI tests or `PerfUITests` run in PR CI; they run in the full regression. T4's hitch numbers were
  not measured.
- FM4 has no test; FM8, FM9 are manual.
- T7 (after merge, with the KRI-1802 re-runs): TestFlight build, 100-event chat, Montage cases 1 and 9, Reduce
  Transparency on and off, answering capsule; export diagnostics and check for `chat-blank-viewport` records.
- PR 2 (T5 re-pin on leaving the editor, T6 stable stage-row id) is not needed by these results: FM5 and FM6 are
  green after T3 and the detector never named `editor-return`. The editor-sheet sighting above is the open lead.

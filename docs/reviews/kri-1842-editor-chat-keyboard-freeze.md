# KRI-1842: the editor's chat sheet froze when its composer was tapped

## Report

TestFlight build 2236, Turkish UI, Talk to Camera project, a tester's iPhone 15 (iPhone15,4, iOS 26.5.2). In the
editor, the Kria star opens the chat sheet at half height. Tapping Message Kria showed a cursor. The keyboard never
came up and the app froze, 3 of 3 times.

## Crash reports

Four Kria crash reports from that phone (2026-12-16 22:36, 22:40, 23:29 and 2026-12-17 11:57). All are
`0x8BADF00D` watchdog kills with one core at 100% CPU. The main thread was in
`UISheetPresentationController _keyboardAboutToShow` → animation block → `_sheetLayoutInfoLayout` →
`_UIHostingView.layoutSubviews` → `HostingScrollView.updateContext`. That path repeated `setFrame` /
`setContentOffset` → `CALayer animationForKey`, and every set inside the keyboard's animation block added an
additive animation.

## Root cause (reproduced on the iPhone 15 simulator)

- The keyboard opened over the half-height sheet. The conversation's scroll view kept its frame while its bottom
  inset grew from 146 to 423-453 pt, leaving 0-30 pt of viewport.
- In that strip the bottom-anchored lazy transcript sees almost none of its rows. It guesses the rest and pins its
  end again after every guess. Content height swung between 4,500 and 8,000 pt.
- That gave 35 squeezed layouts and about 45 scroll-to-ends inside one pass, with 600-850 ms stalls. UIKit then
  grew the sheet to full height frame by frame.
- The main chat keeps 274 pt of conversation with the keyboard up and never froze.

## Fix

1. The editor sheet's detent is now owned by the chat workspace. A tap on the unfocused composer while the sheet is
   at medium is caught by a clear overlay (`ChatComposer.beforeTyping`), which raises the sheet to `.large`. Focus
   follows once the sheet's height has held for 150 ms (`FocusOnceSheetSettles`). Every programmatic focus goes
   through `focusComposer()`.
2. The sheet's composer owns its focus inside the sheet (`SheetComposerFocus`).
   - A focus shared with the main chat, which stays alive behind the editor, sent programmatic keyboard requests
     to the hidden main composer.
   - A `@FocusState` owned by the workspace could not move focus into the sheet's presentation.
3. `ChatConversationScroll(pinsEndAfterResize:)`, on only for the editor sheet, pins the end after a resize on the
   next main-actor turn instead of inside the layout.
   - Raised by the app, the sheet laid the transcript out at two heights in turn as the keyboard came up (274 and
     366 pt). Pinned inside each layout, the scroll view and the lazy stack ended on different content heights
     (2,353 and 1,960 pt), and no row was drawn above the keyboard.

## Probes (iPhone 15 simulator, CreationUITests fixture, before step 3)

| Path | Conversation with keyboard up |
|---|---|
| Sheet dragged up by hand, then field tapped | drawn |
| Sheet dragged up by hand, then focus set by the app | drawn |
| Sheet raised by the app, then field tapped by hand | blank |
| Sheet raised by the app, focus after 1.5 s instead of 150 ms | blank |
| Any of the above with step 3 | drawn, 0 squeezed layouts |

Reduce Motion made no difference.

## Evidence

- `EditorChatSheetUITests.testTypingInTheEditorChatSheetNeverSqueezesTheConversation`:
  - Before the fix: 35 squeezed layouts, 618 ms worst block.
  - After: 0 squeezed, about 200 ms worst block, the conversation drawn with the keyboard up (ink 0.0 before
    step 3), and typed text landing in the sheet's composer.
- CreationUITests' keyboard-open "Open editor" and editor-draft tests failed on the blank sheet and pass with
  step 3.
- All 14 editor chat sheet tests pass on the iPhone 15 simulator (iOS 26.x): the 3 EditorChatSheetUITests, 10
  CreationUITests editor-sheet tests and 1 OverlayChatUITests test.

## Known gaps

- VoiceOver can activate the field directly, bypassing the overlay (the old half-height path).
- A long-press on the unfocused field in the half-height sheet reaches the overlay, not the field.
- A tap during the sheet's rise focuses directly.
- On iPad, where medium and large can match, focus waits 150 ms.
- PR #2783 (KRI-1843 A) adds a stopped-render `replyInChat: { composerFocused = true }`. Whichever PR merges second
  should switch it to `focusComposer()`.
- Not yet checked on the reporting iPhone 15. A dev build is on an iPhone 14 for a hand check. TestFlight check
  after merge.

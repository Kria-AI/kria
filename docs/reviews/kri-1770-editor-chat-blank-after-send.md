# KRI-1770: editor AI chat goes blank after Send

## Report

2026-12-05 around 10:29, Emir on his iPhone: inside an existing video's editor he opened the AI chat sheet and sent a
prompt. The sheet went white straight away. The focused, empty composer ("Tell Kria what you want…") and the
keyboard stayed; no conversation, no pending message, no loading or error state.

Server side was not matched: there is no thread or job id in the report, and the API's access logs rotate within
minutes, so the 10:29 request could not be found hours later. Nothing below depends on it.

## Acceptance

- The existing conversation stays drawn in the editor's chat sheet through Send and while Kria answers, with the
  keyboard up.
- The sent prompt shows at once as pending and stays until the reply lands.
- Wrong result: a white region where the accessibility tree says a row is, at Send or when the reply lands.

## Failure modes considered (written before the fix)

1. The transcript's lazy stack loses its place after a scroll-to-end and realises no rows (the KRI-1351 class: one
   row taller than the small sheet with the keyboard up).
2. The two composers (main chat and editor sheet) share one focus state; focus flipping between them redraws the
   sheet with an empty transcript.
3. The editor reloads (`activeJobID` changes on Send) and resets the sheet's state.
4. The server confirm reorders rows (the ready card moves below the confirmed message) and a row is dropped.
5. A view in the transcript starts an endless animation as a transaction, which also animates layout changes made in
   the same update, so rows are drawn away from their places for good.
6. The sheet is closed and reopened mid-send and comes back empty.

## Root cause

Mode 5. `KriaAIChipBackground` (the turning light of every AI suggestion chip, KRI-1273) started its turn with
`withAnimation(.linear(duration: 8).repeatForever(autoreverses: false)) { spin = … }` in `onAppear`. A transaction
applies to every change made in that update, not only to `spin`. When the ready stage's suggestion cards appear in
the same update that moves the stage row (Send appends the pending message and scrolls to the end; the sheet grows
from the medium to the large detent as the keyboard comes up), the row's other views get that endless animation
too: the video card's thumbnail and "Open editor" button were reported 300 to 800 pt from their text, changing on
every read, and the card was drawn nowhere near its place. The tree still listed every row, so nothing reflowed
and swiping did not help.

With history above it the sheet showed white bands where the card and chips should be; with a short history the
stage row is most of what fits in the sheet above the keyboard, so the sheet is white except for the composer.

`KriaSpinner` used the same pattern (`withAnimation(.repeatForever)` in `onAppear`) and is drawn in chat rows
(sending answer chips, media rows, overlay and scene cards), so it is fixed the same way.

Modes 1 to 4 do not reproduce: the plain variant (fixed chips, no AI chips) runs the same send, shared composer focus, row reorder on confirm and editor reload, and keeps every row drawn.

## Fix

Both views scope their endless animation to the rotation alone with `animation(_:body:)` and set the state in
`onAppear` without a transaction. The chip light still turns (edge pixels differ between two screenshots taken 2 s
apart; static text does not), and Reduce Motion / Reduce Transparency still freeze it.

## Evidence (iPhone Air simulator, iOS 26.5, Debug, offline chat fixture)

`EditorChatSheetUITests` opens an existing video's editor (12-message history, ready stage), opens the AI chat
sheet, types with the software keyboard up and sends with the turn held back six seconds. At the sheet opening,
right after Send, 0.6 s, 2.1 s and 5.1 s later and after the reply lands it takes one accessibility snapshot and
one screenshot back to back and checks that (a) the conversation region holds ink, (b) some text row is in view,
and (c) every text row the snapshot places in view has ink where the snapshot puts it (re-read once after 0.8 s
before failing). Screenshots and trees are kept as attachments.

| Code | Suggestion cards variant | Suggestion chips variant |
| --- | --- | --- |
| Before the fix | fails at "sending 0": "Ready", "Chat 1", "First cut" listed in view, not drawn (and 2 earlier exploratory runs showed the same white bands) | passes |
| With the fix | passes | passes |

Neighbouring cases, with the fix: `CreationUITests` testTheEditorHasNoImproveButtonAndItsChatSheetOffersTheSuggestionChips, testSendingALongPromptWithTheKeyboardUpAfterFifteenUploadsKeepsTheChatOnScreen (KRI-1351), testSuggestionChipsFillTheComposerOneAfterAnotherAndSendOnePlainMessage, testLeadSuggestionChipIsOneLineAtTheDefaultTextSize, testDeclinedSuggestionCardRepliesNoLongerFitsThenTheRefreshedSet and testServerSuggestionChipsSendOnTapAndReplaceFixedChips all pass (run with `-testLanguage en -testRegion US`; the shared simulator is set to Turkish, and without that flag the label-based tests fail on the Turkish UI). Unit tests (`KriaTests`) were not run locally; CI runs them.

## Gaps

- Not checked on a physical iPhone; the device check after the next TestFlight build is owed.
- The 10:29 request itself was not matched on the server (no id, logs rotated), so whether Emir's turn finished is
  unknown. The sheet now stays drawn either way; the pending message, "Sending your message…" and the recovery card
  were already there and are drawn again.
- Closing and reopening the sheet mid-send was tried in an exploratory test; the reopening tap sometimes opened the
  full-screen preview instead of the chat. Not resolved here.

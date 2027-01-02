# KRI-1930: Open on a placed scene shows that scene, and never adds a second one

Found in the phone test of 2026-12-26 (iPhone 14, TestFlight 2273, weak connection). Thread
`275f9d57-68f0-4142-8302-03acdb41d943`, job `ba21023b-6205-4bdd-8e15-1c1f39a59bea` (Talk to Camera).

## What the creator saw (UTC)

| Time | |
| --- | --- |
| 15:00:49 | the server places the made scene at 2.5-5.5 s, card `03fb33dd…`, in the chat's draft only; the chat says "Added" |
| 15:15:00 | "the picture had come, but it went away while I was changing its second", "it is not there now" |
| 15:20 | the saved video has exactly one scene card: `F9AF7AEB-…`, 17.2-20.2 s. The server's card is not in it |

The saved card has the values `NativeEditorSession.sceneCard` gives a scene that is added by hand, and that function is the
only phone code that makes a new id for a scene. Moving a card keeps its id. So the scene did not move: a copy was added.

## Cause

The server places a scene in the chat's draft. The Editor learns of it from its own read of that draft. Open on the
scene's chat card read the draft once and then looked for the card. When the read did not land, a missing card was taken
for "not in the video", and Open went on to the sheet that adds a scene. In that sheet the Start time slider takes the
picture away until a new preview is built, which is what the creator described, and Add to video inserts a copy with an
id of its own. On TestFlight 2273 nothing read the draft again, so the Save held only the copy. On main (KRI-1926) the
draft is read again later, so the video would get the scene twice.

The phone's logs do not say why the read did not land that day. All the ways found in the code are listed below.

## Fix

- `NativeEditorSession.placedCard(_:)` answers "shown", "absent" or "unread". It waits for an open or a Save, and reads
  again after 1 and 3 s when a read is lost. "Absent" needs a read that was used.
- All of that is one wait. Before every answer it checks that the creator is still in the same project, video and account
  and has not closed the panel, and it ends after 30 s. A read that lands later still brings the scene into the Editor.
- The Visuals panel offers to add the scene only on "absent". On "unread" it says "Couldn't open this visual. Try again."
  While it looks, it says "Opening visual…". Open on a made clip follows the same rule; it used to say "This visual is
  unavailable." when the edit was only unread.
- A read that finds the chat's edit on another video of the project now says so (`moved`) instead of `settled`, and so does
  one that had nothing to read (`notRead`): no chat, no loaded video, or a session that has stopped reading.

No server change, no flag, no new text.

## Failure modes, written before the code

"Old" is what the old rule answered in the same test (local iPhone 17 simulator, iOS 26.5): it offers to add the scene.

| # | The card is asked for while | Expected | Old | Test |
| --- | --- | --- | --- | --- |
| 1 | the read fails (offline, 503), the next one works | shown | absent | `PlacedCardTests.testAFailedReadIsNotTakenForACardThatIsGone` |
| 1 | no read works | unread | absent | `PlacedCardTests.testWithNoReadGettingThroughNobodyKnows` |
| 2 | a Save runs | shown after it | absent | `PlacedCardTests.testACardAskedForDuringASaveIsShownAfterIt` |
| 3 | the Editor still opens, from this iPhone's older copy | shown | absent | `NativeEditorSessionTests.testAPlacedSceneIsFoundInAnEditorStillOpeningFromThisIPhone` |
| 4 | the chat's own read takes over and fails | shown | absent | `PlacedCardTests.testAReadTakenOverByTheChatsOwnIsNotACardThatIsGone` |
| 5 | text is typed, or something is dragged | unread, then shown | absent | `PlacedCardTests.testACardAskedForWhileTheDocumentIsHeldIsNotGone` |
| 6 | the chat's edit belongs to a video still to load | unread | absent | `PlacedCardTests.testACardOfAVideoStillToLoadIsNotGone` |
| 7 | the chat runtime was switched off | unread | absent | `PlacedCardTests.testACardThatCanNoLongerBeReadIsNotGone` |
| - | the chat's edit no longer has the card | absent, one read | same | `PlacedCardTests.testACardTheChatsEditNoLongerHasCanBeAddedAgain` |
| - | the creator took the card out | absent | same | `PlacedCardTests.testACardTheCreatorTookOutCanBeAddedAgain` |

Found in review of #2961. "First version" is what `b4400b021` did in the same test:

| # | While Kria looks for the card | Expected | First version | Test |
| --- | --- | --- | --- | --- |
| 8 | the video was opened without a chat, so nothing can be read | unread | absent | `PlacedCardTests.testACardOfAVideoOpenedWithoutAChatIsNotGone` |
| 9 | the creator goes to another project, or signs in as someone else, where the same id exists | unread | shown | `PlacedCardTests.testACardOfAnotherProjectOrAccountIsNotShown` |
| 9 | the panel is closed | unread | shown | `PlacedCardTests.testAPanelThatIsClosedGetsNoCard` |
| 10 | the same three, during a Save that goes on | unread at once | waits for the Save (only the closed panel ends it) | `PlacedCardTests.testTheWaitForASaveEndsWithTheProjectItWasFor` |
| 11 | a Save or a read never ends | unread after the limit; the next Open shows it | waits forever | `PlacedCardTests.testNothingKeepsOpenWaitingForever` |

The whole journey, with the real chat, Editor and Visuals panel and a scripted server (`KRIA_CHAT_PLACED_SCENE`), is one
UI test, `PlacedSceneOpenUITests.testOpenShowsThePlacedSceneAndSaveKeepsItOnce`:

1. No read of the draft finds a connection. Open says so, and the add sheet does not come up.
2. The connection is back. Out of the panel, back to the chat, Open again: it selects the placed scene. Save sends exactly one card, the server's id at the server's time.
3. Back to the chat, Open again on the saved video: the same scene, no second Save.

The second Open after Save needed one fix in the UI tests' own request capture (`ChatRequestCapture`): it handed on a Save
without its body, so the scripted server saved an empty list of cards.

Without the fix (this branch with `NativeEditorSession.swift` and `NativeVisualPanel.swift` as on main `254d56765`), it fails
where the creator's test went wrong: Open shows the "Animated scene" sheet with its Start time slider.
It fails 2 of 2. With the fix it passes 3 of 3 there and 2 of 2 on main `f2c851e5c` (iPhone 17 simulator, 2026-12-28).

Next to it, on main `f2c851e5c` with the fix: all 597 tests of `PlacedCardTests`, `NativeEditorSessionTests` and
`ChatDraftStagingTests` and all 6 of `SceneClipUITests` pass.

After the review, on `2b31a77d2` (main `82a03d63b`, 2026-12-29, same simulator model):

- The five new tests fail on the first version, `b4400b021`; its other 10 pass. On the new code all 15 pass, 5 times in a row.
- The UI journey passes 3 of 3. Its Save holds one card, with the server's id at the server's time.
- All 587 tests of `NativeEditorSessionTests` and `ChatDraftStagingTests` pass.
- All 6 of `SceneClipUITests` and `OverlayChatUITests.testLetKriaDecideInTheSheetOpensTheEditorsLetKriaChooseWithAPlan`
  pass, but not in one run. The simulator was new and came up in Turkish: the five tests that expect an English app failed
  there and passed once it was set to English. In that second run the German and Turkish tests failed on their first step:
  the test looked for "Open projects" while the app showed "Projekte öffnen". Both passed before it and in two runs after
  it, on the same build. Why the test did not find its own translation that once is not known.

## Limits

- Not tried on a real iPhone. The journey to check there is Save, close and reopen the app, and export.
- A Save made before the chat's edit was read still does not contain that edit, because the Editor does not know it. The
  scene is then not in the saved video while the chat says "Added". KRI-1926 makes that window short; this change does
  not close it. KRI-1932 does (`kri-1932-save-takes-chat-edit.md`).
- The scene is also in the Visuals library. Placing it from there by hand, or with Duplicate, still adds another one.
- The video of 2026-12-26 keeps the copy at 17.2 s. Nothing repairs saved videos.

# KRI-1846: a safety net for the white chat

## What this is, and what it is not

The white chat of TestFlight 2277 is still not explained and still not reproduced (`kri-1846-hidden-chat.md`, "What this
does not claim"): the transcript's lazy stack had stopped drawing its newest rows, and neither swipes, nor "View question",
nor a trip to the home screen brought them back. Only a force-quit did.

This is a mitigation for that state: when a chat has rows and draws none of them, its list is built again, once. It gets a
new scroll view with a new lazy stack, as when the chat is opened again. **It is not a fix of the cause, and no test here
shows that it would have saved the 2277 chat**: the tests make rows go missing on purpose.

## The rule

1. **Notice.** `ChatBlankViewportWatch` already notices a loaded chat that has rows and shows none for 300 ms. It trusts
   what SwiftUI says is on screen. If SwiftUI itself is wrong about that, it stays silent, and the phone's log could not
   rule that out. So the chat also asks UIKit what is painted (`ChatPaintProbe`: does any layer in the visible part of
   the scroll view have something to show?) at the moments the 2277 chat stayed white through: a swipe that ended, new
   rows, a jump to a question, the app coming back. Also once the chat has loaded and when the editor over it closes.
2. **Be sure.** The list is built again only after UIKit has found nothing painted three times in a row, half a second
   apart: about 1.3 s after the last row went when SwiftUI knows it, about 1.8 s after the next of the moments above
   when it does not. All that with the app in the foreground, nothing over the chat, no sheet open and
   no swipe going on. One painted look starts the count again.
3. **Once.** One rebuild for each time a chat is opened. If it does not help, that is logged and nothing more happens.

## Failure modes (written before the code)

Numbers continue `kri-1846-hidden-chat.md` (FM12 to FM25).

| # | Way the safety net goes wrong | Covered by |
|---|---|---|
| FM26 | The chat has rows, draws none, and nothing happens | `testAChatThatPaintsNoRowIsBuiltAgainAndRestsAtItsEnd` (7 and 60 rows, each in a new scroll view), and in the whole app `testAChatThatLosesItsRowsShowsThemAgainAndKeepsWhatIsBeingWritten` |
| FM27 | SwiftUI counts a row as on screen that is not painted, so the watch never starts | `testAChatWhoseRowsOnlyCountAsOnScreenIsBuiltAgain`, `testAChatThatWentWhiteBehindASheetIsBuiltAgainWhenTheSheetCloses`, and the same UI test (`counted`) |
| FM28 | It fires on normal lazy loading: a slow open, a fast swipe, rows that arrive a moment late | `testRowsThatArriveLateDoNotBuildTheListAgain`; a swipe is never blank (`ChatBlankViewportTests`) |
| FM29 | It fires on a chat that is drawn, because the count is wrong | `testAChatThatIsPaintedIsLeftAloneWhateverTheCountSays`, `testUIKitIsAskedBeforeTheReport` |
| FM30 | It fires again and again (a rebuild that does not help, a rebuild that goes white itself) | `testAListThatStaysWhiteIsBuiltAgainOnlyOnce` |
| FM31 | It fires on a chat nobody can see: under the editor, behind a sheet or an open "Copy" menu, in the background, hidden until it has loaded, empty | `testAChatNobodyCanSeeIsLeftAlone`; in the background the probe cannot tell, so nothing happens (read, not tested). With a message taller than the screen held for "Copy", the probe said "cannot tell" 29 of 29 times and nothing was built again (one-off run, iOS 26.5) |
| FM32 | The text in the composer, its keyboard or its focus is lost | The UI test above (after a swipe at the chat the keyboard is down, as always), and `testAListBuiltAgainLeavesTheKeyboardWhereItIs`: an open scene field must not take the keyboard from the composer when it is drawn again |
| FM33 | A reader who follows the end is not at the end afterwards, or one who reads further up is moved to the end | The reader goes back to where the chat was last seen painted: the FM26 test (the end), `testAReaderFurtherUpStaysThere` (the same line at the same height, in the old messages and inside tall newest ones). By the row, not by the offset: on iOS 26.2 the new lazy stack guessed the whole chat 1,015 pt shorter, and the offset led almost to the end (unit job of `9501c0c8b`). By their own row also among the newest, which are one block to the list: `testAReaderStaysAtTheirMessageWhenAReplyComesIntoTheWhiteChat`. Where that height now lies past the end, the end: `testAReaderNearTheEndFollowsItOnceTheKeyboardIsGone`. `testASwipeAtTheWhiteChatDoesNotMoveTheReader`, `testAJumpTheOldListSwallowedIsMadeAgain`. What the reader does meanwhile wins: `testASwipeRightAfterTheSwallowedJumpIsNotUndone`; the jump into the new list is not animated, because an animation that still ran carried the chat back in 3 of 42 runs of that test. A jump that ends at the chat's end follows it again: `testAJumpToTheNewestMessageFollowsTheEndAgain`. A tap is no swipe and does not end the way back (read, not tested: a unit test cannot put a finger down) |
| FM34 | Building the rows again sends something again, or buzzes, types out or animates old replies | The UI test above: no request other than reads, in a chat of messages and a question. A finished video in the chat loads again and reports how that went (`playback-diagnostics`), as each time it is drawn. For the other cards it was read in the code, not tested: none sends, buzzes or types out again; a song preview that plays stops |
| FM35 | The log says "white" when it was not, or carries chat text | `testAChatThatIsPainted…` (`painted=1`), `testAProbeThatHasNever…` (`unproven`), `testTheResultIsUnknownWhileTheChatMoves`; the other fields: `testTheLogLineIsNumbersAndNamesOnly` |
| FM36 | The new layout is worse than the old one: "Latest", "View question", new replies, long chats, a tall card at the end | The layout is the usual one. `testTheListTheSafetyNetBuildsWorksInALongChat`: the jump to a question, "Latest" and a send after a rebuild |
| FM37 | UIKit draws rows in a way the probe does not see (another iOS version), and every chat is rebuilt | `testTheProbeSeesRowsOnlyWhereTheyArePainted` (each kind of thing a row is made of) on the iOS it runs on, `testAProbeThatHasNeverSeenARowIsNotBelieved`. If SwiftUI counts no row either, the list is still built again, once |
| FM38 | Looking at the layers costs time in a long chat | `testLookingAtALongChatIsQuick` (400 rows: 0.25 to 0.8 ms on a Mac simulator) |
| FM39 | The rebuild closes a sheet a card has opened | With a sheet open nothing is built again (`testAChatNobodyCanSeeIsLeftAlone`, `testAChatThatWentWhiteBehindASheetIsBuiltAgainWhenTheSheetCloses`) |
| FM40 | A closed chat goes on being watched, and keeps its memory | `testAClosedChatIsWatchedAgainOnlyWhenItIsBack` |
| FM41 | What was picked or typed inside a card and not sent yet is gone afterwards | `ChatCardDraftUITests`, one test for each card that holds such an answer, down to the "Clean up speech" switch: the rows are taken away, the answer is still there, and it is what the server then receives. A scene's words live outside the list: `testWordsInAnOpenSceneSurviveTheNewList` |
| FM42 | A kept answer comes back where it does not belong, or its coming back counts as the creator's own change (the reason for a refusal goes, facts buzz): in a chat that was never built again, a second time over a newer pick when its card is scrolled away and back, or in another question | `testACardsAnswerComesBackOnceAndOnlyAfterTheListIsBuiltAgain`, `testACardIsNotEmptiedWhenNothingWasKeptForIt`. The cards note a change where the creator makes it, not when the value changes. A refusal that comes after the new list shows its reason: `testTheReasonForARefusalAfterTheNewListIsShown`. Only the very same reason a second time, with the new list between the two, stays hidden |
| FM43 | Putting an answer back sends it, or sends it twice | `ChatCardDraftUITests`: no request but reads until the creator taps, then one |
| FM44 | An answer whose send is under way comes back as "sending" and its card stays locked | Not kept while it is being sent (`testAnAnswerBeingSentIsNotKept`). **Accepted:** if that send then fails, the options can be tapped again, but there may be no "Try again" line |
| FM45 | The keyboard is on a card's field when the rows go | **Accepted:** the words come back, the keyboard is down and the next tap brings it back. A field tapped in the first second or so of the new list can be scrolled back while the reader's row is put in place |
| FM46 | The answer changes faster than the frames, and what is kept is not the last one: a song wheel turned to 1:20 came back as 1:23 | Kept as it is drawn, not as `onChange` reports it, which skips changes within a frame. `ChatCardDraftUITests/testAPartOfTheSong` found it: it failed in 5 of 7 runs before and in 0 of 6 since. It depends on timing, and a unit test could not turn a wheel that fast |
| FM47 | Knowing where the rows are disturbs the chat it watches | Read from UIKit only when it is needed (`ChatRowPlaces`). With a geometry callback on each row iOS dropped its own report that rows are on screen ("onScrollVisibility action tried to update multiple times per frame"), and a full chat was logged as blank. `ChatBlankViewportUITests/testTheFirstMessageOfANewMontageChatKeepsItsCardsDrawnAboveTheKeyboard` found it: 13 of 13 runs failed |
| FM48 | The reader's row has several parts (a message and the "Thought for 3s" under it, a stage's cards), and another part of it is put where the one they were reading was | Each part of a row is marked for itself, and the reader goes back to the same part: `testAReaderGoesBackToTheSamePartOfARow`, `testAReaderGoesBackToTheThoughtsUnderAMessageTallerThanTheScreen`, and looked at in the real chat, where it also passes without this: `ChatBlankViewportUITests/testAReaderAtTheThoughtsUnderAMessageStaysThere` |
| FM49 | iOS does not find the reader's row in the new list: `scrollTo` goes to the chat's end instead, the row is never drawn, and the reader stays at the end | It is no question of distance: rows 24 of 60 and 39 of 100 were missed each time, rows 12 and 38 not (iOS 26.5), and none of the chat's own rules for its end was involved. After one `scrollTo` that did not bring the row, the chat goes up from its end page by page until the row is drawn: `testAReaderAnywhereInALongChatIsBroughtBack`. It takes 50 ms a page, about three seconds in a chat of 33,700 pt and at least ten for all 200 pages; what the reader does meanwhile wins. At the top it asks iOS once more, for a row that heights measured on the way pushed past the page (read, not tested), and then rests at the end. A question the white chat swallowed goes the same way; the one tested was found without it too. "View question" in a chat that was not built again uses iOS's `scrollTo` alone, as on main |
| FM50 | A chat that is meant to be empty counts as white: a new chat about a year recap (KRI-1952) does not draw its live stage card, and that card is its only row. The log then says "white", and the one new list a chat gets is used up before its rows ever go missing | Such a card is not counted (`rowsToShow`): `ChatBlankViewportUITests/testANewRecapChatIsEmptyNotWhite`, which then takes the rows of that chat away and sees them come back |
| FM51 | The reader starts to swipe in the very frame in which the new list looks whether their row is in place. SwiftUI says both the finger and the new offset a frame later, so the look takes the reader's own swipe for a row out of place and scrolls the chat back under the finger | The look asks UIKit where the chat is. If SwiftUI does not know that offset yet, it waits for the next look, which knows whose move it was: `testASwipeRightAfterTheSwallowedJumpIsNotUndone`, whose finger comes down on those looks. A chat that moved by itself is still put right after the wait: `testAChatNobodyTouchesIsPutRightAlsoWhenItMovesByItself` |

FM40 and parts of FM27, FM32, FM33 and FM37 come from the independent review of the first version, FM41 to FM45 from the
review of #2965: the first version dropped what cards held. FM46 was found by the tests for them. A last
review of the reader's way back found the keyboard, the reply that comes meanwhile and the refusal's reason; FM47 was
found by the existing tests after the fix for it. FM48 comes from a review of the whole change, and a second one of the
result found the thoughts under a tall message, the swipe after a jump and the refusal that comes late. FM49 was found while
looking into the iPhone job of `9787fc40f` (see Results). FM50 came with the merge of #2958,
FM51 while looking into a test that failed on iOS 27.2.

**Known limits.** A card in the paper's own color, or a row that reaches a little into the room, counts as painted
although the creator sees white. A chat with one row drawn and the rest missing is not noticed. Rows that vanish behind a sheet while SwiftUI still counts
them are looked for during two minutes; after a longer sheet the next swipe, new row or return to the app finds them. The
same goes for a full-screen cover over the chat (the gallery, a year recap): closing it does not start a look of its own.
What stands below the rows is not counted, so a new recap chat whose first message was refused, with only that error card in
it, is not watched (read, not tested).

What a card shows but holds no answer starts anew, as when the chat is closed and opened: an opened "Thought for 3s", reply
details or plan feed is closed (a reader inside one lands further down), a "couldn't send" line can be gone while the words
stay, and "Undo saved preference" is offered again after it was used.

A finished video with several versions is one part to the net. Once it is among the old messages, a reader at one of its
version buttons can come back a card's height off.

**A layout that was tried and dropped.** The first version put the newest rows outside the lazy stack, so that they would be
drawn whatever that stack does. With it forced on, 24 chat screen tests passed and `testTappingCreateInALongMixedChat…`
failed: after a send in a 100-row chat the chat left its end without showing "Latest", and it moved back under the reader's
swipes. The usual layout made anew may in theory go white again for the same unknown reason. The log would say so.

Tests: `ChatSafetyNetTests` (the real transcript in a real window) and `ChatBlankViewportUITests` (the whole app, fixture
server). `ChatRowLossFixture` takes the rows away; it exists in debug builds only.

## Results

iPhone 17 simulator, iOS 26.5. The passes are on `5c0b33dee` where nothing else is said, the reds on earlier heads of this change:

| | Result |
|---|---|
| `ChatSafetyNetTests`, `ChatBlankViewportTests`, `ChatWorkspaceTests`, `SongRangeQuestionTests` | 110 run, all pass. `VisualAskTests` of main's new picture-change card: 11 of 11 |
| `ChatBlankViewportUITests` (16), `ChatCardDraftUITests` (13), 2 of `SceneChatUITests` | 31 of 31 pass |
| The touched cards' own tests: a box around an object, order of moments, facts, part of a song, looks, speech clean-up | 29 of 29 pass, and 3 of 3 of the picture-change card (it keeps no unsent input of its own) |
| On the code merged with #2696 (`ac702dd83`), whose new scene field takes the keyboard itself: `ChatSafetyNetTests`, `ChatBlankViewportTests`, main's `SceneTextFontTests` and `SceneTextLimitTests`; `ChatCardDraftUITests` (13) and 7 of `SceneChatUITests` | 53 of 53 and 20 of 20 pass |
| On the code merged with #2958, whose recap chat hides its stage card: `ChatSafetyNetTests`, `ChatBlankViewportTests`, `ChatWorkspaceTests`, main's `YearRecapJourneyTests` | 92 of 92 pass (6 of main's skip themselves without its own QA simulator) |
| On that code: `ChatBlankViewportUITests` (17), `ChatCardDraftUITests` (13), 2 of `SceneChatUITests` | 32 of 32 pass |
| On that code, on an iPhone 14 (iOS 26.5): `ChatSafetyNetTests`, `ChatBlankViewportTests`; the two screen tests changed last | 41 of 41 and 2 of 2 pass |
| **With the swipe fix (FM51)**: `ChatSafetyNetTests` (26), `ChatBlankViewportTests`, on the iPhone 17 and the iPhone 14 simulator | 42 of 42 pass on each. After the last change to the swipe test: it and the test without a touch 3 of 3 on the iPhone 14 |
| Red on the code before it: the recap chat's hidden card counts as a row (FM50) | `testANewRecapChatIsEmptyNotWhite` fails: an empty chat is reported as blank and built again |
| Red on the code merged with #2696: the new scene field does not ask whether the safety net drew it again (FM32) | `testAListBuiltAgainLeavesTheKeyboardWhereItIs` fails: "Keep" stays in the composer, " going" does not reach it |
| Red: the way back as it was on `9787fc40f` (FM49) | `testAReaderAnywhereInALongChatIsBroughtBack` fails for 2 of its places: the reader is left at the chat's end |
| Red: the parts of a row are not told apart | `testAReaderGoesBackToTheSamePartOfARow` fails, off by 81 and 101 pt. The screen test `testAReaderAtTheThoughtsUnderAMessageStaysThere` passes also without it, so the unit test is the proof |
| Red: before what the last whole review asked for | `testAReaderGoesBackToTheThoughtsUnderAMessageTallerThanTheScreen`, `testASwipeRightAfterTheSwallowedJumpIsNotUndone` and `testTheReasonForARefusalAfterTheNewListIsShown` fail |
| Red: a chat that rests at its end after a repeated jump is not followed again | `testAJumpToTheNewestMessageFollowsTheEndAgain` fails in 6 of 8 runs; 15 of 15 pass with it |
| Red: a swipe after the repeated jump is not asked about | `testASwipeRightAfterTheSwallowedJumpIsNotUndone`, as it was then, fails in 4 of 4 runs; 40 of 40 pass with it |
| Red: the look asks only SwiftUI where the chat is (FM51) | The same test as it is now fails for both looks the finger comes down on: the chat scrolls itself back under it, and the swipe ends 160 pt short |
| Red: a move SwiftUI has not told of ends the way back instead of waiting (FM51) | `testAChatNobodyTouchesIsPutRightAlsoWhenItMovesByItself` fails: the message stays out of place |
| Red, before earlier reviews: the new list gives the cards nothing back | 13 of 13 card tests fail |
| Red, before earlier reviews: the reader's row is not remembered | `testAReaderFurtherUpStaysThere` fails |
| Red, before earlier reviews: the way back as it was on `4ef9f9aca` | `testAReaderStaysAtTheirMessageWhenAReplyComesIntoTheWhiteChat` and `testAReaderNearTheEndFollowsItOnceTheKeyboardIsGone` fail |
| Red: a geometry callback on each row (FM47) | `testTheFirstMessageOfANewMontageChatKeepsItsCardsDrawnAboveTheKeyboard` fails in 13 of 13 runs; 7 of 7 pass without it |
| Red, first version: the list is never built again (`isRebuilt = true` taken out) | 6 unit and 2 screen tests fail: the chat stays white |
| Red, first version: built again, without what its review asked for | 7 unit tests and 1 screen test fail, each for its own reason |

`testAJumpTheOldListSwallowedIsMadeAgain` first failed in 3 of 10 runs: the new stack placed the question by a wrong guess.
The jump is corrected as soon as the question is drawn now.

On iOS 26.2 (CI) the reader first came back about a thousand points off: the same offset is not the same row in a stack that
has measured few rows. They come back to their row now.

**The three reader tests that failed on `9787fc40f` (iOS 26.2, run 52586435369).** Two different things, told apart by two runs
on the same iOS that printed what the tests had noted (52607587798 on `146d8b7a6`, 52613174230 on `5c0b33dee`):

- *The tests' own setup.* They note where each row is drawn, but a row that leaves the lazy stack never says so. So they
  followed rows no longer on screen: the ones a new chat draws first on iOS 26.2 (3 to 24 of 60 with tall newest rows), or the
  ones swiped past. They now empty the notes and ask only the rows drawn at that moment. No assertion is loosened, and "is where
  it was" is now also asked of UIKit. Red: the tests as they were (that CI run). Now all of `ChatSafetyNetTests` pass 2 of 2 on
  iOS 26.2.
- *A gap in the app* (FM49), found on iOS 26.5 while looking into it, and not what failed in CI: rows the new list does not
  find. Red: `testAReaderAnywhereInALongChatIsBroughtBack` on the app of `9787fc40f` ends at the chat's end for 2 of its places.
  Now it passes on iOS 26.5 and 2 of 2 on iOS 26.2.

**Found on the way, not from this change: on iOS 26.2 a healthy chat can jump while someone swipes up past a tall old
message.** In a chat of 60 rows with one message of about 1,100 pt at row 40, the reader has swiped to row 1 when iOS guesses
the chat's height anew, 12,593 to 6,961 pt. The offset stays, so they see the newest rows again. The same swipes on this
change's list and on main's as of `eba83e424`, side by side in one run, give the same 146 lines of trace, twice, and none of the
chat's own scroll calls is in them. It is the gap `kri-1780-chat-snap-back.md` names: a tall row more than 8 rows back is still
lazy. The way up of FM49 can meet it too; it then pages on from there, within its 200 pages.

**The two tests that failed on iOS 27.2** (iPhone 14, run 52664306877 on `ffc1f5239`: 72 run, 70 passed). Both were the tests' own:

- `testAChatThatLosesItsRowsShowsThemAgainAndKeepsWhatIsBeingWritten`, where SwiftUI still counts a row and the chat has to be
  touched before UIKit is asked. It was the phone's size: the same build fails the same way on an iPhone 14 with iOS 26.5 and
  passes on an iPhone 17. The test's swipe began at y 522, below the text field and outside the visible chat while the
  keyboard is up, and on the iPhone 14 the chat saw no touch (no scroll phase). Why the iPhone 17 did register its swipe was not measured. A swipe inside
  the visible chat is seen and the list is built again, on both. The test swipes there now.
- `testAReaderAnywhereInALongChatIsBroughtBack`: the simulated swipes went on past the chat's top (4,394 pt after ten
  of them in that run's trace), where nobody can rest. They stop at the top now, where a real one bounces back to, and the
  reader then goes 300 pt down again: a list that always went to its top would pass otherwise. A place near the top is asked
  for on every iOS now (60 rows, 8 swipes). No assertion or tolerance is changed.

The jump described above was not seen on iOS 27.2: in the 16 swipes of that run's trace that can be measured, 8 on this
change's list and 8 on main's, the rows moved by the length of the swipe (899 to 901 of 900 pt), although iOS guessed the
chat's height anew in some of them.

**Room for the new screen tests in CI.** This change adds 19 screen tests to the creation group, #2696 added two and #2958
three. Together the slowest of a PR's three Macs would need 9,237 s in the worst case, and its job ends at 9,000 s
(`test_pr_ui_legs_finish_inside_their_job`). No test was dropped and no limit was raised:

- 12 tests of the Account screen's text settings ran with creation as the only exceptions in `ui-test-groups.json`. They now
  run with `projects`, like the rest of `AccountPrivacyUITests` and the screens that open them. `TextPreferencesView.swift`
  moved with them. No creation test opens that view and it uses no type of a creation file, and before this a change to the
  Account screen did not run its own 12 tests.
- 18 of this change's own tests got the time measured on GitHub's Mac (run 52669432889), 77 s more together than first
  estimated. The newest one is still an estimate. The times of main's tests are main's own, measured anew in #2986.

| Group on a PR, with #2696, #2958 and #2986 | Tests | Macs | Worst case, of 9,000 s |
|---|---|---|---|
| `smoke,creation` | 509 to 497 | 3 | 9,237 to 8,951 s |
| `smoke,projects` | 33 to 45 | the unit leg's | 6,403 to 7,294 s |
| `smoke,editor` | 319, the same | 3 | 6,527 s |

All 787 screen tests are still in a group. Creation has room for about two minutes more of recorded time, so it is still the
group to watch (KRI-1943).

**The one test that failed in the next run on iOS 27.2** (run 52706100594 on `8b43e8a36`: 73 run, 72 passed, both tests above
among them). `testASwipeRightAfterTheSwallowedJumpIsNotUndone` came to rest at 220 pt instead of above 350. The jump, the
finger, the app's looks, its corrections and the resting place were traced in 51 such swipes on an iPhone 14, once with iOS
27.2 (run 52722539101, measuring only) and once with iOS 26.5. They show two different things:

- *The 220 is the test's own.* The test waited 150 ms after the rebuild and swiped, whether the message was in place by then or
  not. On iOS 27.2 it was not in 5 of the 51: the jump had been asked for, but the chat still stood at -315, 215 pt over its
  top, or was just being laid out. (Left alone, the app's first look puts that right.)
  iOS puts a chat that is swiped there at its top, -100, and the four steps left make 220. None of the app's own scroll calls
  is in those traces after the finger, and the chat rests where the finger left it. What the reader does wins there too, but
  they are at the chat's top then and not at the message.
- *A fault in the app* (FM51), found in the same traces and on both versions. When a look falls into the millisecond in which
  the finger comes down, it sees the message 80 pt too high, which is the first step of the swipe, and scrolls the chat back
  under the finger. On iOS 26.5 it did so in 6 of the 51 swipes, on iOS 27.2 in 2, and the swipe ended in the wrong place, mostly
  160 pt short. The old test could not see it: it asks for more than 350 pt, and 403 is.

The test has no fixed wait and no way to skip now. The app tells it (debug builds only) when it is about to look. Of the looks
that find the message in place, the finger comes down with the second, with the third, which is the last, or 70 ms after the
second. The swipe and what is asked
after it are the same. New is that the chat rests within 2 pt of where the finger left it and has not scrolled itself since the
finger came down. Where the finger should have taken it is not asked: iOS 27.2 took back the first step of 30 of the 51 swipes
by itself. The way back without any touch is asked for by the tests of FM33 and FM49, as before, and now also in a chat that
moves by itself in the frame of three looks in a row.

How often a real finger meets such a look is not measured. It has to start moving within the same frame, while the app still
looks: about half a second after a white chat was built again, longer if the way up of FM49 is needed.

Not changed, no harm seen: `go(to:)` makes a jump in two steps, up to about 50 ms apart in the traces, and does not ask in
between whether a swipe has begun.

Nothing was run on a real iPhone at the time of writing. The pull request says what was run on iOS 27.2 after this.

## What it logs

Next to `chat.blankViewport` (`kri-1846-blank-chat-main-pin.md`), with the same fields and one more, `painted`: 1, 0, `unproven`
(nothing found, but this run of the app has never recognised a painted row) or `unknown` (nobody can see the chat, or it
is moving):

- `chat.listRebuilt` / `chat-list-rebuilt`: the list was built again.
- `chat.listRebuiltResult` / `chat-list-rebuilt-result`: whether the new one is painted, a second after the reader was put
  back. That is one to three seconds after the first line, and later by as long as FM49's way up takes.


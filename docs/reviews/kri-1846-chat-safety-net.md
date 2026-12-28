# KRI-1846: a safety net for the white chat

## What this is, and what it is not

The white chat of TestFlight 2277 is still not explained and still not reproduced (`kri-1846-hidden-chat.md`, "What this
does not claim"): the transcript's lazy stack had stopped drawing its newest rows, and neither swipes, nor "View question",
nor a trip to the home screen brought them back. Only a force-quit did.

This is a mitigation for that state, whatever causes it: when a chat has rows and draws none of them, its list is built
again, once, in a layout whose newest rows are not lazy. **It is not a fix of the cause, and no test here shows that it
would have saved the 2277 chat**: the tests make rows go missing on purpose.

## The rule

1. **Notice.** `ChatBlankViewportWatch` already notices a loaded chat that has rows and shows none for 300 ms. It trusts
   what SwiftUI says is on screen. If SwiftUI itself is wrong about that, it stays silent, and the phone's log could not
   rule that out. So the chat also asks UIKit what is painted (`ChatPaintProbe`: does any layer in the visible part of
   the scroll view have something to show?) at the moments the 2277 chat stayed white through: a swipe that ended, new
   rows, a jump to a question, the app coming back.
2. **Be sure.** The list is built again only after UIKit has found nothing painted three times in a row, half a second
   apart (about 1.3 s after the last row went), with the app in the foreground, nothing over the chat, no sheet open and
   no swipe going on. One painted look starts the count again.
3. **Once.** One rebuild for each time a chat is opened. If it does not help, that is logged and nothing more happens.

## Failure modes (written before the code)

Numbers continue `kri-1846-hidden-chat.md` (FM12 to FM25).

| # | Way the safety net goes wrong | Covered by |
|---|---|---|
| FM26 | The chat has rows, draws none, and nothing happens | `testAChatThatPaintsNoRowIsBuiltAgainAndRestsAtItsEnd` (7 and 60 rows), and on the whole app `testAChatThatLosesItsRowsShowsThemAgainAndKeepsWhatIsBeingWritten` |
| FM27 | SwiftUI counts a row as on screen that is not painted, so the watch never starts | `testAChatWhoseRowsOnlyCountAsOnScreenIsBuiltAgain`, and the same UI test (`counted`) |
| FM28 | It fires on normal lazy loading: a slow open, a fast swipe, rows that arrive a moment late | `testRowsThatArriveLateDoNotBuildTheListAgain`; a swipe is never blank (`ChatBlankViewportTests`) |
| FM29 | It fires on a chat that is drawn, because the count is wrong | `testAChatThatIsPaintedIsLeftAloneWhateverTheCountSays` |
| FM30 | It fires again and again (a rebuild that does not help, a rebuild that goes white itself) | `testAListThatStaysWhiteIsBuiltAgainOnlyOnce` |
| FM31 | It fires on a chat nobody can see: under the editor, behind a sheet, in the background, hidden until it has loaded, empty | `testAChatNobodyCanSeeIsLeftAlone`; in the background the probe cannot tell, so nothing happens (read, not tested) |
| FM32 | The text in the composer, its keyboard or its focus is lost | the UI test above: text, keyboard and focus. The composer is not part of the list |
| FM33 | A reader who follows the end is not at the end afterwards, or one who reads further up is moved to the end | `testAChatThatPaintsNoRow…` (the end), `testAReaderFurtherUpStaysThere` (further up, but not the same line to the point) |
| FM34 | Building the rows again sends something again, or buzzes, types out or animates old replies | the UI test above: no request other than reads. That rows do not type out, buzz or animate again was read in the code, not tested |
| FM35 | The log says "white" when it was not, or carries chat text | `testAChatThatIsPainted…` (`painted=1`), `testTheLogLineIsNumbersAndNamesOnly` |
| FM36 | The new layout is worse than the old one: "Latest", "View question", new replies, long chats, a tall card at the end | `testTheListTheSafetyNetBuildsWorksInALongChat`; FM36_RUN |
| FM37 | UIKit draws rows in a way the probe does not see (another iOS version), and every chat is rebuilt | `testTheProbeSeesRowsOnlyWhereTheyArePainted` on the iOS it runs on. The probe alone can only start a rebuild once it has seen painted rows in the same run of the app; otherwise SwiftUI has to count none as well. The rule of one rebuild for each opening bounds the rest |
| FM38 | Looking at the layers costs time in a long chat | `testLookingAtALongChatIsQuick` (400 rows: 0.25 ms on a Mac simulator) |
| FM39 | The rebuild closes a sheet a card has opened, or drops answers picked in a card but not sent | With a sheet open nothing is rebuilt. **Accepted:** options picked in a card but not sent yet are lost, in a chat where the card could not be seen |

Tests: `ChatSafetyNetTests` (the real transcript in a real window) and `ChatBlankViewportUITests` (the whole app, fixture
server). `ChatRowLossFixture` takes the rows away; it exists in debug builds only.

## What it logs

Next to `chat.blankViewport` (`kri-1846-blank-chat-main-pin.md`), with the same fields and one more, `painted` (1, 0, or
`unknown` when nobody can see the chat):

- `chat.listRebuilt` / `chat-list-rebuilt`: the list was built again.
- `chat.listRebuiltResult` / `chat-list-rebuilt-result`: a second later, whether the new one is painted.

So the next white chat on a phone says whether SwiftUI knew about it, and whether a new list was enough.

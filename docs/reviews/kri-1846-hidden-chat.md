# KRI-1846: a chat with rows that is never shown

## What this fixes

The transcript is drawn with `.opacity(isLoaded ? 1 : 0)`. `isLoaded` was `initialConversationLoaded`, which a chat
view starts with as false and which only three places set: a chat just created, the saved transcript, and the end of
the first server read. Rows can arrive without any of them:

1. A clip attaches. `BackgroundUploadCoordinator.attachedThreads` keeps the thread the attach returned until the app is
   quit.
2. The creator opens another chat and comes back. The chat view is built again and `onReceive` hands it that thread at
   once: title, format, question and rows are all there.
3. `restoreCachedTranscript()` stopped at `guard events.isEmpty` and returned without showing the chat.
4. The rows stay at opacity 0 until the first server read ends. On a connection that does not answer, that is up to the
   60 s request timeout.

The chat is then completely white with its title, format, "View question" bar and composer drawn. Only a force-quit
helps at once, because it empties `attachedThreads`. `ChatBlankViewportWatch` could not report it: it ignored a chat
that is not loaded, and rows at opacity 0 count as on screen.

## What this does not claim

It was found while replaying the white chat of TestFlight 2277 (iPhone 14, iOS 27.2.1, 2026-12-27: a short Talk to
camera chat, white for at least 21 s after a clip was added, a question still open, back to normal after a force-quit).
It looks the same, but **that recording was not this fault**. The phone's own system log of those seconds and the
recording say so:

| Seen | What it rules out |
|---|---|
| The chat's update loop was running: one request kept failing at the loop's longest wait (15 s). That loop starts only after the first read has ended | a chat still hidden at opacity 0 (this fault) |
| The chat had been open for longer than a request may take (60 s timeout), and later requests failed at once (no connection), so no first read could still be waiting | the same |
| The white area is pure white (255) in every sampled frame | rows under the bottom paper scrim (#2931): it lets 14 % through, black text would show |
| "View question" left the chat at its very top. The jump goes to the newest rows' block first (`newestRowsID`), then glides to the question's row inside it. On the simulator the first step puts the chat at its top and the second moves it on. On the phone the second did nothing, so the question's row did not exist | rows that are drawn but covered or transparent |
| The "Connection interrupted" card, due after every failed read and drawn at the end of the same block, was missing too. It was there after the restart | a chat whose rows were lost as data, with the block itself still built |

What is left: the transcript's lazy stack had not built its newest rows, with their block on screen, and neither
swipes nor a trip to the home screen made it. Why is not known. The log does not reach back to the moment the chat
went white, and a `chat.blankViewport` line from before it would be gone too. The steps the log shows (a clip added
online, away, back without a connection, a second clip, the "Connection interrupted" card, away, back, swipes, "View
question") stay drawn on the iOS 26.5 simulator, in two variants. On iOS 27.2 (GitHub run 52135192210, iPhone 14
simulator) 863 random orders of the things that move the chat and five shorter UI replays stay drawn as well. So that
case stays open, and KRI-1846 with it.

## The fix

- The chat is hidden only while it has no rows (`showsConversation`), instead of until one of the three
  places above sets the flag.
- The saved transcript is read even when the chat already holds a kept thread, and merged with it. Chat history is
  append-only, so a merge by event ID cannot put old text over new.
- A kept thread is history: until the server answers, its questions stay read-only, as in a chat shown from the saved
  transcript, and none of its replies buzzes or types itself out as new.
- `ChatBlankViewportWatch` counts a hidden chat with rows as blank and says so in a new field, `hidden`.

## Failure modes (FM12 to FM17 written before the fix, FM18 and FM19 from the review)

Numbers continue `kri-1846-blank-chat-main-pin.md` (FM1 to FM11).

| # | Way the chat stays white, or the fix goes wrong | Covered by |
|---|---|---|
| FM12 | A chat reopened after a clip attached keeps its rows hidden until the server answers | `ChatBlankViewportUITests/testReopeningAChatAfterAClipShowsItsRowsWhileTheServerIsSilent` |
| FM13 | The same for rows from any other source while the first read hangs (the format read, a clip that attaches meanwhile, a waiting upload) | by construction: one rule at the one place that hides the chat. No test of its own |
| FM14 | The reopened chat shows only what the attach returned, or loses a reply | by construction: union by event ID. No test of its own |
| FM15 | The chat flashes the kept thread before the saved transcript is read | by construction: nothing is shown until that read has ended. No test of its own |
| FM16 | A chat with nothing to show yet flashes an empty chat before its history | no rows: still hidden, as before |
| FM17 | The watch stays silent on a hidden chat, or reports one that is only opening | `ChatBlankViewportTests` (hidden with rows, opening without rows) |
| FM18 | Old replies buzz and type themselves out when the chat is reopened (happened before too, when the server answered) | read in the code. No test of its own |
| FM19 | An answered question of a kept thread can be tapped again (the server refuses it) | read in the code. No test of its own |

A chat with no rows on the phone and a server that does not answer still opens white, without a sign that it is
loading (FM16). That is as before and not part of this change.

## Evidence

iPhone 17e simulator, iOS 26.5, offline fixtures.

| Run | Result |
|---|---|
| FM12 test, old rule for hiding the chat, new watch | fails: the message is not shown, the chat area has no ink at all for the 3 s it is watched, and the watch reports it (`chat.blankViewport` 1) |
| FM12 test, fixed | passes, watch silent |
| The same reopening on iOS 27.2, code before the fix (run 52135192210) | white, and it stays white through 5 s, swipes, the add-footage sheet, the keyboard and the home screen, while the app counts a row on screen |
| Same steps without adding a clip, old code | rows come from the saved transcript: not white. The kept thread is what makes the difference |

# KRI-1841: after one offline failure, no chat can send

Reported 2026-12-18 on TestFlight build 2236: a message sent in Airplane mode showed
"Mesaj doğrulanamadı · Mesajı tekrar dene", and afterwards Send stayed grey in every chat,
through a relaunch and a network change. The server saw only reads from that phone. The
same account sends from a second phone, so the state lives on the device. The phone is
kept stuck on purpose.

## What the code says (origin/main 206ed896f)

- Send saves the chat's receipt as `unconfirmed` (UserDefaults key
  `kria.chat-submission.<thread>`) before the POST. A failed POST leaves it there.
- Any receipt disables Send in that chat (`blocksSubmission` includes `sendReceipt != nil`).
- `unconfirmed` survives a relaunch (`ChatSendMachine`: `(.some(phase), .relaunched) → phase`).
- Nothing re-sends it except a "Retry message" tap: no retry on launch, on reconnect or in the
  foreground. "Reconnect" only reads the project and the delta.
- The first good read after reconnecting removes the "Tap Retry message" sentence.
- Every send gate is per chat. No global gate was found, so "every chat" needs one of:
  1. each of those chats has its own unconfirmed receipt;
  2. those chats are blocked for their own reasons (an `accepted` receipt keeping
     "thinking" on, an upload stuck in progress, dictation busy);
  3. a path the code read missed.

Only the stuck phone can say which (T1). The server already makes a re-send safe: `submit_turn`
looks the turn up by `(thread_id, client_event_id)` first and replays the 202 for the same body;
a stale revision answers 409 `thread_revision_stale`.

## Step 1: send-state diagnostics (this PR's first part)

The app now writes, at launch and whenever a chat opens:

| Line | Fields |
|---|---|
| `chat-send-state kind=receipt` | `thread`, `phase`, `event` (clientEventID), `revision`, `after`, `runtime`, `body` (frozen request stored, 0/1), `turn` (0/1), `awaited` (held uploads), `context`, `reason` (`launch` / `chat-open`) |
| `chat-send-state kind=held-index` | `count`, `threads` |
| `chat-send-state kind=uploads` | `thread`, `inProgress`, `failed` |
| `composer-send-disabled` | only while Send is off with text in the box: `text`, `sending`, `blocks`, `stub`, `dictation`, and the workspace's `thinking`, `receipt` (phase), `footage`, `isSending`, `acting` |

Ids, phases, numbers and flags only; never the message, the draft or anything typed
(`ChatSendDiagnosticsTests`). The lines go to the release log (`com.kria.app`,
category `creation-action`, public) and to `Caches/native-preview-diagnostics.json`.

### Reading it on a TestFlight phone (T1)

A TestFlight build's app folder cannot be downloaded from Xcode, and a locally built dev app has a
different bundle id, so it cannot see TestFlight's stored data. So T1 reads the release log over a
cable:

1. Update the stuck phone to a TestFlight build that contains this diagnostics change and
   **not** the self-heal fix (which would resend the stuck message and erase the evidence).
   Update in place from TestFlight; deleting the app wipes the stored state.
2. Do not tap "Retry message" or "Reconnect" before step 6.
3. Force-quit Kria. Plug the phone into the Mac, unlock it, trust the Mac if asked.
4. On the Mac, open Console, select the iPhone, start streaming, search `send`.
5. Open Kria. Open the chat with the failed message and type one letter in the box
   (do not send). Do the same in a second chat whose Send is grey.
6. Copy every `chat-send-state` and `composer-send-disabled` line onto KRI-1841.

Reading: a chat whose `composer-send-disabled` line says `receipt=unconfirmed` is cause 1;
`receipt=accepted` or `thinking=1` with no receipt, `footage=1`, an `uploads` row with
`inProgress>0`, or `dictation=1` is cause 2; `blocks=0 sending=0 dictation=0 stub=0` with
Send still grey is cause 3.

## The fix (PR B): a message that never got its answer re-sends itself

`ChatSendDispatcher` owns every `.unconfirmed` receipt. It posts the frozen request again with the
same `client_event_id`, so the server (`submit_turn` looks the turn up by that id first) answers
with the turn it already has or takes the message once.

- **When:** at launch, when the connection comes back, after a good chat poll, when the app comes to
  the front, on Retry, and on Reconnect. Automatic triggers wait while the phone reads offline and
  back off 2, 5, 15, 30, 60 s after a failure. Retry and Reconnect always try.
- **Answers:** 202 marks it accepted and the chat follows Kria's turn. A 409 or a refusal gives the
  text back to the box (a card answer stays with its card).
- **Giving up (D6):** after 5 failures while online, or 10 minutes online with no answer, the server
  is read first: a message it already holds is acknowledged (FM6); otherwise the text goes back with
  "Kria couldn't send this. Your text is back in the box." Failures while offline do not count.
- **Screen:** "Message not confirmed. Retrying…" (or "…when you're back online"); the Retry
  sentence stays while the message waits (D4); a tap that cannot get through says why (D5).
- **Logs:** each re-send that did something writes `chat-resend <trigger> <outcome> thread=<id>`
  to the release log (`com.kria.app` / `creation-action`).

Tests: FM1–FM6, FM11, FM13 in `ChatSendDispatcherTests`; D4 in `ChatWorkspaceTests`; FM7–FM10 in
`CreationUITests` (the fixture's `KRIA_CHAT_OFFLINE` makes the phone read offline after the first
lost send). `testUnconfirmedSubmissionSurvivesAppRelaunch` now expects the launch sweep to send the
message without a tap.

## Follow-up: regressions after #2809 (2026-12-26)

**A. Retry on a refused song-range answer reset the card with no reason.** Nightly run 51861447440 (main 8c65fbcc6)
failed `SongRangeQuestionUITests.testUnconfirmedRangeRetryKeepsTheRejectionOnTheCard` 3 of 3. Before #2809 the screen
re-sent the answer itself and its 422 `song_range_invalid` catch set `songRangeProblem`. #2809 moved every re-send to
`ChatSendDispatcher`, whose refusal path clears the receipt and, for a card answer, puts nothing in the composer and
sets no problem, so the card came back empty.

Failure modes, before the change:
- A re-sent song-range answer is refused with 422 `song_range_invalid` -> the card shows the server's reason, the
  composer stays empty, Retry goes | `ChatSendDispatcherTests.testARefusedCardAnswerKeepsItsReasonForTheCard`,
  `SongRangeQuestionUITests.testUnconfirmedRangeRetryKeepsTheRejectionOnTheCard`
- A re-sent song-range answer meets 409 `song_range_stale` -> the card closes, no alert (as Send) | handled in
  `showRefusedAnswer`; not separately tested
- A re-sent moments or mark answer is refused -> its card says why (as Send) | handled in `showRefusedAnswer`; not
  separately tested
- A refused composer message -> unchanged: text back in the box with a line |
  `ChatSendDispatcherTests.testStaleRevisionGivesTheTextBack`

Change: the dispatcher records the refusal of a card answer (`refusedAnswers`, taken once); the open chat shows it on
the card exactly as the Send path does.

**B. `CreationUITests.testOtherChatsSendWhileOneMessageWaitsForTheConnection`** failed on #2696 (ui-2, 2 of 3
iterations: Send off in Chat 2 right after typing) and passed in the nightly. The code read did not show which term
holds Send off in a chat with nothing stored. The Send button now carries, in UI tests only, the composer's
release-log line of `canSend` terms as its accessibility value, and the check waits up to 3 s and prints it. The
iteration that failed first also shows a typing flake (`"Waiting for the connec"`), which is the test runner's.

### Review follow-up (Tadic, #prs 2026-12-26): the other card refusals

On Retry, the stale-range and moments refusals took the same path as the song-range reason (A). The view
handled them, but no test covered them.

The view's mapping now lives with the stored refusal, as `ChatSendDispatcher.RefusedAnswer.cardLine`, so
it can be tested, and the view only draws the line. The behaviour is unchanged.

The ways it could fail, each with its test in `ChatSendDispatcherTests`:
- a stale range (409 `song_range_stale`) comes back as a draft, or its question stays open
  → `testAStaleSongRangeRetryClosesItsQuestion`;
- a refused moments answer (422 `moment_order_invalid`) loses its reason
  → `testARefusedMomentsRetryKeepsItsReasonForTheCard`;
- a refusal that is not the card's (another 422 code) still draws a line on the card
  → `testARefusalThatIsNotTheCardsDrawsNoLine`.

Regression B, "another chat sends while one waits", is still not root-caused. Its proof is the UI test
itself: Chat 2 sends while Chat 1 waits, and Chat 1's message appears exactly once (`firstSent.count == 1`).
It has to pass on the full iPhone run.

### Regression B, root cause (2026-12-27)

The app was right and the test started in the wrong chat. The workspace remembers the chat open last
(`kria.workspace.last-project-id`) and reopens it at launch. `-perf-reset` cleared the seeded chats, their drafts and
their stored sends, but not that key. The test ends in Chat 2, so the next launch on the same simulator opened Chat 2:
the message that waits for the connection was written there, "open Chat 2" stayed in the same chat, and Send was off
because that chat did have a message waiting. Chat 1 then had no message and no Retry.

#2696's run 51834342447 (ui-2) shows each step. Attempt 1 failed only on a late read of the typed text (the message it
then sent was whole) and passed every later step, ending in Chat 2. Attempts 2 and 3 failed at Send in Chat 2 and at the
missing message in Chat 1, with no Retry button there. So one harmless miss made the retries fail.

Failure modes, before the change:
- a reset launch opens the last run's chat, so the test writes in the wrong one -> `-perf-reset` forgets the key, and
  the test first checks that Chat 1 is on screen
- the typed text arrives after `typeText` returns -> the helper waits up to 5 s for the whole text, then compares it
- the waiting message goes twice, or into the other chat -> the test counts both messages in both chats after both sends:
  one in its own chat, none in the other
- the composer is tapped while the drawer is still closing -> the drawer's rows leave the accessibility tree when the
  close starts, so the helper also waits until the composer is hittable and back inside the screen (seen once locally:
  the composer read x 394 on a 402 pt screen and the typing had no focus)
- a relaunch that must keep the open chat loses it -> those launches do not pass `-perf-reset`
  (`testUnconfirmedSubmissionSurvivesAppRelaunch`)

No app behaviour changes: `PerfFixtures` runs only in UI-test launches.

### Main run 52171676109: "one of two messages sent" (2026-12-28)

`testLaunchResendsEveryStoredUnconfirmedMessageAndNothingElse` failed on main `e0f9da201` with `["second"]` instead of
both ids. The app sent both: the job's log has `chat-resend launch accepted` for both chats, and that line is written
only after the POST call returned. The test's recorder lost one.

`ChatSendDispatcher.sweep` starts one task per chat, so the two POSTs run at the same time. `FakeTurnAPI` was
`@unchecked Sendable` and off the main actor, and appended to a plain array from both threads. The older tests post one
message at a time and could not hit it.

Failure modes:
- two appends land together and one is kept -> a message that was sent looks lost, as on main
- the same race with a double send -> the second POST is not counted and an exactly-once test passes wrongly
- the app itself skips a chat in the sweep -> not hidden by the fix: no assertion changed, and `accepted` is still
  logged per chat

Fix: `FakeTurnAPI` is on the main actor and no longer `@unchecked`, so the compiler rules the race out.

Proof, the real test on a local simulator, no retries:

| Recorder | Runs | Failed | Sends the app logged as accepted |
| --- | --- | --- | --- |
| before the fix | 2,000 | 3 | 4,000 |
| before the fix, second session | 868, then the test process crashed (`signal segv`) | 6 | 1,736 |
| after the fix | 2,000 | 0 | 4,000 |

The second session was meant to be the "after" run. Started right after a rebuild, the simulator loaded the replaced
install (`containermanagerd/Dead/...`), so the old recorder ran again. A local run counts only when the session log's
"Loading test bundle at" is not under `Dead/`; the last row's bundle UUID was also read from the running process.

### Song-range Retry test: the tap races the automatic re-send (2026-12-28)

On `812fb691a`, `testUnconfirmedRangeRetryKeepsTheRejectionOnTheCard` passed 3 of 5 local runs. In the two failures the
app was right: Retry shows for about 1.2 s, then Kria sends the answer again by itself, the server refuses it, and the
card says "That starts after your song ends." XCUITest first looked for Retry after about 1.4 s, so it was gone.

The same runs showed a gap in the app: after an automatic re-send is refused, "Connection interrupted ... Tap Retry
message" stayed until the next poll, asking for a tap on a button that no longer exists.

Failure modes, before the change:
- the automatic re-send goes before the test taps -> the manual path is not tested -> the phone reads offline in that
  test (`KRIA_CHAT_OFFLINE=reads-offline`), so only the tap sends; the tapped POST still reaches the server
- the automatic path is refused and the card shows nothing -> own test, with no tap
  (`testARangeAnswerKriaSendsAgainKeepsTheRejectionOnTheCard`)
- the refusal is on the card but the "Tap Retry message" box stays -> both tests check that it is gone
- clearing that box hides another problem -> `clearChatRefreshRecoveryMessage` removes only connection and
  unconfirmed-send lines; every other message stays

No assertion was removed or loosened: the refusal text, the empty composer and the missing Retry are checked in both.

Proof, local simulator, no retries, every run checked for the current test bundle:

| Test | Chat view | Passed |
| --- | --- | --- |
| manual Retry tap | main's (red control) | 0 of 2 |
| automatic re-send | main's (red control) | 0 of 2 |
| both, 3 runs each | this branch without the line that clears the box | 0 of 6, all on the box check |
| manual Retry tap | this branch | 5 of 5 |
| automatic re-send | this branch | 5 of 5 |
| all of `SongRangeQuestionUITests` | this branch | 10 of 10 |
| two chats, each message once | this branch | 3 of 3, and 5 of 5 on `812fb691a` |
| `ChatSendDispatcherTests` | this branch | 30 of 30 |

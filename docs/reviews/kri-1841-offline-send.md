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

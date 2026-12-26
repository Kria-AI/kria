# KRI-1926: a chat edit reaches the open Editor even when a read of it is lost

Found in the KRI-1844 phone test (iPhone 14, TestFlight 2273, weak 5G/Wi-Fi, 2026-12-26). Thread
`275f9d57-68f0-4142-8302-03acdb41d943`, job `ba21023b-6205-4bdd-8e15-1c1f39a59bea`.

## What the creator saw (UTC)

| Time | |
| --- | --- |
| 13:37:38 | the chat applies "Altyazıları biraz yukarı taşı" (`draft_applied`, draft revision 2) |
| 13:39, 13:51 | the Editor still draws the captions at the old height, Save is inactive |
| meanwhile | the chat keeps polling `/delta?...carry=projection,approval,draft&known_revision=21`, always 200 |
| 14:00 | after leaving and reopening the project: the new height, Save active |

## How an edit got lost

The phone's logs do not say which read was lost, so every place that could lose it was read. The Editor learns of a chat
edit from one read of the chat's draft. The chat asks for it once per batch of new events, and a poll takes the events in
once: with nothing new the server carries no draft, so 200s keep coming and nothing asks again. The read was dropped
without a retry when:

1. **an open could not read the draft.** `load` and `reloadLatestKeepingLocalEdits` read it with `try?`. The second one
   runs after an open from the phone's own copy. The video opens, the old height stays, Save is inactive, the polls are
   fine, and a new open fixes it: this fits the evidence best;
2. **the chat's one ask was skipped.** It was skipped when another read of the same poll failed first, when the chat still
   counted as answering, or when a full chat read had brought the events before the poll did;
3. **the Editor was busy** (a Save, a drag, text being typed), or the read was cancelled with the screen that asked;
4. **the connection failed in a way the app did not count as one**, for example while connecting securely.

A plain offline failure of the ask itself was already retried.

## Fix

- `NativeEditorSession`: every way out of a draft read now names its outcome. An answer the Editor could not use is read
  again on the existing retry schedule (1, 3, 9, 27, 60 s). While a Save, a drag or typing holds the document, it waits
  without asking the server. A draft read that failed during an open is read again on the same schedule, unless the
  answer was final (no draft, signed out, project gone, chat runtime off).
- `ChatWorkspaceView`: new events leave a note that the Editor has to be asked. The note is cleared only by asking.
- `refreshFailure` counts any `URLError` as a failed connection, so these reads are tried again.

Limits kept: nothing retries when signed out, when an update is required, when the project is gone or the runtime is off,
and a lasting conflict stops after two retries.

## Checks

Failure modes, written before the code (chat edit = the captions move from 0.86 up):

- the open's own read of the draft fails (offline, 503) -> the edit arrives by itself | `ChatDraftStagingTests.testAChatEditTheOpenCouldNotReadArrivesWithoutReopening`
- the same after an open from the phone's own copy | `NativeEditorSessionTests.testAChatEditTheRevalidationCouldNotReadArrivesWithoutReopening`
- the edit arrives while a Save runs -> staged after it | `ChatDraftStagingTests.testAChatEditThatArrivesDuringASaveIsStagedAfterIt`
- the read is cancelled with the screen that asked for it -> read again | `ChatDraftStagingTests.testAChatEditWhoseReadWasCutShortStillArrives`
- the edit arrives during a drag, or while text is typed -> it lands once that ends, with no read before | `ChatDraftStagingTests.testAChatEditThatArrivesDuringAGestureOrTypingLandsOnceItEnds`
- the connection breaks in another way than "offline" (-1200, -1011, -1017) -> read again | `ChatDraftStagingTests.testABrokenConnectionOfAnyKindIsRetried`
- the creator asks in the chat sheet of the open Editor and the read breaks -> the caption moves, Save is active | `EditorChatSheetUITests.testAChatCaptionMoveShowsInTheOpenEditorAfterABrokenRead`
- the Editor opens with no connection for the draft, and the chat has nothing new to say -> the same | `EditorChatSheetUITests.testAChatCaptionMoveShowsInAnEditorThatOpenedWithoutIt`
- the retry never ends when the answer is final -> it does not start | the existing signed-out, project-gone, runtime-off and lasting-conflict tests

On an iPhone 17 simulator (iOS 26.5), 2026-12-26, all eight new tests fail on the app code without the fix: in the two UI
tests the caption stays at 86% of the frame, in the unit tests the chat's edit never arrives and there is nothing to
save. With the fix all eight pass.

Not tried on a real iPhone.

# KRI-1932: a Save never leaves out a chat edit the Editor has not read

Found while fixing KRI-1930 (phone test of 2026-12-26, TestFlight 2273, weak connection, thread
`275f9d57-68f0-4142-8302-03acdb41d943`). Kria placed a scene and said "Added". The scene was in no saved video.

## Cause

The chat's edit is a draft on the video as it is now. The Editor learns of it from a read of its own. Save sends the lanes the
creator changed and makes a new video from them. When Save came before that read:

1. the new video had no scene, because the Editor did not know one;
2. the chat's draft stayed on the video before it. A draft of an earlier video is history, so no later read brings it back.

The server could see both at that moment and said nothing.

## Fix

- **The Save says what it has read.** `chat_draft_revision` in `editor-commit` is the newest chat draft the Editor has used for
  this video, or `null` for none.
- **The server refuses to leave an edit out.** When the current draft is newer than that, the answer is 409 `chat_edit_unread`
  and nothing is stored. The check runs under the Item and Job locks that every writer of a draft takes, so a scene placed at
  the same moment is either seen by the Save or placed on the new video.
- **The phone answers it without asking the creator.** `NativeEditorSession.save` reads the draft (again after 1 and 3 s when a
  read is lost), puts it under the creator's own edits with the merge the Editor always uses, and sends the Save again.
  If any read after the tap on Save replaced one of the creator's edits, the Save remembers it and waits, even when a later
  recovery read finds the draft already applied, or when it was still waiting for a clip being added.
- **When no read gets through, nothing is saved.** The edits stay and Save says so. Before, it reported "Saved" on a video
  without the scene. This also holds when the chat cannot be read any more: the runtime is switched off, or the project was
  started over or deleted elsewhere. Every later Save asks the chat again. When no chat edit waits, the server takes the Save
  although the chat cannot be read.
- **What was read belongs to one cut.** When the chat moves an open Editor to another cut of the same video, that cut starts with
  its chat edit unread, and the Editor reads and shows it right after the move. A draft of another cut never counts for the cut
  on screen.

No flag, no new text, no migration. Each side works with an older other side: a build that does not send the field saves as it
did, and an older server ignores the field. The API deploys before the app reaches TestFlight.

## Failure modes, written before the code

Server, on Postgres through the phone's own requests (`tests/kria/test_save_unread_chat_edit_postgres.py`):

| # | Case | Expected |
| --- | --- | --- |
| 1, 2 | the Editor opened before the clip was placed, or never read a draft | 409, nothing stored, draft untouched |
| 3 | the chat took an edit back and the Editor still shows it | 409 |
| 5 | the Save after the read | the clip once, with the creator's title. It is the card the chat placed, same id and time, in the saved video, when the project is opened again and in the recipe the phone exports |
| 6 | the creator took the clip out after reading it | saved without it |
| 7 | the chat changed nothing; the draft is of an earlier video; the draft is the last Save's own | saved |
| 8 | a build that does not send the field | saved as before |
| 9 | the clip is being placed at that very moment, its draft not committed yet | the Save waits for it, then 409, nothing stored |
| 10 | the Save is being stored while the clip is placed | the clip waits, and lands on the new video |

Phone, with a scripted server that keeps the same rules (`KriaTests/UnreadChatEditSaveTests`). "Old" is what the app did before
this change in the same test:

| # | The Save is sent | Expected | Old |
| --- | --- | --- | --- |
| 1 | before the read; also from Save and exit | the scene once and the creator's title, also after opening again | saved without the scene |
| 2 | after a read that failed, and the next one fails too | the same | saved without the scene |
| 3, 4 | and the read, or the scene itself, arrives while it is on its way | the same | saved without the scene |
| 5 | from an Editor that could not read the draft when it opened | the same | saved without the scene |
| 6 | after the chat took its edit back | saved without that edit | saved with it |
| 7 | on a video that was also saved elsewhere | both are taken in | without the scene when the draft could not be read at first |
| 8 | as the retry of a render that did not start | the same | saved without the scene |
| 10 | while no read gets through | not saved, edits kept; the next Save works | saved without the scene |
| 11 | while something is dragged | waits until the finger is up | saved without the scene |
| 12 | and the chat's edit replaces one of the creator's | not saved over their head: notice, one Undo away | saved without the chat's edit |
| 13 | while the chat keeps editing | stops after one more try, edits kept | saved without the scene |
| 14, 15 | with nothing unread; to an older server; runtime v1 | one request, no extra read | same |
| 16 | while the chat cannot be read any more (four answers of the server), known before the Save or not | not saved, edits kept, twice in a row; with no edit waiting it is saved | saved without the scene |
| 17 | after the chat of 16 is back | the scene once and the creator's title; the "not linked" notice is gone | already saved without it |
| 18 | when the chat's newest draft is of another cut of the video | an edit waiting on this cut is not left out | saved without the scene |
| 19 | after the chat moved the open Editor to another cut, with or without an edit of the creator's own | the other cut's scene is shown before any Save and is in the saved video, with the title | saved without the scene |
| 19 | and the read of that cut's edit does not get through | refused once, read, saved with the scene | saved without the scene |
| 20 | after a draft of another cut arrived while text was being typed | it does not count for this cut: its own scene is not left out | saved without the scene |
| 21 | and only the read after the refusal shows that the chat is on another cut | nothing is saved; the other cut is shown with its scene and the creator's title, and the next Save has both | the other cut saved without its scene |
| 22 | the recovery read fails once, and while it waits a background sync applies a chat edit that replaces one of the creator's | not saved over their head: notice, one Undo away | saved over the replaced edit |
| 23 | while a clip is still being added, and the chat's edit replaces one of the creator's meanwhile | the same, before any request | as 22 |
| 24 | again after 12, 22 or 23, with or without Undo; or for the first time after the notice | saved as the creator sees it, in one request | saved |

16 to 18 came with the review of the PR. After a refusal, its first version sent the Save once more without the field when the
chat was switched off, and the server takes that for an old app.

19 to 21 came with its second review. The Editor noted the draft that moved it to another cut as read before it had used the
chat's edit in it. 20 was right in the PR already; its test keeps it so. Each of the four tests runs twice: for another cut, and
for another item whose cut has the same name.

22 came with Gatekeeper's review. Recovery returned `.replaced` only when its own sync did; a background sync during the retry
wait could apply the replacement, the next recovery sync then returned `.settled`, and the Save went out. 23 is the same gap one
step earlier, before the first request. 9 and 10 of the server's table answer a note of that review: the locks were already right,
and no test had raced them.

The whole journey, real chat and Editor with a scripted server:
`PlacedSceneOpenUITests.testASaveBeforeTheSceneIsReadStillHasIt`. The Editor opens with no connection for the chat's edit. The
creator adds a title and taps Save. The first Save is refused, the second has the title and the scene, once, where the server
placed it. Back to the chat and Open again: the scene is there.

## Checks

- With the phone's half switched off (`chat_draft_revision` never sent), 14 of the first 17 phone tests fail, and so does the
  journey: one Save, without the scene. The three that pass guard what must not change. Without the server's check, 5 of its 7 tests
  written by then failed.
- With the PR's first version, the three tests for 16 to 18 fail: in all eight cases of 16 a video without the scene is saved.
  With the review fix they pass. On that commit: `UnreadChatEditSaveTests` (20) and `PlacedCardTests` (15) 5 times each, 17 unit
  classes around the Editor's Save (785 tests) and `PlacedSceneOpenUITests` once, 0 failed.
- With the first review fix only, the three tests for 19 and 21 fail: the other cut is saved without its scene, and the Save names
  a draft (`.read(9)`) that was never shown. The one for 20 passes. It is the same for another cut and for another item. With the
  second fix they pass.
- With the second review fix only, the test for 22 fails: after a failed recovery read, a background sync replaces the creator's
  edit, and the Save goes out (`generation` 2 instead of 1, for both the overlay move and the clip trim). With that replacement
  remembered for the whole Save attempt, it waits. On `0c0229060` (iPhone simulator, iOS 27.2): `UnreadChatEditSaveTests` 25
  passed, 0 failed; the new test failed without the fix and passed again once the fix was restored.
- On `a9e8d64fb`, which has the fix for 22, the test for 23 fails: the replacement comes before the attempt counts as begun, and
  the Save goes out over it. With the flag kept from the tap on, `UnreadChatEditSaveTests` (28) and `PlacedCardTests` (15) pass 5
  times each. Once each: 17 unit classes around the Editor's Save (786 tests) and `PlacedSceneOpenUITests` (2), 0 failed.
- Merged with main `f77bcbd22`, which holds KRI-1939 (#2973) in the same phone file: 37 unit classes around the Editor (1,069 tests)
  and the UI classes of both changes (`PlacedSceneOpenUITests`, `NativeEditorPlaybackAdmissionUITests`, `OverlayEditVerifyUITests`,
  `SceneClipUITests`; 18 tests) once each, 0 failed, 0 skipped.
- 9 and 10 of the server's table fail when the Save checks before it takes its locks: the Save goes through without the clip, and
  the clip does not wait for the Save. With the check where it is they pass, 5 runs of 5.
- Before the review fix, on main `385158d49` (local iPhone 17 simulator, iOS 26.5): `UnreadChatEditSaveTests` and `PlacedCardTests` 5
  times each, `PlacedSceneOpenUITests` 3 times, `SceneClipUITests` and `OverlayEditVerifyUITests` once, and the whole unit suite
  except the export and OCR proofs: 4,298 passed, 0 failed.
- The bodies #2926 pinned (`effect_group_requests.json`) now carry the field: the app builds them and the server accepts them.
- The PR changes files outside the UI test groups, so its CI runs only the smoke UI tests, not the journey.

## Limits

- Not tried on a real iPhone.
- An older app still loses the edit. The server cannot tell what such a build has read.
- Cutting or moving a **clip** and a chat edit are never mixed (existing rule, `NativeEditorMerge`): the chat's edit is shown, the
  creator gets the notice "Some of your edits were replaced", and Undo restores theirs. Save then waits for the creator.
- Nothing repairs videos that were saved without the scene.

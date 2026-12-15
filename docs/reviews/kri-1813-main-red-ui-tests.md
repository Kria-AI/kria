# KRI-1813: two iPhone UI tests that failed on main

Main's push CI skips the iPhone UI legs. These two tests failed on `main` and only showed up when a PR's UI shard ran them; PR #2696 was the first.

## 1. `MomentOrderUITests/testARefusedAnswerKeepsTheCardAndTheChoicesAndSaysWhy` (app bug)

**What the creator saw.** She answers the moments card: one moment "not in my clips", one "let Kria pick". The server refuses the answer (422 `moment_order_overlap`). The card comes back with the reason, but her choices are gone, so Send stays disabled until she answers every moment again.

**Root cause.**
- Since the shared ask lifecycle (#2532, #2534), an in-flight answer's pending user message already counts as the answer. `ChatTranscriptMessage.askEntry` puts the pending `momentOrderAnswer` into the entry's answers, and `AskFold.fold` closes `.answer` asks on any matching entry, pending or not.
- `MomentOrderCard` therefore shows its receipt while the send is in flight. That replaces `MomentOrderActiveCard` and drops its `@State` draft.
- When the refusal removes the pending message, the card is built again from the question. `momentOrderAsk` in `ChatWorkspaceView` says "the choices are kept", but they were not.
- `SongOrderCard` keeps its state on the outer card and was not affected.

**Fix.** The draft is now `@State` on `MomentOrderCard`, which keeps its identity (`.id(question.questionID)`) through open → answered (pending) → failed. `MomentOrderActiveCard` takes a binding. A newer question still gets a fresh draft, because its id changes.

**Failure modes checked**

| Failure mode | Check |
| --- | --- |
| Skip and delegate choices lost after a refusal | `:161`, `:162` |
| A pointed window lost after a refusal | `:160`: m-bite still `5.00-6.50` |
| Send stays disabled after a refusal | `:166`: the retry goes through |
| The reason is hidden when the card comes back | `:158–159` |
| Approval offered after a refusal | `:163` |
| A replaced question keeps the old draft | `testAStaleAnswerRefreshesToTheNewestCardAndSaysSo` |
| An older server shows no card | `testAnOlderServerShowsTheQuestionTextWithNoCard` |

## 2. `SceneChatUITests/testAFailedChangeSaysWhyKeepsTheSceneAndAnotherCanStart` (test out of date)

- **Behaviour.** #2716 made `SceneSetCoordinator.beginPromptEdit` reopen the prompt editor on the words a failed prompt change tried, so the creator does not retype them. Save is therefore enabled on that open.
- **What failed.** The test's shared helper still asserted Save disabled on every open. It failed on the second open, after the failed change (`:473`).
- **Change.** The second open now asserts the kept words (`Eleven dots move from a 4-4-2 to a 4-3-3. More contrast.`) and Save enabled, then sends them again. The first open still asserts the scene's own prompt with Save disabled.

## Runs

- **Setup:** local, 2026-12-14, iPhone 17e simulator (iOS 26.5), Xcode 26.6.
- **Build:** one build folder, arm64, `build-for-testing` for each revision.
- **Main:** `fa3dc96d8` with this branch's two files checked out from main.
- **Fix:** this branch.

```sh
xcodebuild -project Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath src/apps/ios/.derived-data CODE_SIGNING_ALLOWED=NO ARCHS=arm64 ONLY_ACTIVE_ARCH=YES \
  -destination "platform=iOS Simulator,id=<iPhone 17e>" \
  -only-testing:KriaUITests/MomentOrderUITests/testARefusedAnswerKeepsTheCardAndTheChoicesAndSaysWhy \
  -only-testing:KriaUITests/SceneChatUITests/testAFailedChangeSaysWhyKeepsTheSceneAndAnotherCanStart \
  -test-iterations 3 -parallel-testing-enabled NO -testLanguage en -testRegion US test-without-building
```

| Test | main `fa3dc96d8` | this branch |
| --- | --- | --- |
| Moments, refused answer | 0/3: `:161`, `:162`, `:166` each time | 3/3 |
| Scene, failed change | 0/3: `:473` (`XCTAssertFalse` Save enabled) each time | 3/3 |

The same two tests also failed 3/3 at main `86983df96` and at PR #2696's head `e3a8ae471`, measured 2026-12-13/14.

**Rest of `MomentOrderUITests` on this branch, once each**
- `testAnOlderServerShowsTheQuestionTextWithNoCard` passed.
- `testAStaleAnswerRefreshesToTheNewestCardAndSaysSo` passed.
- `testReorderPointAndSendExactlyThatAnswerThenApprovalIsOffered` failed. It also fails 3/3 on main on this simulator, at the same lines:
  - `:105`: the handle drag left the order unchanged;
  - `:143`: the order echo.
  - It passed in hosted CI on PR #2696 (run 49088361982, Xcode 26.3), so it is a local drag difference, not this change.

Not run locally: `make ios-verify` and the rest of the UI suite. This PR's CI runs the build, the unit tests and the mapped UI groups. Device check: on TestFlight after merge.

# London montage: duplicate question and first-cut review

## Request

On iPhone, selecting Add a title and text should show the creative-copy question and its options once, with free text still available. Returning to an outstanding question from older messages must not require pinning the full question over the composer. A completed first-cut review should not repeat generic verification placeholders or the request that was just reviewed. Distinct outcomes, real evidence and correction actions must remain visible; an unverified request is not a completed one.

The test transport reconstructs the relevant server event shapes on a newly created disposable montage; it does not read or alter the creator's existing project, call hosted models, or render against production.

## Cases

| Case | Check |
| --- | --- |
| Creative-copy authorship choice | One question, one button per option, a compact return link, accessible typed response |
| Earlier transcript | Scroll away, tap View question, return to active choice |
| Structured answer | One Generate one answer and the answered card |
| Existing neighboring ask sequence | Tap, type, close composer lock without closing the ask |
| Completed review | Same-turn draft placeholder and repeated structured lines do not compete with review prose |
| Distinct outcomes | Review rows not represented by review text remain; unchecked remains Have a look, never Done |
| Older server, no structured choice/lead | Preserve prose fallback; ordinary receipt and guessed-name behavior |

## Native acceptance

Built the Debug iOS app and test bundle with Xcode, installed the candidate on a dedicated disposable iPhone simulator, and used `xcodebuild test-without-building` with the following focused selectors:

- `KriaTests/RequirementChipsTests` and `KriaTests/ChatTimelineTests`: 29 tests passed, including the distinct-outcome and same-turn review controls.
- `KriaUITests/CreationUITests/testCreativeCopyQuestionShowsOneQuestionAndCompactReturnLink`: passed; the phone screenshot shows the prompt and each answer once, the 44pt return capsule, and the editable composer. The test scrolls the question out of its viewport, returns to it, taps Type my own, opens the keyboard and verifies an ordinary typed payload.
- `KriaUITests/CreationUITests/testCreativeCopyOptionStillSendsOneStructuredAnswer`: passed.
- `KriaUITests/CreationUITests/testCreativeCopyWithoutChoiceCapabilityKeepsTextOptions`: passed.
- `KriaUITests/CreationUITests/testRenderReviewShowsEachCheckedAndUncheckedFactOnce`: passed; the screenshot shows a checked skyline request exactly once with its evidence and two unchecked requests under one Have a look heading. No neutral draft or duplicate receipt row remains.
- `KriaUITests/CreationUITests/testReplyWithReceiptsShowsOneLeadAndStaticRowsOnce`: passed; Done and Couldn't remain distinct, with evidence and the extra-change note.
- `KriaUITests/AskSequenceUITests/testClosingTheComposerLockLeavesTheCardOpen` and `testATypedAnswerClosesTheChoiceAndOpensTheNextAsk`: passed.

- `KriaUITests/CreationUITests/testReplyWithReceiptsButNoLeadKeepsTheProseAndShowsTitleOnlyRows`: passed on the rerun, preserving the legacy ordinary-reply display.

The first simulator run's only UI failure was an incorrect count assertion that expected zero raw text elements even though the one correct visible question was present. The attached screenshot and all tap, scroll and keyboard assertions were correct. The assertion was corrected to expect one; the focused rerun passed without changing app behavior.

Evidence was captured in the local, ignored worktree artifacts `.dev/duplicate-native.xcresult` and `.dev/duplicate-rerun.xcresult`. The first contains the review and multi-receipt screenshots; the second contains the corrected question test. Extracted and visually inspected local screenshots: `.dev/creative-copy-question-after.png` and `.dev/first-cut-review-after.png`. All eight distinct focused UI cases passed across the two runs; the app code was identical on both. The original report's screenshots are the before evidence; a separate pre-fix simulator build did not complete because the initial regression fixtures had test compilation errors.

Scope and limits: this is native presentation only. The review code retains a structured fallback row if the exact request, status, or useful reason is missing from the full prose; old-capability questions retain the textual fallback. The fixture does not judge actual London footage; production, physical-device behavior and video export are not claimed. No production project, live model call, merge, deploy or feature-flag change was performed.

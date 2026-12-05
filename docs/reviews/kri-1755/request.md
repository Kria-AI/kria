# KRI-1755: "Let Kria choose" often not selected on an iOS 27.2 simulator

## Request

Issue text (Emir, 2026-12-04): on an iOS 27.2 simulator, tapping "Let Kria choose" in Add visual often does not
select it. Three UI tests fail this way on `main` at `3e61350c6c` and pass on iOS 26.5. Cause unknown: a test
problem or a real app problem on iOS 27.

Evidence on file: `docs/reviews/kri-1754/results.md` ("Known environment failure"). On 27.2,
`testAvailabilityCheckFailureCanBeRetriedWithoutLeavingThePanel`, `testMixedPlanShowsTheLogoNoticeNextToTheKeptOverlay`
and `testNewLookCanBeAddedAfterAcceptedSourceRegistrationResponseIsLost` time out at "Planning waits for the account
gate", and the screen recording shows the tap on "Let Kria choose" not selecting the segment.

## Acceptance

- One tap on "Let Kria choose", made as soon as Generate media opens, selects it: the segment reports selected, the
  prompt field goes away, and Generate preview is enabled without a prompt.
- "Follow my prompt" stays the default, and its prompt field works as before.
- Both segments stay closed while a plan is being made (`busy`), as before.
- The tests tap once. A test that taps again until the segment selects would hide the bug, so none does.
- Still wrong: a choice that shows selected but plans in the other mode, or a tap that selects only on retry.

## Failure modes (written before the change)

1. The test reads the result before the choice lands. Not this: the next step waits 10 s for Generate preview.
2. The control is disabled or not hittable when tapped. `busy` is false when the panel opens, and the control sits at
   the top of the panel, above anything that changes.
3. The layout is still moving and the tap lands elsewhere. The generator replaces the media list in place; the panel
   height is fixed by `NativeEditorIslandMetrics`, not by its content, so nothing moves the control.
4. App: the choice lands, then the app overwrites it. Checked:
   - `restore()` reads a saved draft, but `KRIA_OVERLAY_RESET` clears the drafts first, and a tap persists
     `.automatic` (`onChange(of: mode)`) before any later restore reads it.
   - A new panel instance would reset `mode`. Nothing above it changes identity: `kriaScrollEdgeFade` switches its
     branch only on Reduce Transparency, and `showsGenerator` would reset too, closing the panel, which the
     recording does not show.
   - `answerKriaOverlayChoice()` only ever sets `.automatic`.
5. The tap reaches the system segmented control and it does not change. Only this mode fits all the evidence:
   - It is OS-only: 26.5 passes, 27.2 fails, same app code.
   - It is the first tap only. `testVisualsPlansAndAddsAnEditableNumberOverlay` taps the same control seconds after
     the panel opens (after typing a prompt) and is not among the 27.2 failures. KRI-1647 added a three-tap loop to
     `OverlayChatUITests` for this same control.
   - The repo has seen it before. KRI-1538 (`docs/reviews/kri-1538-nightly-ui-tests.md`, section 6, mode 5) logged
     a lost tap on the system caption switch (`_UILiquidLensView`): the touch began and ended on the switch, and the
     binding was never called.

## Change

The mode control is `NativeEditorPanelTabs`, the segmented control the Visuals panel already shows above it (Media,
Cards, Motion…), instead of the system `Picker(.segmented)`. A tap is a plain SwiftUI `Button` that sets `mode`.
Identifiers `overlay-generation-mode-prompt` / `-automatic`; the group keeps `overlay-generation-mode` and the
"Generation mode" label. While `busy`, both segments are disabled and dimmed, as the other panels' segments are.

## Case matrix

| Case | Covered by |
| --- | --- |
| Tap right after the panel opens, plan available | `testMixedPlan…`, `testNewLook…`, `testMakeAllThenPlace…` |
| Tap right after the panel opens, account check failed then retried | `testAvailabilityCheckFailure…` |
| Tap with the prompt field focused and the keyboard up | `testVisualsPlansAndAddsAnEditableNumberOverlay` |
| Chat's "Let Kria decide" selects it from code, no tap | `OverlayChatUITests.assertKriaChoosesInTheEditor` |
| Editor Generate media, capability off and on | `OverlayChatUITests.testWithTheCapability{Off,On}…` |

Not applicable: no planning, prompt, render, export or server contract changes.

## Not verified here

- iOS 27.2. This Mac has only the iOS 26.5 and 18.3 runtimes and Xcode 26.6, CI runs iOS 26.x, and the disk was too
  full to download a 27.2 runtime. Before/after on 27.2 needs Xcode 27.2 (Emir's machine):
  `OverlayGenerationUITests` failed 3 of 5 "Let Kria choose" tests on `3e61350c6c`, and should pass with this change.
- A real iPhone on iOS 27. Real touches are longer than XCUITest's, so creators may rarely hit this; it is not
  measured.

# KRI-1881: the empty header of an untitled chat closes the keyboard again

Parent: KRI-1854 (#2787, "Quiet the iOS chat workspace"). Blocks: #2696 (KRI-1729), whose
iPhone ui-2 leg runs `CreationUITests/testReceiptChipsAndGuessedNamesStartACorrection`.

## What the creator sees

In a chat with no name yet, the keyboard is up and the creator taps the empty middle of the
top bar, where a named chat shows its title. On main nothing happens and the keyboard stays
open. Before #2787 that slot held "Untitled video", and a tap on it closed the keyboard.

Expected: a tap anywhere on the header band that is not a control (the empty title slot, and
with a finished video the gap above the Chat/Editor switch) closes the keyboard and keeps the
draft. The menu, project actions and Editor controls keep their own actions.

## Proof of the hit point (main b5e9b647a, before any change)

iPhone 17 Pro simulator, iOS 26.5, Xcode 26.6, `-testLanguage en -testRegion US`. A
throwaway probe in the failing test read the header's accessibility tree at the moment of the
tap and then tried three spots in turn (keyboard open before each):

| Element | Frame (pt) |
| --- | --- |
| `workspace-header` | x 15.75, y 62, w 370.5, h 96.25 |
| menu toggle / project actions | y 62–106 (44 pt circles at the edges) |
| empty title slot (`Color.clear`) | x 68–334, y 62–106 |
| selected "Chat" segment | y 118–154 |
| Editor segment | y 114–158 |

| Tap | Point | Keyboard closed? |
| --- | --- | --- |
| A: header centre (the test's tap) | (201, 110.1): the 8 pt padding gap | no |
| B: empty title slot | (201, 84) | no |
| C: drawn "Chat" segment | its centre | yes |

So the header's focus-clearing `TapGesture` works when the touch lands on something drawn,
and neither the clear title slot nor the padding hit-tests. The tap falls through to the
transcript, which is scrolled under the floating header in this test.

## Fix

`ChatWorkspaceView`: `.contentShape(Rectangle())` on the chat `WorkspaceHeader`, ahead of its
`simultaneousGesture`. The whole band takes the tap and the buttons inside still win. Other
`WorkspaceTopRow` users (editor, slide post, teleprompter) are unchanged.

The content shape also widens the header's accessibility frame to its layout frame
(x 0, y 62, w 402, h 102). The old "tap the header's centre" then landed at y 113, one point
above the Editor segment, and opened the editor. The four tests that close the keyboard this
way now use one helper, `tapEmptyHeader(in:)`, which taps 22 pt below the header's top at its
horizontal centre: the empty title slot (spot B above).

## Results

Each command was `xcodebuild … -testLanguage en -testRegion US -collect-test-diagnostics never
test-without-building` after an arm64 `build-for-testing`, on the same simulator with the
continuous-path keyboard tip turned off as `scripts/ios/verify.sh` does.

| Run | App code | Test code | Result |
| --- | --- | --- | --- |
| before, `-test-iterations 3` | main | main | 0/3: line 1392 (keyboard stays) then 1398 |
| control, `-test-iterations 3` | main | this PR | 0/3: line 1393 (keyboard stays) then 1399 |
| after, `-test-iterations 3` | this PR | this PR | 3/3 pass (39–48 s each) |
| siblings | this PR | this PR | `testReplyOptionChipsSendTheTappedLabelAndOtherOnlyFocusesTheComposer`, `testPendingSubmissionStatusStaysVisibleWithKeyboardOpenAndClosed`, `testUnconfirmedSubmissionRetriesOnePrompt`: all 3 pass (one run each) |
| neighbours | this PR | this PR | `testLaunchEntersChatFirstWorkspace`, `testDraggingASelectionHandleInTheComposerDoesNotOpenTheDrawer`, all 4 `ProjectsUITests`, `CameraRollCollectionUITests/testTastePanelOpensFromTheHeaderAndReturns`: all 7 pass (one run each) |

The control row is the wrong-code check: the new tap point still fails without the app fix,
so the test guards the regression rather than passing because the tap moved.

## Gaps

- `scripts/ci/select-tests.py` classifies `ChatWorkspaceView.swift` as a shared UI input
  (`ios_ui_groups=full`), which a pull request runs as smoke only. The changed tests run on
  GitHub only in a manual CI run on the branch (full UI suite) or after merge in nightly.
- Not checked on a physical iPhone. The change is a hit-test shape, and touch handling on a
  device is the same SwiftUI path.

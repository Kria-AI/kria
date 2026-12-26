# KRI-1909: the fast caret drag that sometimes stopped after "al"

`CreationUITests.testDraggingComposerCaretToBeginningInsertsTextThere` drags the caret
from the end of the prompt to its start, four ways, and types an X there. The quick one
(0.15 s hold, fast) now and then left `alXpha beta gamma delta` on the iPhone nightly.

**Question.** Does the chat take the end of the drag away from the text field (its drawer
gesture did that before KRI-1279), or does the text field itself stop short?

**Experiment.** The same drag, 40 times per case, on a hosted simulator (run
51576378618, branch `probe/kri-1909-caret`, not for merging):

| Field | Drag ends | Reached the start | Stopped after "al" |
|---|---|---|---|
| Plain SwiftUI text field, none of the app's gestures | at the start | 36 | 4 |
| Chat composer | at the start | 39 | 1 |
| Chat composer | 14 pt past the start | 40 | 0 |

**Answer.** The field does it without any of our gestures around it, so this is not the
chat. "al" is 12.3 pt wide and one 60 Hz touch update of that drag is 12.5 pt, so the
caret stops exactly one update short. That fits a lost last update; which part of iOS or
XCTest loses it was not looked into.

**Change (test only).** The quick drag ends 14 pt past the start. Two of the other three
already go past it (12 and 4 pt). The case still fails if the drawer takes a quick drag,
because then the caret does not get near the start.

**Not explained.** One nightly read the field 8 letters short right after typing. It did
not happen in 20 tries here, so nothing was changed for it.

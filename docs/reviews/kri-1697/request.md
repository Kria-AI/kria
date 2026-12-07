# KRI-1697: DurationTextPreservationTests reads "paper" as "daded" or blank

## Request

Issue text (Emir, 2026-12-01): on main (`dcd81d07a7`), `DurationTextPreservationTests` fails 10 times across its 6
tests on a local "Kria Perf" simulator. Preview frames read "daded" where "paper" should be; export frames read
nothing. Two possibilities: the word is really drawn wrong or missing after a duration change, or the test's frame
check (text recognition, frame times) is broken. Settle which first. Done when the class passes on main; if the bug
is real, a check also shows the word on screen.

## Acceptance

- The class passes on the simulator where it failed, with the same assertions: every one of the 27 words is read
  back exactly from both the live preview and the exported MP4, and every gap is blank.
- The saved frames settle renderer vs reading: if "paper" is drawn correctly in both frames, the fix belongs in the
  reading step, not the renderer.
- The stacked-text negative control still fails the one-word oracle.
- It still passes on the iOS 26.2 simulator main CI uses.
- Still wrong: a fix that loosens the assertion (fuzzy match, language correction, a per-word exception), or one
  that passes only because a word went unread.

## Where it fails

Main CI runs Xcode 26.3 with an iOS 26.2 simulator; there the class passes on every push to main and every nightly
(12-01 to 12-06). A 12-05 local check on iOS 26.5 and iOS 18.3 also passed. The "Kria Perf" simulator is an
iPhone 17 Pro on the newest runtime of the Mac it lives on (`scripts/ios/bench.sh`); iOS 27.2 simulators were in
use on that side by 12-04 (KRI-1755). Neither iOS 27 nor that simulator's exact runtime was named in the issue.

On GitHub's hosted xcode-27 runner (Xcode 27.2 27B52, iPhone Air simulator, iOS 27.2), main `83d8fee52` fails
exactly as reported: 5 of 6 tests, 10 failures, each "paper" ("daded" in the preview, "" in the export) at the
issue's times (6.2 s, 6.89 s, 11.51 s). Run: https://github.com/Kria-AI/kria/actions/runs/47644793985/attempts/1

The frames that run saved (`duration12-preview-paper.png`, `duration12-export-paper.png` in its artifact) show
"paper" drawn correctly, centred, in both. So the renderer is right and the reading step is wrong.

## Cause

Since #2237 the test crops each frame to its ink and stacks the preview and export crops of one word on one canvas
for a single Vision pass, then attributes each recognized line back to a tile. On iOS 27.2 that one pass over the
two stacked "paper" crops returns "daded" inside the preview tile and nothing for the export tile. Every other word
reads correctly the same way, and Vision on iOS 26.2 and macOS 26 reads the stacked "paper" pair correctly.

## Change

Each frame's ink crop gets its own Vision pass. Cropping, which is where #2237's speed-up came from (~0.5 s per full
frame to ~0.1 s per small image), stays. The assertions, frame times and the negative control are unchanged.

## Result

Same runner, simulator and Xcode, with this change (one-off run
https://github.com/Kria-AI/kria/actions/runs/47652333221/attempts/1): all 6 tests pass, 0 failures, including the
negative control. The run's red mark comes from an extra host-side macOS diagnostic script that could not run Vision
on the runner; the test step's verdict line reads "iOS 27.2: 0 of 6 failed".

A print-only diagnostic in that run read the frames the class had just saved, inside the same iOS 27.2 simulator
(Vision text-recognition revision 3, the default):

| Reading | "paper", all 5 cases | "ocean", "quartz" |
| --- | --- | --- |
| Preview and export crops stacked, 64 px apart (the test before this change) | "daded" in the preview tile, nothing in the export tile | both read |
| Same, 256 px apart | "daded"; in one case the export also reads "paper" | both read |
| Each crop on its own (this change) | "paper" in both | both read |
| Each full 1080x1920 frame | "paper" in both | both read |

So the misread belongs to the stacked canvas, not to the frames or to cropping.

## Case matrix

| Case | Covered by |
| --- | --- |
| iOS 27.2, all five positive cases and the negative control | one-off xcode-27 run at the fix |
| iOS 26.2, main CI's simulator | this PR's iPhone unit leg (the test file is a render-evidence trigger) |
| How each reading method behaves on iOS 27.2 | print-only diagnostic in the one-off run |
| Turkish simulator language | not affected: the request pins `recognitionLanguages = ["en-US"]`; the 12-05 check ran TR on 26.5 |

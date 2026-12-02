# KRI-1735: Highlight spoken word toggle stall

Question: does turning on "Highlight spoken word" make the editor unreachable on a long Talking edit, and what holds the main thread?

## Fixture

`CaptionHighlightResponsivenessTests` builds a 143 s Talking edit with 65 Turkish caption cues (349 timed words, caption style `sentence`) and an opening title text layer, prepares the live source preview, then flips `highlight_spoken_word` through `NativeEditorSession.transactDocument(section: .captionMeta)`. A background thread pings the main queue every 4 ms and keeps the longest wait. Each toggle is measured with the playhead paused inside a cue (t = 20 s) and while the preview plays. 3 rounds on, off.

Run: `xcodebuild test-without-building -scheme Kria -only-testing KriaTests/CaptionHighlightResponsivenessTests` with `TEST_RUNNER_KRIA_TALK_BENCH=1` to also record the `editor.edit.*` intervals. Build: Debug configuration with `SWIFT_OPTIMIZATION_LEVEL=-O`, no coverage, iPhone 17 Pro simulator (iOS 26.5) on a Mac. The baseline and the fix were built from the same tree and run alternately (A B A B A B), 3 runs each, 9 samples per row.

## Result (median of 9, milliseconds)

| Scenario | Main thread unreachable, before | after | Toggle to applied, before | after |
| --- | --- | --- | --- | --- |
| Paused, highlight on | 315 | 32 | 318 | 317 |
| Paused, highlight off | 282 | 0 | 284 | 283 |
| Playing, highlight on | 225 | 31 | 230 | 222 |
| Playing, highlight off | 125 | 0 | 130 | 129 |

Every toggle took the in-place path (`editor.preview.inPlace`), never the full rebuild (asserted per toggle).

## What the test asserts

The first version asserted `longestMainStall < 150 ms` per toggle. On the hosted macOS runner (run 46732709170) the same fixed code read 34 to 192 ms while toggles took 494 to 3652 ms, 5 to 10 times a Mac, so one playing toggle read 192 ms and failed the gate. An absolute budget cannot separate the two on a runner that slow.

The test now asserts the property the fix guarantees: the main thread is not unreachable for most of the toggle. Per scenario and direction it takes the median of 3 rounds and fails only when the median stall is above 100 ms (imperceptible, well under the 250 ms hang line) and above 50% of that toggle's own toggle-to-applied time. Runner speed and load scale both numbers, so the share cancels them. Before the fix the share is 0.96 to 0.99 (the store build blocks the whole toggle). After it, it is 0.01 to 0.15 on the hosted runner and 0 to 0.14 locally. The tail of the table below records the measured separation.

Measured separation of the new assertion on the simulator (median main stall in ms, and its share of the toggle, per group; each cell is one run of the test):

| Build | Paused on | Paused off | Playing on | Playing off | Verdict |
| --- | --- | --- | --- | --- | --- |
| Before the fix (d5d1bd4aa1 sources, this test), 3 runs | 376 (98%), 335 (98%), 317 (98%) | 337 (99%), 317 (98%), 278 (98%) | 265 (98%), 317 (98%), 225 (97%) | 135 (96%), 159 (97%), 127 (96%) | fails 4 of 4 groups, 3 of 3 runs |
| After the fix, 5 quiet runs | 0 to 31 (0 to 9%) | 0 (0%) | 0 to 30 (0 to 13%) | 0 (0%) | passes 5 of 5 |
| After the fix, 2 runs under 4 busy loops | 32, 31 (9%) | 0 | 30, 31 (14%) | 0 | passes 2 of 2 |
| After the fix, hosted runner (run 46732709170, 3 rounds per group) | 68, 56, 133 (3 to 4%) | 34, 35, 88 (1 to 3%) | 131, 113, 192 (8 to 15%) | 45, 91, 73 (3 to 15%) | would pass: every share is at most 15% |

## Where the time went

Intervals while paused, highlight on, before the fix: `editor.edit.compile` 28 ms, `editor.edit.inPlace` 277 ms, of which `editor.edit.textStore` 276 ms. Splitting `textStore` with a throwaway probe (not committed): laying out the vector selection geometry of all 66 layers was 64 to 176 ms (every cue changes effect, so none is reused), and painting the cue on screen with the karaoke painter was 100 to 140 ms while a cue is active (2 bitmaps per word) against 38 to 46 ms for the plain layer. The probe also measured the wait for the previous store's lock at under 2 ms, so lock contention with the compositor is not a cause.

The compile (28 ms) stays on the main actor and is below the 250 ms hang line.

## Limits

- Simulator on a Mac, not an iPhone. The Mac was shared with other sessions, and an earlier run under a load average above 70 read 330 to 410 ms playing. The numbers above are from a run at load about 4.
- Field hang logs for TestFlight build 2172 could not be pulled: the Xcode MCP tools refuse an agent that the user has not approved.
- A physical iPhone 13 Pro was paired and signing worked, but the device was locked, so no device run happened.
- A toggle takes as long to appear on screen as before (the store still takes the same wall time). It now builds off the main actor, so the editor stays responsive while it does.

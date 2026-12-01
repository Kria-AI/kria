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

Before the fix the test fails 9 of 12 stall assertions in each of 3 runs (150 ms budget). After it passes 3 of 3. Every toggle took the in-place path (`editor.preview.inPlace`), never the full rebuild.

## Where the time went

Intervals while paused, highlight on, before the fix: `editor.edit.compile` 28 ms, `editor.edit.inPlace` 277 ms, of which `editor.edit.textStore` 276 ms. Splitting `textStore` with a throwaway probe (not committed): laying out the vector selection geometry of all 66 layers was 64 to 176 ms (every cue changes effect, so none is reused), and painting the cue on screen with the karaoke painter was 100 to 140 ms while a cue is active (2 bitmaps per word) against 38 to 46 ms for the plain layer. The probe also measured the wait for the previous store's lock at under 2 ms, so lock contention with the compositor is not a cause.

The compile (28 ms) stays on the main actor and is below the 250 ms hang line.

## Limits

- Simulator on a Mac, not an iPhone. The Mac was shared with other sessions, and an earlier run under a load average above 70 read 330 to 410 ms playing. The numbers above are from a run at load about 4.
- Field hang logs for TestFlight build 2172 could not be pulled: the Xcode MCP tools refuse an agent that the user has not approved.
- A physical iPhone 13 Pro was paired and signing worked, but the device was locked, so no device run happened.
- A toggle takes as long to appear on screen as before (the store still takes the same wall time). It now builds off the main actor, so the editor stays responsive while it does.

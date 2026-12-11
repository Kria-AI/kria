# iPhone chat and editor responsiveness

The request was to make sending a message and interacting with the editor feel smoother. I compared the change with `96edb8a806` using the same offline conversations and editor project. The baseline included the timing probes and benchmark scenarios.

## What changed

- Showing a user message used to build controls for other turns and recompute the same question state across the transcript. In a baseline iPhone Time Profiler trace, 192 of 946 main-thread samples passed through `timelineRow`. The updated view resolves question visibility once per transcript pass and defers building message controls until the lazy stack requests the row.
- The pending message enters with a short fade and a four-point rise. Confirmation replaces it immediately. The composer, history and incoming reply stay outside the insertion animation.
- Simultaneous send and transcript updates request the end once. The view still corrects for keyboard insets and new replies while the reader follows the latest message. Scrolling back gives control to the reader.
- Switching tools keeps the preview and rail in place. Quick Add opens from the plus button. Fullscreen playback and dismissal follow animation completion, with a presentation ID to ignore stale completions. Reduce Motion removes the new spatial effects.

## Measurements

The send interval runs from the composer handler to the first display callback after the pending bubble appears. It excludes network response time. The editor interval sums the three first-frame measurements for Captions, Visuals and Text. It excludes the remaining transition time. The fixtures use local responses, with 200 messages in the send benchmark. These small samples describe this device and fixture only.

| Offline measurement | Baseline | Updated |
| --- | ---: | ---: |
| iPhone 13 Pro, send to pending bubble | 233 ms | 99 ms |
| iPhone 13 Pro, row builds per send | 3,239 | 99 |
| iPhone 13 Pro, scroll-to-end requests per send | 10 | 8 |
| iPhone 13 Pro, three tool changes to first frame, summed | 41 ms | 42 ms |
| Simulator, send to pending bubble | 173 ms | 115 ms |

Each figure is the median of two measured iterations per build after warm-up. The phone's individual send times were 232.9 and 232.4 ms before, 97.9 and 99.4 ms after. The editor's first-frame results are effectively unchanged. XCTest reported zero hitches in both phone samples. Instruments failed to return reliable Animation Hitches data on two attempts, so there is no independent frame-rate claim. The simulator's CPU time over the full send test increased from 8.61 to 9.90 seconds under concurrent builds and simulator activity. On the phone it decreased from 4.54 to 4.00 seconds.

## Interaction checks

A first revision skipped settling the scroll when the reported height appeared unchanged. The recording showed an empty viewport after the reply and the offline retry test failed when the keyboard reopened. Replaying the same retry on the baseline passed. The final revision restores updates for replies and inset changes. The benchmark now also waits for the reply's Create this video button to be tappable after measurement.

- In the final simulator recording the composer clears, one bubble stays visible, and the reply takes its place below it. In the baseline recording the composer, outgoing bubble and reply briefly overlapped.
- With the keyboard open, the pending status and the 15-upload send remained visible. Closing and reopening the keyboard kept Retry available. Retrying produced one prompt. An incoming response left the reader in scrolled history.
- The editor checks covered tool selection, a stable preview and rail, the typing keyboard, panel dismissal by drag, timeline seeking, Quick Add, tapping an object and toggling fullscreen.
- Both editor-chat layouts kept the conversation visible while sending, with suggestion cards and with suggestion chips. The original focused run passed 19 of 20 tests. The revised scroll behavior passed the offline retry and the keyboard-open status check as well.
- `KRIA_IOS_TEST_MODE=prepare-ui make ios-verify` built the app and test bundles. The iOS 27.2 run on the first revision had 3,783 passing tests, 44 skips and five failing tests. Ten assertions read "daded" or nothing where "paper" was expected, matching [KRI-1697](https://linear.app/kria/issue/KRI-1697/durationtextpreservationtests-fails-on-main-the-word-paper-reads-as). All six tests in `DurationTextPreservationTests` passed on iOS 26.5. The final scroll adjustment was checked with focused UI and performance runs.
- All eight follow-up UI checks passed on the optimized app, including the earlier failure. The updated simulator build also passed `testEditTextToFrame`, `testEditTrimToFrame` and `testEditReorderToFrame`. These checks exercise preview updates. Their timings depend heavily on simulator load.

## How to repeat

From the repository root, run the simulator benchmarks with Xcode and an available iPhone simulator.

```sh
bash scripts/ios/bench.sh --label smooth-sim --only testSendToBubble,testEditorToolSwitches --iterations 2
```

For the iPhone comparison, use a development-signed Kria Perf build per revision. This run used a separate app identifier and an optimized Debug build with `SWIFT_OPTIMIZATION_LEVEL=-O` and `SWIFT_COMPILATION_MODE=wholemodule`. With its test products saved under the corresponding benchmark label, run the following for each revision.

```sh
bash scripts/ios/bench.sh --label "$LABEL" --skip-build --dest device --device-id "$KRIA_DEVICE_ID" --only testSendToBubble,testEditorToolSwitches --iterations 2
```

The app and UI tests use offline fixtures. No production requests, exports, or backend changes are required to repeat the interaction checks.

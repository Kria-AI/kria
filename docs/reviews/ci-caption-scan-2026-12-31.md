# Caption alignment test timing

KRI-1534 tracks the time to required checks. The KRI-1703 caption test took
[438 s](https://github.com/Kria-AI/kria/actions/runs/52857281332/job/163630895190),
[508 s](https://github.com/Kria-AI/kria/actions/runs/52900951885/job/163775555221)
and [314 s](https://github.com/Kria-AI/kria/actions/runs/52945201537/job/163921263345)
on three hosted Macs. This is one test in a much longer CI run.

## What changed

The test reads 72 full-resolution RGBA frames across portrait and landscape.
It used to filter and map the RGB channel indices for each of 149,299,200 pixels.
The new code computes the two other indices once per frame. The thresholds
are unchanged. The selected channel must exceed 150 and the other two must
each be below 100. Alpha is ignored.

## Evidence

The same iPhone 17 Pro Max simulator ran the XCTest below with the Kria scheme
and code coverage enabled. The order was original, candidate, two candidate
runs, two original runs. These are durations reported by XCTest, excluding
build and simulator startup. All six passed.

| Version | Seconds | Median |
| --- | --- | --- |
| Original | 113.547, 115.237, 107.268 | 113.547 |
| Direct channel reads | 35.449, 35.044, 33.466 | 35.044 |

The test took 69.1% less time locally. It still creates 12 videos per run.
Across all 432 PNG files the frame names, dimensions and left and right ink
bounds matched the first run. A separate Swift comparison of both predicates
agreed on every combination of 0, 1, 99, 100, 101, 149, 150, 151 and 255 in
each RGB channel for all three selected channels (2,187 cases).

To reproduce from the repository root, set UDID to an available simulator.
The command uses the shared Mac build slot. Compare the XCTest duration and
the exported images under `.dev/caption-guide-proof` on both revisions.

```sh
bash scripts/ios/generate-project.sh
"$HOME/.local/bin/kria-ios-slot" run --simulator "$UDID" -- xcodebuild \
  -project src/apps/ios/Kria.xcodeproj -scheme Kria -skipPackagePluginValidation \
  -derivedDataPath src/apps/ios/.derived-data CODE_SIGNING_ALLOWED=NO \
  -destination "platform=iOS Simulator,id=$UDID" -parallel-testing-enabled NO \
  -only-testing:KriaTests/CaptionAnimationTests/testCenterLeftRightAlignEveryCaptionToTheFrameGuidesInPreviewAndExport test
```

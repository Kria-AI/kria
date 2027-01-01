# Overlap iPhone simulator discovery and compilation

Both measurements include queue and final gate times, from workflow creation.
Neither met the seven-minute target.

| Main-targeted PR | Mac started | Isolated step | Required checks passed |
| --- | ---: | ---: | ---: |
| [Song audition](https://github.com/Kria-AI/kria/actions/runs/53108364078) | 1m 31s | 4m 45s | 8m 03s |
| [Pasteboard](https://github.com/Kria-AI/kria/actions/runs/53109113587) | 41s | 6m 00s | 8m 08s |

On the pasteboard run Xcode reported destination resolution 266 seconds after
the isolated step started. XCTest executed 24 tests in 1.95 seconds. The
existing trace cannot separate first simulator discovery from Xcode startup.

Start CoreSimulator discovery during checkout. Build for the simulator SDK
while resolving the exact device. Run the single fresh xctestrun bundle on
that device, with the same per-method verification. Missing devices, failed
builds, ambiguous bundles and missing passing results fail the job.

The guarded local run on iPhone 17 Pro Max took 7.7 seconds to build and
9.1 seconds to execute. All 24 individual tests passed. Hosted timings need
an independent main-targeted Swift change after this workflow lands.

## Base mismatch

The [superseded song audition run](https://github.com/Kria-AI/kria/actions/runs/53107886647)
reported base 665a1227d5 and checked out merge c2a85051a9. Replaying that
tree against the payload base included four extra release files. Comparing
with first parent 5205bc9e55 found only NativeSongAuditionTests.swift and
verified build 53100318199. Require the exact PR head as second parent and
the recorded base as an ancestor of the tested base. Apply the existing
allowlist and full baseline check against that tested parent. A mismatch,
a mixed PR or insufficient history retains the full build.

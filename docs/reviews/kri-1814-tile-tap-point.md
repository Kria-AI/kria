# KRI-1814: style tiles had no tap point right after their preview appeared

Hosted iPhone UI shards failed `XCTAssertTrue(tile.isHittable)` on the chat's style and intro-look tiles:
`IntroLookAskUITests` ("<key> can be tapped", `:117`; montage, landscape, Just the title, a look) and
`DesignPickerUITests/testThreeStylesFitInsideTheCardAndSelectingNamesThePrimary` ("A1 can be tapped", `:182`).
The retries (`-retry-tests-on-failure -test-iterations 3`) failed the same way.

## What was wrong

- For a moment after a tile's preview finished drawing, XCTest reported the tile's activation point as
  `{-1, -1}`, so `isHittable` was false. The tile looked normal, and a real coordinate tap at its centre in that
  window sent the answer (3 of 3), so creators tapping with a finger were not affected. Voice Control, which taps
  by the same accessibility tap point, was.
- Locally (Xcode 26.6, iOS 26.5, iPhone 17e) the window lasted about 0.2 to 1.5 s after the card appeared. On
  the hosted Macs (Xcode 26.3, iOS 26.2, iPhone 17 Pro) a probe saw it last from 1.3 s to 8.2 s (diagnostic draft
  PR #2756, run 49322909987). The tests ask each tile after waiting for its value, about a second per tile, so a
  fast Mac usually missed the window and a hosted one did not.

## Root cause

**When it started.** #2711 (`4a2093601`, 2026-12-06) replaced the tile's placeholder, an animated `KriaSpinner`,
with a static `KriaColor.fill`. A probe test polled the four tiles every few milliseconds and counted polls with
activation point `{-1, -1}`:

| Revision | Broken polls |
| --- | --- |
| `b3f902571` (2026-12-06 nightly that passed) | 0 of 264 |
| `cf5d75bc9` (#2688) | 0 of 396 |
| `4a2093601` (#2711) | 10 of 312 |
| `4a2093601^` + only #2711's placeholder hunk | 10 of 384 |
| main `fa3dc96d8` | broken in every run |

No commit between `cf5d75bc9` and `4a2093601` touches `src/apps/ios/Kria`.

**Mechanism** (in-app accessibility logging compared with XCTest's element ids, temporary code not in this PR):

- When a preview finishes, the picture replaces the placeholder inside the tile's accessibility subtree, and
  SwiftUI replaces the tile's accessibility node with a new one. The log, sampled every 0.2 s, shows each tile's node
  pointer change at the first sample after that tile's preview finished, and at no other time.
- XCTest's tile element is the new node. An accessibility hit test at the tile's centre, which is how XCTest finds
  the visible tap point, still returns the old node until the tile is drawn again. The new node is therefore not
  found at its own centre, and XCTest reports no tap point.
- Inside the app, the node found at the centre reports the right activation point and says it is visible. Nothing
  covers the tile: XCTest's own hit test at the centre lands on the tile's text.
- With the spinner, the placeholder kept redrawing, which most likely refreshed the hit-test path at once. The
  plain fill does not redraw.

**Ruled out**

- Something covering the tiles: the centre hit test lands inside the tile.
- The chat scrolling or polling: forcing a redraw after the scroll to the end, or slowing the delta poll to 6 s,
  left the window unchanged.
- An off-centre activation point: `.accessibilityActivationPoint(.center)` still gave 11 of 384 broken polls.
- The timing of the test's checks: at the same moment after the card appears, the good revision answers hittable.

## Fix

The still (preview, placeholder and selected checkmark) is hidden from accessibility. The tile's own label, value
("Preview drawn over your clip", "Drawing preview", "No preview") and selected trait already say everything it
showed: the preview is a decorative image and the tile sets its own label. With the still hidden, the tile keeps
one accessibility node through the preview's arrival: the probe logged one node per tile per run and found
0 of 360 broken polls.

The spinner is not restored. #2711 removed it from the tiles on purpose, and the bug was the accessibility tree
changing under a stable tile, not the missing motion.

## Test

`IntroLookAskUITests/testEveryTileCanBeTappedTheMomentItsPreviewIsDrawn` checks `isHittable` on every tile on each
pass, from the moment its value says the preview is drawn, three times per tile, with no wait in between. It runs
the montage card, where the window was widest. It is mapped under `kri-1660-intro-look-ask` in
`scripts/ci/journey-manifest.json`, so a change to `DesignPreviewStrip.swift` runs it.

| Failure mode | Check |
| --- | --- |
| A tile reads "drawn" but has no tap point | new test, every pass |
| The tile stops saying whether its preview is drawn | existing `value == "Preview drawn over your clip"` waits |
| The tile stops saying it is chosen | `DesignPickerUITests` selected-trait checks |
| A tap stops sending the answer | `pickAndCheck` tap, echo and receipt |
| The still is cut or off the card | `topEdgeIsClear`, the card-bounds checks |

## Runs

Local, 2026-12-14, iPhone 17e simulator (iOS 26.5), Xcode 26.6, one arm64 build folder, no retries,
`-test-iterations 3`.

| Test | main `fa3dc96d8` | this branch |
| --- | --- | --- |
| `testEveryTileCanBeTappedTheMomentItsPreviewIsDrawn` | 0 of 3: every tile failed "can be tapped once its preview is drawn (check 1)" | 3 of 3 |
| Probe, broken polls | broken in every run | 0 of 360 |
| All 13 tests of `IntroLookAskUITests` and `DesignPickerUITests` | | 39 of 39 runs passed |

## Not covered

- The SlidePost tilt and tilt-zoom hosted overruns do not use these tiles and run out of time rather than failing
  a tap-point check, so they are a different cause and out of scope.
- Why SwiftUI keeps the old node in the hit-test path until a redraw is Apple's code; this PR avoids the node swap
  rather than relying on that behaviour.
- No device run: phone checks happen on TestFlight after merge.

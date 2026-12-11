# KRI-1786: caption size/position scope UI test (2026-12-09)

`NativeCaptionVisualUITests/testCaptionSizePositionScopesAndGestureChoice` failed on `main`
(base `d2c7ad5bae`, iPhone 17 Pro, "iOS 27.2") at line 27, `scope.buttons["Line 1"].isSelected`.

## Finding: a screen-height-dependent test, not an app regression

The test opened Captions → Style and swiped the panel with
`for _ in 0..<5 where !scope.isHittable { scroll.swipeUp() }`, then tapped "Line 1" and asserted the
size slider below it was hittable. `isHittable` is true as soon as any part of the control can take a
tap, so the loop stops on a control that only peeks above the tool rail. Whether that happens depends
on the device's panel height. The loop has been there since the test was added in `ad12946a8`
(#1924). No app commit since then changed the scope picker's behaviour; KRI-1665 (`02575af7a`) only
removed copy below it. The expectations (Line 1 selected, slider and position buttons usable, gesture
choice) still describe the product, so they are kept.

Measured locally on `origin/main` `c8fbc7700` (Xcode 26.6, iOS 26.5 simulator, `-testLanguage en`):

| Device | Panel (scroll view) y-range | Scope y-range at rest | Result before the fix |
| --- | --- | --- | --- |
| iPhone 17 Pro Max | 552–854 | 847–878 (7 pt visible, no swipe) | fails: line 29, size slider at 904–948 sits under the tool rail (854+) |
| iPhone 17 Pro | 480–772 | below the panel; one swipe brings it to 530–561 | passes |

On the Pro Max the "Line 1" tap landed on the 7 pt sliver and happened to select; the reporter's
line-27 failure (the tap did not select) is consistent with the same sliver tap on another runtime,
but iOS 27.2 is not installed here, so that exact failure was not reproduced. The nightly iOS run
48223818999 (iPhone 17 Pro, iOS 26.2) passed the test, as does a local iPhone 17 Pro run.

## Fix

The test now scrolls each control (scope, size slider, Top, Middle) until its whole height is inside
the panel before tapping or asserting, and asserts that it got there. Every original assertion stays.
Only the vertical extent is compared, with 1 pt slack: the panel's reported x was
`36.000000000000036` against the control's `36.0`, which made `CGRect.contains` reject a control
that was fully visible.

## Local evidence

- Before, iPhone 17 Pro Max: failed at line 29 (`XCTAssertTrue(size.isHittable)`), no swipe made.
- After, iPhone 17 Pro Max: passed, 1 of 1 (2026-12-09T10:29:42Z); it now swipes once before the
  "Line 1" tap.
- After, iPhone 17 Pro: passed, 1 of 1 (2026-12-09T10:28:33Z).
- Both runs: iOS 26.5 simulator, Xcode 26.6, `-only-testing:` this test, `test-without-building`
  after `build-for-testing`. Result bundles were read, then deleted to save disk.

A first version compared frames with `CGRect.contains`; on the iPhone 17 Pro it swiped up and down
until it gave up, because of the x rounding above. The vertical-only check fixed that.

If a simulator keeps an old copy of the test runner (a run behaves like code you already changed),
`xcrun simctl uninstall <device> com.emirerben.kria.uitests.xctrunner` before the next run.

The local simulators "iPhone 17 Pro Max" and "iPhone Air" are set to Turkish; English label lookups
in this test then fail at line 26 ("Line 1" is "Satır 1"). Pass `-testLanguage en -testRegion US`
to `xcodebuild` on those devices. CI simulators are English.

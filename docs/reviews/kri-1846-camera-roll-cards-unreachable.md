# Camera roll cards and the format pause button not hittable (KRI-1846 follow-up)

Nightly CI run [52181226754](https://github.com/Kria-AI/kria/actions/runs/52181226754) (2026-12-28, main): 14 tests of
`CameraRollCollectionUITests` failed on all three tries, because the event cards were "not hittable". The night before
they passed. In between, only #2931 (`ba3c5159`) changed this screen.

## What a creator and a test should get
- At rest and after scrolling, an event card can be reached and opened by touch, by XCUITest and by assistive tech.
- While the drawer is open, the cards behind it are hidden from assistive tech, as before.
- Still wrong: a fix that only makes the tests pass by un-hiding the cards behind the drawer.

## Ways it could fail, written before the fix
1. The fade's bands take real touches: then creators are affected too.
2. `.accessibilityHidden(false)` outside the fade un-hides the fade's full-screen layers, and they win the accessibility
   hit test. Touches still work.
3. A single layer of the fade is the culprit, and hiding that layer is enough.
4. The order is swapped and the cards stay reachable behind the open drawer.

## Measured
Temporary probe `3348ca95`, one run per layout, Xcode 27.2, iPhone 17 simulator, iOS 26.5:

| Layout | Finger tap opens the event | Hittable at rest | Hittable after scrolling |
| --- | --- | --- | --- |
| main | yes | no | no |
| `.accessibilityHidden` before the fade | yes | yes | yes |
| fade without its leaf layers | yes | yes | no |

So it is case 2. Ordinary taps worked all along. VoiceOver reads the same tree, so it was probably affected, but it was
not tried.

## The fix
`CameraRollSurfaceView` sets `.accessibilityHidden(drawerOpen)` before `.kriaScrollEdgeFade()`. The rule is also in the
modifier's comment and in `docs/runbooks/ios-development.md`.

## After the fix
Same Mac and simulator, at `d288c33e`: `CameraRollCollectionUITests` 27 of 27, `CameraRollStoriesUITests` 5 of 5,
`ChatBlankViewportUITests` 7 of 7, `ScrollEdgeFadePlacementTests` 5 of 5, `ScrollEdgeFadeTests` 13 of 13. Case 4 is
covered by a new assertion in `testDrawerOpensTheCameraRollFullScreen`.

## The format card's pause button
`FeaturedEditPreviewUITests/testLeadingFormatOwnsPlayback` failed in the same nightly: "not hittable" on the pause button
of the playing format card. It failed the same way on 20 and 22 December, before #2931, and that screen does not use the
fade. The playing preview covers the card and the button in the accessibility hit test. Same Mac and simulator, on
`d288c33e` without its Slider cover change (taken out of this PR because it did not help), installed build checked before
each run:

| Variant | Test passed | Tap at the button's position pauses |
| --- | --- | --- |
| unchanged | 0 of 12 | yes, every run |
| video surface hidden from assistive tech, in SwiftUI | 3 of 13 | yes, every run |
| video surface hidden inside `makeUIView` | 0 of 3 | yes, every run |
| whole preview hidden from assistive tech | 10 of 10, four builds | yes, every run |
| video surface removed (diagnosis only) | 3 of 3 | yes, every run |

The three passes of the second variant all came from one build; why is not known. The fix hides the whole preview, which
is decorative: the card says what it is and whether it plays. All of `FeaturedEditPreviewUITests` passes with it (3 of 3),
the sign-in preview included.

## Not run
A physical iPhone, VoiceOver, the loading design gallery (it also shows the preview), and a hosted run of these tests (a
PR runs only the smoke UI tests).

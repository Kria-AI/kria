# KRI-1902: `design-preview-strip` never reached the accessibility tree

Hosted run [51306656407](https://github.com/Kria-AI/kria/actions/runs/51306656407) (attempt 2), 2026-12-23, on main `7c42e56a8`. One hosted Mac, Xcode 26.3 (as in the nightly), iPhone 17 Pro simulator on iOS 26.2, every test run once with no retry. The test assertions were main's; the run only added logging of the accessibility tree and a screenshot at the first wait for the strip.

## What was wrong

The question card, the three looks and their previews were on screen and could be tapped. Only the test identifier was missing, so nothing a creator sees was affected.

`ChatStyleCarousel` set `design-preview-strip` on its outermost stack. `ChoiceQuestionCard` then sets `choice-card` on that same view. Both used `.accessibilityElement(children: .contain)`; SwiftUI made one element of them and kept the outer identifier.

The screen on main when that wait gave up:

![The chat on main: the question card with three drawn looks](kri-1902/main-at-the-first-strip-wait.jpg)

Tree at the first wait in `testTypeMyOwnLocksTheCardAndTheComposerTakesTheAnswer`, main (labels shortened):

```
Other        {{16.0, 363.3}, {370.0, 177.0}}  choice-card
  StaticText {{16.0, 363.3}, {108.7, 18.3}}   'Pick a text look'
  ScrollView {{16.0, 391.7}, {370.0, 148.7}}  chat-style-carousel
      Button {{16.0, 391.7}, {96.0, 148.7}}   choice-option-A1   'Editorial serif, …'
      Button {{120.0, 391.7}, {96.0, 148.7}}  choice-option-A2   'Bold labels, …'
      Button {{224.0, 391.7}, {96.0, 148.7}}  choice-option-B1   'Word pop, …, recommended'  Selected
```

Same place with the fix. One element is added, and nothing else changes:

```
Other        {{16.0, 363.3}, {370.0, 177.0}}  choice-card
  StaticText {{16.0, 363.3}, {108.7, 18.3}}   'Pick a text look'
  ScrollView {{16.0, 391.7}, {370.0, 148.7}}  chat-style-carousel
      Other  {{16.0, 391.7}, {304.0, 148.7}}  design-preview-strip
        Button {{16.0, 391.7}, {96.0, 148.7}}   choice-option-A1   'Editorial serif, …'
        Button {{120.0, 391.7}, {96.0, 148.7}}  choice-option-A2   'Bold labels, …'
        Button {{224.0, 391.7}, {96.0, 148.7}}  choice-option-B1   'Word pop, …, recommended'  Selected
```

Each tile keeps its label, value, selected state and frame, and can still be tapped.

## Before and after, `DesignPickerUITests`

| Test | main | with the fix |
| -- | -- | -- |
| `testFiveStylesScrollTheStrip` | failed | passed |
| `testFourDesignsRenderOnThePhoneThePickRendersAndHerHeadingColourSticks` | failed | passed |
| `testRefusedSendShowsRedLineAndTryAgainSendsTheSameStyle` | failed | passed |
| `testSendingShowsApplyingAndTheReceiptShowsTheStyle` | failed | passed |
| `testThreeStylesFitInsideTheCardAndSelectingNamesThePrimary` | failed | passed |
| `testTurkishLabelsFitTheTiles` | failed | passed |
| `testTypeMyOwnLocksTheCardAndTheComposerTakesTheAnswer` | failed | passed |
| `testOptionsWithoutPreviewsKeepThePlainRowsAndTapToSend` (does not look for the strip) | passed | passed |

Every failure on main is the strip lookup, plus the swipe on the strip in `testFiveStylesScrollTheStrip`.

## Placements tried

- **Title outside, identifier on the rest:** the strip was found, but `chat-style-carousel` disappeared the same way, and `testOptionsWithoutPreviewsKeepThePlainRowsAndTapToSend` failed.
- **Identifier on the row of tiles (chosen):** all identifiers present, 8 of 8 passed.

## Limits

- The run tested the placement behind a temporary switch in the same file, not this exact commit. The modifiers and their position are the same.
- One pass per test. It does not show a repeat rate.
- A PR that changes only `ChatStyleCarousel.swift` runs the five smoke UI tests, not these: the file has no entry in `scripts/ios/ui-test-groups.json`. That is how the fault reached main. The entry is left for later because it would select the `creation` group, which has other tests failing on main.
- This does not touch the "Open editor" failures on #2696, #2831 and #2834 (KRI-1903, KRI-1894).

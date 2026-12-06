# KRI-1780: chat snaps back mid-swipe under a card taller than the screen

## Report

`SceneChatUITests/testTurkishLongTitlesARightToLeftQuoteAndTheLargestTextKeepTheActionsOnTheCard` (scene ideas card,
long Turkish titles, Accessibility XXXL text) failed at "Make scenes is hittable" in the nightly regressions of
2026-12-05 (run 47458893549, 3 of 3 attempts) and 2026-12-06 (run 47586851027), and 3 of 3 times on PR #2697. It
passed on 2026-12-03 and needed three attempts on 2026-12-02 (failing at an earlier step), so it was a flake that
turned steady; neither change in that window touches the chat scroll. The recordings show the reader's swipe moving
the card a little, then the whole card jumping back to its first idea, so "Make scenes" at the end of the card is
never reached in six swipes. The jump happens during an ordinary swipe; in the test it is set up by the tap on idea 1,
which scrolls the card's top into view first. Not reproduced by hand.

## Root cause

The transcript was one `LazyVStack`. A lazy stack guesses the height of the rows it has not drawn from the rows it
has drawn. At the largest text size the scene ideas card is several screens tall, and when it is (nearly) the only
row drawn, every short row above it is guessed at roughly the card's size. In a standalone copy of
`ChatConversationScroll` driven by the same XCUITest steps (iPhone 17 simulator, iOS 26.5):

- 14 short rows plus the card: content height 28,373 pt, about 6,100 pt measured; with 200 short rows, 163,774 pt
  guessed against about 33,700 pt measured.
- During the third swipe, as the rows above the card left the drawn window, the content grew by 2,512-2,520 pt in one
  frame while the scroll offset stayed the same, so the card moved down by that much: the snap-back. Same frame and
  size in every run.

It is the lazy stack's guessing, not the chat's scroll code: the copy still failed with `.scrollTargetLayout()`
removed, with `defaultScrollAnchor(.bottom, for: .sizeChanges)`, with an id-based `ScrollPosition`, and with no
`ScrollPosition` binding at all (`ScrollViewReader`). KRI-1351 (one tall media-receipt row) and KRI-1403 (a tall
approval card) are the same family.

## Fix

`ChatConversationScroll` draws older rows in the lazy stack and the newest rows eagerly in a plain `VStack` under
it. The chat passes its last `ChatWorkspaceView.latestTimelineRows` (8) timeline rows plus the status and suggestion
rows under them as the newest rows. Open cards sit there, so they are measured for real and never feed the lazy
stack's guesses; the history above is guessed only from its own short rows. Rows that move from the newest rows into
the history (8 rows back) do not replay the sent-message rise. The slide post's AI chat keeps the all-lazy transcript.

Older rows stay lazy on purpose: drawing every row eagerly also fixes the copy, but KRI-1239 showed that building every
row on each redraw froze long chats past the iOS watchdog. With this change opening a 200-row copy builds 3 history
rows (13-26 before; the newest rows are always built).

## Evidence

Standalone copy of `ChatConversationScroll` (same modifiers), 14 short rows, the card, a row below that loads late;
XCUITest: launch at Accessibility XXXL, swipe until "Make" is hittable, tap idea 1, up to six swipes, assert "Make"
is hittable (the failing test's steps). Source and the last full run of all variants: `kri-1780/repro/`
(`results.txt`; iPhone 17 simulator, iOS 26.5). Counts below add earlier runs of the same build.

| Variant | Result |
| --- | --- |
| Copy of main | fails every run (5 of 5); card jumps +2,512-2,520 pt mid-swipe |
| `.scrollTargetLayout()` removed | fails |
| `defaultScrollAnchor(.bottom, for: .sizeChanges)` | fails (once at "Make", once with idea 1 not drawn when tapped) |
| `ScrollPosition(idType:)` with scroll targets | fails |
| No `ScrollPosition` binding (`ScrollViewReader`) | fails (3 of 3) |
| Card split into one lazy row per part (KRI-1351 pattern) | idea 1 is not drawn, so it is not in the accessibility tree and the test cannot tap it |
| Scroll offset corrected from each row's geometry | the stack re-guesses after each correction and the card bounces ±195 pt; fails 4 of 4 |
| One geometry modifier on all rows | passes, but builds all 200 of 200 rows (eager) |
| Eager `VStack` for the whole transcript | passes; builds every row (KRI-1239 risk) |
| Lazy history + eager newest rows (this change) | passes 4 of 4; no content jump; 3 of 200 history rows built at open |
| This change, Send with the card on screen | the new message and the card stay drawn in every 0.2 s sample for 3 s (3 of 3; main copy also passes) |

The real test, unchanged, runs only in the full iOS regression (the PR's UI selection is smoke only because the chat
scroll is shared); its run is linked from the PR.

## Follow-up: the full UI regression (run 47629975356, head 3a9db196c)

The first version drew the history in a lazy stack with its own scroll-target layout and the newest rows in a
second one, and left the video type row alone in the history while footage is chosen. Six tests that pass on main's
nightly (47586851027) failed 3 of 3 on it: `DesignPickerUITests` (sending, refused send, rows without previews),
`IntroLookAskUITests.testALandscapeMontageLookIsDrawnOverHerClipAndSendsItsKey`,
`CreationUITests.testSuggestionChipsKeepTurkishHookTextWholeAtAccessibilityTextSize` and
`CreationUITests.testIncomingResponseDoesNotPullReaderFromScrolledHistory`.

- The design picker's recording shows the chat flipping between its end and its top while the style card waits.
  XCUITest tapped "Bold on a soft shade" at y 786 (its accessibility frame) while the tile was drawn at about y 420,
  so the tap landed on the composer and the default style was sent; "Use" had to be scrolled into view first, which
  it never needs on main. The accessibility frames are the chat at its top, with the video type row first.
- In the reader test the row moved by exactly 80 pt, the video type row and one row gap, when that row went away.

Change: one scroll-target layout again, as the single lazy stack had. It holds the video type row (now `leading`,
outside the history), the lazy history as one target, and each newest row as its own target. The history stack has
no target layout of its own. Not checked locally (the Mac's disk rules out local UI-test builds); the full UI
regression on the new head is the check.

## Gaps

- A card taller than the screen that is more than 8 rows back in the history is still a lazy row and can still jump
  when scrolled through. No report of that.
- Not checked on a physical iPhone.
